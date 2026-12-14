"""Gyo v0: a read-only triage agent for astral-sh/uv issues.

Five tools: search_issues, get_issue, grep_repo, read_file, list_labels.
Leakage rules (the benchmark depends on them):
  * the agent only ever sees issues created BEFORE the task issue, never the task issue itself;
  * the repository is shown as it was just BEFORE the task issue was opened (git rev), so the code never
    contains the fix for the issue being triaged;
  * no comments are exposed, only title/body/labels/state;
  * search text cannot carry GitHub qualifiers (":" is stripped), so the model cannot bypass the date cutoff.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import sentry_sdk
import sentry_sdk.ai
from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

import scorer

AGENT_NAME = "Gyo"
TOOL_NAMES = ("search_issues", "get_issue", "grep_repo", "read_file", "list_labels")
REQUEST_LIMIT = 30  # safety net against runaway loops; hitting it is recorded as an error

LABEL_HELP = {
    "bug": "Something that should work does not: crash, wrong result, regression, error message.",
    "enhancement": "A request for new behaviour, a new flag/command, or support for something new.",
    "question": "The reporter asks how to do something or why something behaves as it does.",
    "documentation": "Docs are wrong, missing, unclear or have a broken link.",
}

INSTRUCTIONS_V0 = """\
You triage GitHub issues for the open-source project astral-sh/uv (a Python package manager).
For the issue you are given, decide:
  1. label: exactly one of bug, enhancement, question, documentation.
  2. duplicate_of: the number of an OLDER existing issue that reports the same problem or asks for the same
     thing, or null. Only set it if you have checked that issue with get_issue.
  3. files: up to 3 source or doc files in the repository most relevant to the issue (can be empty).
  4. reply_draft: a short, polite first reply a maintainer could post.
  5. confidence: 0 to 1.
Always give a label, even when the issue is a duplicate.
You can search older issues, read them, and search and read the repository code. You cannot change anything.
"""

# v1: same agent without the repository tools (the baseline spent 75% of its tool calls on code that no score reads).
INSTRUCTIONS_V1 = """\
You triage GitHub issues for the open-source project astral-sh/uv (a Python package manager).
For the issue you are given, decide:
  1. label: exactly one of bug, enhancement, question, documentation.
  2. duplicate_of: the number of an OLDER existing issue that reports the same problem or asks for the same
     thing, or null. Only set it if you have checked that issue with get_issue.
  3. reply_draft: a short, polite first reply a maintainer could post.
  4. confidence: 0 to 1.
Leave files empty. Always give a label, even when the issue is a duplicate.
You can search older issues and read them. You cannot change anything.
"""

# v2: v1 plus a method for finding duplicates. The v0 traces showed empty searches (every word must match on GitHub).
INSTRUCTIONS_V2 = INSTRUCTIONS_V1 + """\

How to look for a duplicate:
  - search_issues is a keyword search where EVERY word must match. Use 1 to 3 distinctive words per query
    (an error message fragment, a command name, a feature name). Long queries return nothing.
  - Run at least 3 different short queries before concluding there is no duplicate.
  - If a candidate looks close, read it with get_issue and compare the symptom or request, not just the topic.
  - Only set duplicate_of when the older issue describes the same problem or the same request. A related
    topic is not enough: then use null.
"""

NO_RESULT_HINT = ("0 results. Every word of the query must match. Retry with 1 to 3 shorter, more distinctive keywords.")


class Triage(BaseModel):
    label: Literal["bug", "enhancement", "question", "documentation"]
    duplicate_of: int | None = Field(None, description="Number of an older issue this duplicates, or null")
    files: list[str] = Field(default_factory=list, description="Up to 3 relevant repository file paths")
    reply_draft: str
    confidence: float = Field(ge=0, le=1)


@dataclass
class Deps:
    gh: Any  # GitHub client (or a fake in tests)
    repo_dir: Path
    task_number: int
    cutoff: str  # created_at of the task issue: only older issues are visible
    rev: str  # last commit before `cutoff`: the repository snapshot the code tools see


# ------------------------------------------------------------------ tool logic (plain functions, unit-tested)
def tool_list_labels() -> dict:
    return LABEL_HELP


def tool_search_issues(deps: Deps, query: str, limit: int = 8) -> Any:
    text = re.sub(r"\s+", " ", query.replace(":", " ")).strip()
    if not text:
        return {"error": "empty query"}
    try:
        items = deps.gh.search_issues(text, deps.cutoff, min(max(limit, 1), 10))
    except Exception as e:  # network / rate limit: reported to the model, not raised
        return {"error": f"search failed: {e}"}
    return [i for i in items if i["number"] != deps.task_number and i["created_at"] < deps.cutoff
            and not i.get("is_pull_request")]


def tool_get_issue(deps: Deps, number: int) -> dict:
    if number == deps.task_number:
        return {"error": "That is the issue you are triaging; its text was given to you."}
    try:
        issue = deps.gh.get_issue(number)
    except Exception as e:
        return {"error": f"could not fetch issue {number}: {e}"}
    if issue["created_at"] >= deps.cutoff:
        return {"error": f"Issue {number} was opened after the issue you are triaging and is not available."}
    if issue.get("is_pull_request"):
        return {"error": f"{number} is a pull request, not an issue."}
    return issue


def _safe_rel(path: str) -> bool:
    p = Path(path)
    return bool(path) and not p.is_absolute() and ".." not in p.parts and ".git" not in p.parts and not path.startswith("-")


def repo_rev_before(repo_dir: Path, iso: str) -> str:
    """Last commit made before `iso`. Needs the full commit history (a blobless clone, not --depth 1)."""
    proc = subprocess.run(["git", "-C", str(repo_dir), "rev-list", "-1", f"--before={iso}", "HEAD"],
                          capture_output=True, text=True, timeout=60)
    rev = proc.stdout.strip()
    if proc.returncode != 0 or not rev:
        raise RuntimeError(f"no commit before {iso} in {repo_dir}. The clone needs the full history: "
                           "git clone --filter=blob:none https://github.com/astral-sh/uv .cache/uv")
    return rev


def warm_up(repo_dir: Path, rev: str) -> None:
    """Download the files of one snapshot now, so the agent's first grep is not slowed (or timed out) by it."""
    subprocess.run(["git", "-C", str(repo_dir), "grep", "-q", "-I", "-e", "zzqq_never_matches_zzqq", rev],
                   capture_output=True, timeout=1800)


def tool_grep_repo(deps: Deps, pattern: str, path: str | None = None, max_results: int = 20) -> Any:
    if path and not _safe_rel(path):
        return {"error": "invalid path"}
    cmd = ["git", "-C", str(deps.repo_dir), "grep", "-n", "-I", "-i", "-E", "-e", pattern, deps.rev, "--"] \
        + ([path] if path else [])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return {"error": "grep timed out; use a narrower pattern or path"}
    if proc.returncode == 1:
        return []
    if proc.returncode != 0:
        return {"error": proc.stderr.strip()[:200]}
    prefix = deps.rev + ":"
    lines = [l[len(prefix):] if l.startswith(prefix) else l for l in proc.stdout.splitlines()]
    out = [l[:240] for l in lines[: min(max(max_results, 1), 40)]]
    if len(lines) > len(out):
        out.append(f"... {len(lines) - len(out)} more matches, narrow the pattern or path")
    return out


def tool_read_file(deps: Deps, path: str, start_line: int = 1, end_line: int = 150) -> dict:
    if not _safe_rel(path):
        return {"error": "invalid path"}
    spec = f"{deps.rev}:{path}"
    kind = subprocess.run(["git", "-C", str(deps.repo_dir), "cat-file", "-t", spec], capture_output=True, text=True, timeout=60)
    if kind.returncode != 0 or kind.stdout.strip() != "blob":
        return {"error": f"{path} is not a file in the repository"}
    blob = subprocess.run(["git", "-C", str(deps.repo_dir), "cat-file", "blob", spec], capture_output=True, timeout=120)
    lines = blob.stdout.decode("utf-8", errors="replace").splitlines()
    start = max(start_line, 1)
    end = min(max(end_line, start), start + 199, len(lines))
    return {"path": path, "start_line": start, "end_line": end, "total_lines": len(lines),
            "content": "\n".join(lines[start - 1 : end])}


# ------------------------------------------------------------------ agent
def build_agent(model: Model, variant: str = "v0") -> Agent[Deps, Triage]:
    agent = Agent(
        model,
        name=AGENT_NAME,
        deps_type=Deps,
        output_type=Triage,
        instructions={"v0": INSTRUCTIONS_V0, "v1": INSTRUCTIONS_V1, "v2": INSTRUCTIONS_V2}[variant],
        retries=2,
        model_settings={"temperature": 0},
    )

    @agent.tool
    def search_issues(ctx: RunContext[Deps], query: str, limit: int = 8) -> Any:
        """Search OLDER issues of the project by keywords. Returns number, title, state, labels and a short snippet."""
        found = tool_search_issues(ctx.deps, query, limit)
        if variant == "v2" and isinstance(found, list) and not found:
            return {"results": [], "hint": NO_RESULT_HINT}
        return found

    @agent.tool
    def get_issue(ctx: RunContext[Deps], number: int) -> dict:
        """Read one older issue (title, body, labels, state)."""
        return tool_get_issue(ctx.deps, number)

    if variant == "v0":
        @agent.tool
        def grep_repo(ctx: RunContext[Deps], pattern: str, path: str | None = None, max_results: int = 20) -> Any:
            """Case-insensitive regex search over the repository files. Optional path limits the search."""
            return tool_grep_repo(ctx.deps, pattern, path, max_results)

        @agent.tool
        def read_file(ctx: RunContext[Deps], path: str, start_line: int = 1, end_line: int = 150) -> dict:
            """Read lines of a repository file (at most 200 lines per call)."""
            return tool_read_file(ctx.deps, path, start_line, end_line)

    @agent.tool_plain
    def list_labels() -> dict:
        """The allowed labels and what each one means."""
        return tool_list_labels()

    return agent


# ------------------------------------------------------------------ one benchmark run
def task_prompt(task: dict) -> str:
    return f"GitHub issue #{task['number']} (opened {task['created_at']})\nTitle: {task['title']}\n\n{task['body']}"


def _call_signature(part: ToolCallPart) -> str:
    args = part.args if isinstance(part.args, dict) else str(part.args)
    return part.tool_name + json.dumps(args, sort_keys=True, default=str)


def _search_log(messages: list) -> list[dict]:
    """Every search_issues call: the query the model wrote and how many issues came back (or the error)."""
    queries: dict[str, str] = {}
    log: list[dict] = []
    for m in messages:
        for p in getattr(m, "parts", []):
            if isinstance(p, ToolCallPart) and p.tool_name == "search_issues":
                args = p.args if isinstance(p.args, dict) else {}
                if not args and isinstance(p.args, str):
                    try:
                        args = json.loads(p.args)
                    except ValueError:
                        args = {}
                queries[p.tool_call_id] = str(args.get("query", ""))
            elif getattr(p, "part_kind", "") == "tool-return" and p.tool_call_id in queries:
                c = p.content
                if isinstance(c, dict) and "results" in c:
                    c = c["results"]
                entry = {"query": queries[p.tool_call_id]}
                if isinstance(c, list):
                    entry["found"] = [i.get("number") for i in c if isinstance(i, dict)]
                else:
                    entry["error"] = str(c)[:120]
                log.append(entry)
    return log


def _infra_errors(messages: list) -> int:
    """Tool results that failed because GitHub failed (not because the model asked for something illegal)."""
    n = 0
    for m in messages:
        for p in getattr(m, "parts", []):
            if getattr(p, "part_kind", "") == "tool-return" and p.tool_name in ("search_issues", "get_issue"):
                c = p.content
                if isinstance(c, dict) and isinstance(c.get("error"), str) and (
                        c["error"].startswith("search failed") or c["error"].startswith("could not fetch")):
                    n += 1
    return n


async def run_one(agent: Agent[Deps, Triage], gh: Any, repo_dir: Path, task: dict, gold: dict,
                  variant: str, rep: int) -> dict:
    conversation_id = f"conv_{task['number']}_{variant}_{rep}"
    record: dict = {"task": task["number"], "variant": variant, "rep": rep, "conversation_id": conversation_id,
                    "pred": None, "error": None}
    started = time.perf_counter()
    with sentry_sdk.isolation_scope():
        sentry_sdk.set_user({"id": "gyo-bench", "username": "gyo-bench"})
        sentry_sdk.set_tag("variant", variant)
        sentry_sdk.ai.set_conversation_id(conversation_id)
        with sentry_sdk.start_span(name=f"gyo task {task['number']}",
                                   attributes={"sentry.op": "gyo.task", "gyo.task_id": task["number"],
                                               "gyo.variant": variant, "gyo.rep": rep}) as span:
            agent_run = None
            try:
                rev = repo_rev_before(repo_dir, task["created_at"]) if variant == "v0" else ""
                record["repo_rev"] = rev
                deps = Deps(gh=gh, repo_dir=repo_dir, task_number=task["number"], cutoff=task["created_at"], rev=rev)
                # agent.iter keeps usage and messages available even when the run fails midway
                async with agent.iter(task_prompt(task), deps=deps,
                                      usage_limits=UsageLimits(request_limit=REQUEST_LIMIT)) as agent_run:
                    async for _ in agent_run:
                        pass
                record["pred"] = agent_run.result.output.model_dump()
            except Exception as e:  # a failed run is a data point, not a crash
                record["error"] = f"{type(e).__name__}: {str(e)[:300]}"
            if agent_run is not None:
                usage = agent_run.usage
                record.update(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                              requests=usage.requests)
                calls = [p for m in agent_run.all_messages() if isinstance(m, ModelResponse)
                         for p in m.parts if isinstance(p, ToolCallPart) and p.tool_name in TOOL_NAMES]
                sigs = [_call_signature(p) for p in calls]
                record["tool_calls"] = dict(Counter(p.tool_name for p in calls))
                record["repeated_calls"] = len(sigs) - len(set(sigs))
                record["searches"] = _search_log(agent_run.all_messages())
                record["infra_errors"] = _infra_errors(agent_run.all_messages())
            if record["error"] and record["error"].startswith(("ModelRateLimitError", "ModelHTTPError", "APIConnectionError")):
                record["infra_errors"] = record.get("infra_errors", 0) + 1  # the provider failed, not the agent
            record["seconds"] = round(time.perf_counter() - started, 2)
            record["score"] = scorer.score(record["pred"], gold)
            span.set_attribute("gyo.correct", record["score"]["correct"])
            span.set_attribute("gyo.expected", scorer.expected_text(gold))
            span.set_attribute("gyo.predicted", scorer.predicted_text(record["pred"]))
    return record
