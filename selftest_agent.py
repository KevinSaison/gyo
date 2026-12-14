"""Offline test of Gyo v0: tools, leakage rules, scorer, and a full scripted agent run captured by Sentry."""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
from pathlib import Path

import sentry_sdk
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

import gyo_agent as g
import scorer
import spike
from selftest_spike import CaptureTransport, all_spans

CUTOFF = "2026-03-10T10:00:00Z"


class FakeGH:
    def __init__(self):
        self.queries = []

    def _issue(self, n, created, title="t", pr=False):
        return {"number": n, "title": title, "state": "closed", "state_reason": "completed", "created_at": created,
                "labels": ["bug"], "snippet": "s", "is_pull_request": pr, "body": "body"}

    def search_issues(self, text, before_iso, limit=8):
        self.queries.append((text, before_iso))
        return [self._issue(16934, "2026-01-05T00:00:00Z", "resume downloads"),
                self._issue(99999, "2026-04-01T00:00:00Z", "newer: must be filtered"),
                self._issue(18642, CUTOFF, "the task itself: must be filtered"),
                self._issue(5, "2026-01-01T00:00:00Z", "a PR", pr=True)]

    def get_issue(self, n):
        created = {16934: "2026-01-05T00:00:00Z", 99999: "2026-04-01T00:00:00Z"}.get(n)
        if created is None:
            raise RuntimeError("GitHub 404")
        return self._issue(n, created)


def _git(d: Path, *args: str, date: str | None = None) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "a@b", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "a@b"}
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    subprocess.run(["git", "-C", str(d), *args], check=True, env=env, capture_output=True)


def make_repo(d: Path) -> Path:
    """Two commits: one before CUTOFF, one (the 'fix' for the issue) after it."""
    (d / "crates").mkdir(parents=True)
    (d / "crates" / "download.rs").write_text("fn resume() {}\nfn download_partial() {}\n")
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    _git(d, "add", ".")
    _git(d, "commit", "-qm", "before", date="2026-01-01T00:00:00Z")
    (d / "crates" / "future.rs").write_text("fn rocm71_support() {}\n")
    _git(d, "add", ".")
    _git(d, "commit", "-qm", "the fix", date="2026-06-01T00:00:00Z")
    return d


def test_tools(tmp: Path) -> None:
    gh = FakeGH()
    repo = make_repo(tmp / "repo")
    deps = g.Deps(gh=gh, repo_dir=repo, task_number=18642, cutoff=CUTOFF, rev=g.repo_rev_before(repo, CUTOFF))

    res = g.tool_search_issues(deps, "repo:other/x created:>2030 resume downloads")
    assert gh.queries[0][0] == "repo other/x created >2030 resume downloads", gh.queries
    assert [i["number"] for i in res] == [16934], res  # newer issue, the task itself and the PR are removed
    assert "error" in g.tool_search_issues(deps, "  :  ")

    assert g.tool_get_issue(deps, 16934)["number"] == 16934
    assert "error" in g.tool_get_issue(deps, 99999), "newer issue must be hidden"
    assert "error" in g.tool_get_issue(deps, 18642), "the task itself must be hidden"
    assert "error" in g.tool_get_issue(deps, 424242), "fetch errors are returned, not raised"

    hits = g.tool_grep_repo(deps, "download_partial")
    assert hits and hits[0].startswith("crates/download.rs:2:"), hits  # revision prefix is stripped
    assert g.tool_grep_repo(deps, "zzzznotfound") == []
    assert "error" in g.tool_grep_repo(deps, "x", path="../etc")
    assert "error" in g.tool_grep_repo(deps, "(unclosed")

    f = g.tool_read_file(deps, "crates/download.rs", 1, 1)
    assert f["content"] == "fn resume() {}" and f["total_lines"] == 2
    for bad in ("../outside.txt", "/etc/passwd", ".git/config", "crates"):
        assert "error" in g.tool_read_file(deps, bad), bad
    assert set(g.tool_list_labels()) == {"bug", "enhancement", "question", "documentation"}
    # the repository is seen as it was before the issue: the later fix must be invisible
    assert g.tool_grep_repo(deps, "rocm71_support") == [], "code added after the issue must not be searchable"
    assert "error" in g.tool_read_file(deps, "crates/future.rs"), "file added after the issue must not be readable"
    later = g.Deps(gh=gh, repo_dir=repo, task_number=1, cutoff="2026-07-01T00:00:00Z",
                   rev=g.repo_rev_before(repo, "2026-07-01T00:00:00Z"))
    assert later.rev != deps.rev and g.tool_grep_repo(later, "rocm71_support"), "a later snapshot does see it"
    shallow = tmp / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)], check=True, capture_output=True)
    try:
        g.repo_rev_before(shallow, CUTOFF)
        raise AssertionError("a shallow clone must be refused")
    except RuntimeError as e:
        assert "full history" in str(e)
    print("PASS  tools and leakage rules (including the repository snapshot before the issue)")


def test_scorer() -> None:
    dup = {"is_duplicate": True, "duplicate_of": 16934, "label": None}
    bug = {"is_duplicate": False, "duplicate_of": None, "label": "bug"}
    ok = lambda p, gd: scorer.score(p, gd)["correct"]
    assert ok({"label": "bug", "duplicate_of": 16934}, dup)
    assert not ok({"label": "bug", "duplicate_of": 1}, dup), "wrong canonical"
    assert not ok({"label": "bug", "duplicate_of": None}, dup), "missed duplicate"
    assert ok({"label": "bug", "duplicate_of": None}, bug)
    assert not ok({"label": "question", "duplicate_of": None}, bug), "wrong label"
    assert not ok({"label": "bug", "duplicate_of": 7}, bug), "false duplicate"
    assert not ok(None, bug) and not ok(None, dup), "no answer is wrong"
    recs = [{"score": scorer.score(p, gd), "input_tokens": 10, "output_tokens": 5, "seconds": 1.0}
            for p, gd in [({"label": "bug", "duplicate_of": 16934}, dup), ({"label": "bug", "duplicate_of": None}, dup),
                          ({"label": "bug", "duplicate_of": None}, bug), ({"label": "question", "duplicate_of": 3}, bug)]]
    s = scorer.summarize(recs)
    assert s["correct_rate"] == 0.5 and s["label_accuracy"] == 0.5 and s["duplicate_recall"] == 0.5
    assert s["duplicate_precision"] == 0.5 and s["false_duplicates"] == 1 and s["tokens_per_run"] == 15
    print("PASS  scorer")


def scripted(messages, info: AgentInfo) -> ModelResponse:
    step = sum(isinstance(m, ModelResponse) for m in messages)
    usage = RequestUsage(input_tokens=100, output_tokens=20)
    if step == 0:
        parts = [ToolCallPart("list_labels", {}), ToolCallPart("search_issues", {"query": "resume downloads"})]
    elif step == 1:
        parts = [ToolCallPart("get_issue", {"number": 16934}), ToolCallPart("get_issue", {"number": 16934})]
    else:
        parts = [ToolCallPart(info.output_tools[0].name, {"label": "enhancement", "duplicate_of": 16934,
                                                          "files": ["crates/download.rs"],
                                                          "reply_draft": "Thanks, duplicate of #16934.",
                                                          "confidence": 0.9})]
    return ModelResponse(parts=parts, usage=usage)


def test_agent_run(tmp: Path) -> None:
    transport = CaptureTransport()
    spike.init_sentry("https://k@o0.ingest.sentry.io/0", release="gyo@selftest", transport=transport)
    agent = g.build_agent(FunctionModel(scripted, model_name="openai/gpt-oss-120b"))
    task = {"number": 18642, "title": "Support resuming interrupted downloads", "body": "b" * 300, "created_at": CUTOFF}
    gold = {"is_duplicate": True, "duplicate_of": 16934, "label": None}
    rec = asyncio.run(g.run_one(agent, FakeGH(), make_repo(tmp / "repo2"), task, gold, "selftest", 1))
    sentry_sdk.flush(timeout=5)

    assert rec["error"] is None, rec["error"]
    assert rec["score"]["correct"] is True
    assert rec["tool_calls"] == {"list_labels": 1, "search_issues": 1, "get_issue": 2}, rec["tool_calls"]
    assert rec["repeated_calls"] == 1, "same get_issue twice must be counted"
    assert rec["searches"] == [{"query": "resume downloads", "found": [16934]}], rec["searches"]
    assert rec["input_tokens"] == 300 and rec["output_tokens"] == 60 and rec["requests"] == 3
    text = str(transport.items)
    for needle in ("gyo.correct", "gyo.task", "conv_18642_selftest_1", "execute_tool", "get_issue", "gyo-bench"):
        assert needle in text, f"missing in Sentry payload: {needle}"
    print("PASS  scripted agent run: tools, tokens, repeat count, Sentry spans")


def test_failure_is_recorded(tmp: Path) -> None:
    def broken(messages, info):
        raise RuntimeError("model endpoint down")

    agent = g.build_agent(FunctionModel(broken, model_name="x"))
    task = {"number": 1, "title": "t", "body": "b" * 300, "created_at": CUTOFF}
    rec = asyncio.run(g.run_one(agent, FakeGH(), make_repo(tmp / "repo3"), task,
                                {"is_duplicate": False, "duplicate_of": None, "label": "bug"}, "selftest", 1))
    assert rec["pred"] is None and "model endpoint down" in rec["error"] and rec["score"]["correct"] is False
    print("PASS  a failing run is recorded as an error, not a crash")


def test_limit_keeps_usage(tmp: Path) -> None:
    """A run that hits the request limit must still report its tokens and tool calls."""
    def looping(messages, info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart("list_labels", {})], usage=RequestUsage(input_tokens=50, output_tokens=5))

    agent = g.build_agent(FunctionModel(looping, model_name="x"))
    task = {"number": 1, "title": "t", "body": "b" * 300, "created_at": CUTOFF}
    rec = asyncio.run(g.run_one(agent, FakeGH(), make_repo(tmp / "repo4"), task,
                                {"is_duplicate": False, "duplicate_of": None, "label": "bug"}, "selftest", 1))
    assert "UsageLimitExceeded" in rec["error"] and rec["pred"] is None
    assert rec["requests"] == g.REQUEST_LIMIT and rec["input_tokens"] == 50 * g.REQUEST_LIMIT, rec
    assert rec["tool_calls"] == {"list_labels": g.REQUEST_LIMIT}
    assert rec["repeated_calls"] == g.REQUEST_LIMIT - 1
    print("PASS  a run stopped by the request limit still reports tokens and tool calls")


def test_variants(tmp: Path) -> None:
    """v1 and v2 have no repository tools; v2 explains an empty search; v1 and v2 run without a code snapshot."""
    seen: dict = {}

    def probe(messages, info: AgentInfo) -> ModelResponse:
        seen["tools"] = sorted(t.name for t in info.function_tools)
        seen["instr"] = info.instructions or ""
        returns = [p for m in messages for p in getattr(m, "parts", []) if p.part_kind == "tool-return"]
        if not returns:
            return ModelResponse(parts=[ToolCallPart("search_issues", {"query": "zzz nothing matches this"})],
                                 usage=RequestUsage(input_tokens=10, output_tokens=2))
        seen["return"] = returns[-1].content
        out = {"label": "bug", "duplicate_of": None, "files": [], "reply_draft": "hi", "confidence": 0.5}
        return ModelResponse(parts=[ToolCallPart("final_result", out)], usage=RequestUsage(input_tokens=10, output_tokens=2))

    class EmptyGH(FakeGH):
        def search_issues(self, text, before_iso, limit=8):
            return []

    task = {"number": 1, "title": "t", "body": "b" * 300, "created_at": CUTOFF}
    gold = {"is_duplicate": False, "duplicate_of": None, "label": "bug"}
    for variant in ("v1", "v2"):
        seen.clear()
        agent = g.build_agent(FunctionModel(probe, model_name="x"), variant)
        # a directory that is not a git repo: v1/v2 must not need one
        rec = asyncio.run(g.run_one(agent, EmptyGH(), tmp / "norepo", task, gold, variant, 1))
        assert rec["error"] is None and rec["pred"]["label"] == "bug", rec
        assert seen["tools"] == ["get_issue", "list_labels", "search_issues"], seen["tools"]
        if variant == "v2":
            assert isinstance(seen["return"], dict) and "hint" in seen["return"], seen["return"]
            assert "1 to 3 distinctive words" in seen["instr"]
        else:
            assert seen["return"] == [] and "distinctive" not in seen["instr"], seen["return"]
    v0 = g.build_agent(FunctionModel(probe, model_name="x"), "v0")
    assert v0 is not None
    print("PASS  variants v1 and v2: no code tools, empty-search hint only in v2")


def test_infra_errors(tmp: Path) -> None:
    """A GitHub failure inside a tool is counted, so a run on a broken token is never mistaken for a real result."""
    class Broken(FakeGH):
        def search_issues(self, text, before_iso, limit=8):
            raise RuntimeError("GitHub 401 for /search/issues")

    agent = g.build_agent(FunctionModel(scripted, model_name="x"), "v1")
    task = {"number": 18642, "title": "t", "body": "b" * 300, "created_at": CUTOFF}
    rec = asyncio.run(g.run_one(agent, Broken(), tmp / "norepo", task,
                                {"is_duplicate": True, "duplicate_of": 16934, "label": None}, "v1", 1))
    assert rec["infra_errors"] == 1, rec
    assert "401" in rec["searches"][0]["error"], rec["searches"]
    print("PASS  GitHub failures inside tools are counted as infra_errors")


def test_polite_transport() -> None:
    """A 429 is waited out and retried; other answers pass through; a permanent 429 is returned after the last try."""
    import polite_http
    httpx = polite_http.httpx

    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429 if calls["n"] < 3 else 200, json={"ok": calls["n"]})

    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    async def go(handler, **kw):
        tr = polite_http.PoliteTransport(httpx.MockTransport(handler), sleep=fake_sleep, min_interval=0, **kw)
        async with httpx.AsyncClient(transport=tr) as c:
            return await c.post("https://example.test/v1/chat", json={})

    polite_http.stats["retries"] = 0
    assert asyncio.run(go(flaky)).status_code == 200 and calls["n"] == 3 and polite_http.stats["retries"] == 2
    assert slept and all(s >= 5 for s in slept), slept
    always = asyncio.run(go(lambda r: httpx.Response(429), max_attempts=3))
    assert always.status_code == 429
    assert asyncio.run(go(lambda r: httpx.Response(400))).status_code == 400
    print("PASS  rate-limited model calls are waited out and retried")


if __name__ == "__main__":
    test_scorer()
    with tempfile.TemporaryDirectory() as d:
        test_tools(Path(d))
        test_agent_run(Path(d))
        test_failure_is_recorded(Path(d))
        test_limit_keeps_usage(Path(d))
        test_variants(Path(d))
        test_infra_errors(Path(d))
    test_polite_transport()
