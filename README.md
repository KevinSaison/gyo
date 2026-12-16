# Gyo 凝

**An AI agent that triages GitHub issues, and a Sentry-traced benchmark that shows what it really does.**

Gyo reads a new issue, picks a label, finds the older issue it duplicates (if any) and drafts a reply.
It runs on a frozen benchmark of 30 real issues from [astral-sh/uv](https://github.com/astral-sh/uv),
and every run is traced with [Sentry Agent Tracing](https://docs.sentry.io/product/insights/ai/agents/):
model calls, tool calls, token usage and one conversation per run.

Built for the DEV Sentry Agent Tracing Challenge (`#sentrychallenge`).

![One issue, two versions of Gyo: 91,865 tokens against 5,779, same correct answer](assets/cards/gyo-card-19918.png)

Gyo reads a new issue, picks a label, finds the older issue it duplicates (if any) and drafts a reply.
It runs on a frozen benchmark of 30 real issues from [astral-sh/uv](https://github.com/astral-sh/uv),
and every run is traced with [Sentry Agent Tracing](https://docs.sentry.io/product/insights/ai/agents/):
model calls, tool calls, token usage and one conversation per run.

Built for the DEV Sentry Agent Tracing Challenge (`#sentrychallenge`).

<!-- TODO before publishing: replace the two placeholders below -->
- Demo video: _[link to add]_
- DEV post: _[link to add]_

> The name comes from *Hunter x Hunter*: **Gyo** is the technique that lets you see what is hidden.
> That is what Sentry traces did for this agent.

---

## The result in one table

Same 30 tasks, 3 runs each (90 runs per row), same model unless stated.

| Variant | Correct runs | Label accuracy | Exact duplicates (of 30) | Tokens / run | Tokens / correct run | Run errors |
|---|---|---|---|---|---|---|
| **v0** baseline, 5 tools incl. code search | 53 / 90 (58.9%) | 75.0% | 11 | 100,500 | 170,700 | 10 |
| **v1** v0 without code tools | 47 / 90 (52.2%) | 81.7% | 6 | 9,584 | 18,400 | 4 |
| **v2** v1 + search method prompt (**final agent**) | **63 / 90 (70.0%)** | **88.3%** | **15** | 14,972 | **21,400** | 0 |
| v2 on Qwen3-235B (second model) | 58 / 90 (64.4%) | 88.3% | 15 | 25,908 | 40,200 | 0 |

Main model: `openai/gpt-oss-120b` through OpenRouter. Second model: `qwen/qwen3-235b-a22b-2507`.

What the numbers say:

- The baseline spent about **8x more tokens per correct run** than v2 and was less accurate.
  73% of its tool calls were code tools (`grep_repo`, `read_file`), and 51% of its tokens went to runs that ended wrong.
- Removing the code tools (v1) made it cheap but worse at duplicates. The fix was not a tool, it was a **method** (v2): 1 to 3 distinctive keywords per query, at least 3 queries, read the close candidates before deciding.
- Two models agree on label accuracy (88.3%) and disagree on which duplicates they find. Four tasks are wrong for both in every run.

Run-to-run noise is about 2 runs out of 90 (the first v0 run scored 51, the rerun 53). Treat differences under that as noise.

## What the traces showed that logs would not

1. **A benchmark leak.** In the baseline, the agent found the fix for an issue inside the repo's HEAD code. Reading the `grep_repo` spans made that visible. Fix: code is now read as of the last commit before the issue was created.
2. **Wasted tokens, by tool.** One issue (#19918) cost 91,865 tokens in v0 (9 greps, 4 file reads) and 5,779 in v2 (1 search, 1 `get_issue`), with the same correct answer.
3. **A silent failure with all spans green.** A stale GitHub token returned 401 on search. The tool returned the error as text, so Sentry showed green spans while the agent reasoned "We cannot search due to auth?". Found through the per-run search log, then fixed with a preflight token check, an `infra_errors` counter and a loud warning in the runner.
4. **Broken tool use.** Empty model responses ("Exceeded maximum output retries", 0 tool calls, about 4,500 tokens each) and one run that called `search_issues` 15 times while meaning to search a file.

## How it works

```
issue (title + body)
        │
        ▼
 Pydantic AI agent ── model (OpenRouter) ──► JSON: label, duplicate_of, reply_draft, confidence
        │
        ├─ search_issues(query)   GitHub issue search, only issues created before the task
        ├─ get_issue(number)      one older issue, no comments
        ├─ list_labels()          the label vocabulary
        ├─ grep_repo(pattern)     v0 only: git grep at the last commit before the issue
        └─ read_file(path)        v0 only: git cat-file at that same commit
        │
        ▼
 Sentry: invoke_agent → chat → execute_tool → chat …   (one conversation per run)
```

### Variants

| Variant | Tools | Prompt |
|---|---|---|
| `v0` | search_issues, get_issue, list_labels, grep_repo, read_file | baseline, also asks for `files` |
| `v1` | search_issues, get_issue, list_labels | v0 without code tools and without `files` |
| `v2` | same as v1 | v1 + search method, and a hint returned when a search finds nothing |

### Sentry setup

- Pydantic AI integration with `handled_tool_call_exceptions=True`.
- `data_collection={"gen_ai": {"inputs": True, "outputs": True}}` so prompts and outputs are visible in the spans.
- Release `gyo@<variant>`, environment `bench`, tag `variant`, user `gyo-bench`.
- Conversation id `conv_<task>_<variant>_<rep>` through `sentry_sdk.ai.set_conversation_id`, so each run is one entry in the **Conversations** view.
- A custom span `gyo task <N>` carrying `gyo.correct`, `gyo.expected` and `gyo.predicted`.

In Sentry, filter the **AI Agents Overview** dashboard by release `gyo@v0` versus `gyo@v2` to compare variants.
In **Conversations**, search a run by id, for instance `conv_19918_v0_1` against `conv_19918_v2_1` (same issue, v0 versus v2).

## The benchmark

## What Gyo answers

A real v2 run (`gpt-oss-120b`) on uv issue #18642, a request for resumable downloads. Gold: duplicate of #16934. Gyo got it right.

```json
{
  "label": "enhancement",
  "duplicate_of": 16934,
  "files": [],
  "reply_draft": "Thank you for the suggestion! This feature was already requested in #16934 (\"Support resumable downloads\") and has been addressed. The implementation now allows interrupted downloads to resume using HTTP range requests. Please let us know if you encounter any issues with the current behavior.",
  "confidence": 0.97
}
```

The scorer only checks `label` and `duplicate_of`. The `reply_draft` is **not scored** and its claims are not verified, so the accuracy figures say nothing about how true the prose is. Some v0 drafts invented details.

## What the traces showed that logs would not

1. **A benchmark leak.** In the baseline, the agent found the fix for an issue inside the repo's HEAD code. Reading the `grep_repo` spans made that visible. Fix: code is now read as of the last commit before the issue was created.
2. **Wasted tokens, by tool.** One issue (#19918) cost 91,865 tokens in v0 (9 greps, 4 file reads) and 5,779 in v2 (1 search, 1 `get_issue`), with the same correct answer.
3. **A silent failure with all spans green.** A stale GitHub token returned 401 on search. The tool returned the error as text, so Sentry showed green spans while the agent reasoned "We cannot search due to auth?". Found through the per-run search log, then fixed with a preflight token check, an `infra_errors` counter and a loud warning in the runner.
4. **Broken tool use.** Empty model responses ("Exceeded maximum output retries", 0 tool calls, about 4,500 tokens each) and one run that called `search_issues` 15 times while meaning to search a file.

## How it works

```
issue (title + body)
        │
        ▼
 Pydantic AI agent ── model (OpenRouter) ──► JSON: label, duplicate_of, reply_draft, confidence
        │
        ├─ search_issues(query)   GitHub issue search, only issues created before the task
        ├─ get_issue(number)      one older issue, no comments
        ├─ list_labels()          the label vocabulary
        ├─ grep_repo(pattern)     v0 only: git grep at the last commit before the issue
        └─ read_file(path)        v0 only: git cat-file at that same commit
        │
        ▼
 Sentry: invoke_agent → chat → execute_tool → chat …   (one conversation per run)
```

### Variants

| Variant | Tools | Prompt |
|---|---|---|
| `v0` | search_issues, get_issue, list_labels, grep_repo, read_file | baseline, also asks for `files` |
| `v1` | search_issues, get_issue, list_labels | v0 without code tools and without `files` |
| `v2` | same as v1 | v1 + search method, and a hint returned when a search finds nothing |

### Sentry setup

- Pydantic AI integration with `handled_tool_call_exceptions=True`.
- `data_collection={"gen_ai": {"inputs": True, "outputs": True}}` so prompts and outputs are visible in the spans.
- Release `gyo@<variant>`, environment `bench`, tag `variant`, user `gyo-bench`.
- Conversation id `conv_<task>_<variant>_<rep>` through `sentry_sdk.ai.set_conversation_id`, so each run is one entry in the **Conversations** view.
- A custom span `gyo task <N>` carrying `gyo.correct`, `gyo.expected` and `gyo.predicted`.

In Sentry, filter the **AI Agents Overview** dashboard by release `gyo@v0` versus `gyo@v2` to compare variants.
In **Conversations**, search a run by id, for instance `conv_19918_v0_1` against `conv_19918_v2_1` (same issue, v0 versus v2).

## The benchmark

30 closed issues from `astral-sh/uv`, sampled with a fixed seed and frozen with a sha256 manifest (`tasks/manifest.json`, tag `taskset-v1`).

| Kind | Count |
|---|---|
| duplicate | 10 |
| bug | 9 |
| enhancement | 6 |
| question | 3 |
| documentation | 2 |

- Created between 2026-01-01 and 2026-11-30, recent enough that open-weight models are unlikely to have memorised them.
- `tasks/inputs.jsonl` is what the agent may see. `tasks/gold.jsonl` is only read by the scorer.
- Verify the freeze at any time: `python build_taskset.py --check`.

**Scoring.** A duplicate task is correct only if `duplicate_of` equals the gold issue. Any other task is correct only if `label` equals the gold label **and** `duplicate_of` is null. A crash or no answer counts as wrong and keeps its error.

**Leakage rules** built into the tools: the agent only sees issues created before the task issue, never the task issue itself and never comments. `:` is stripped from queries so it cannot use GitHub search qualifiers. In v0, code is read at the last commit before the issue (`git rev-list --before`).

## Run it yourself

Needs Python 3 with pip, a Sentry project (any Python project), an [OpenRouter](https://openrouter.ai) key and a GitHub token.

```bash
git clone https://github.com/KevinSaison/gyo && cd gyo
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # then fill in SENTRY_DSN and OPENROUTER_API_KEY
export GITHUB_TOKEN=...     # or run `gh auth login`; needed for issue search
```

Never commit `.env`. It is in `.gitignore`.

```bash
python selftest_agent.py                              # offline checks, no keys needed
python run_bench.py --smoke                           # 3 tasks, 1 run each
python run_bench.py --variant v2 --reps 3             # the final agent on all 30 tasks
python run_bench.py --variant v2 --ids 18642 --reps 1 # a single task
python run_bench.py --variant v2 --reps 3 --model qwen/qwen3-235b-a22b-2507
python run_bench.py --variant v2 --reps 3 --no-sentry # without Sentry
```

Only v0 needs a local clone of uv with full history (not `--depth 1`):

```bash
git clone --filter=blob:none https://github.com/astral-sh/uv .cache/uv
```

Results are written to `results/<variant>-<timestamp>.jsonl`, one line per run: prediction, score, tokens, requests, tool-call counts, repeated calls, the search log and any infrastructure errors.

Notes:

- GitHub search is throttled to about 2.2 s per query. Answers are cached in `.cache/github`, so repeated runs are fast and identical, which keeps comparisons fair.
- `run_bench.py` checks the GitHub token first and stops if it is invalid. It also prints a warning if any run hit an infrastructure error, so a broken run cannot pass as a result.
- Free OpenRouter models can be rate limited. `polite_http.py` retries on 429, 502 and 503. If you still see 429s, set `MODEL_MIN_INTERVAL=3.5` (seconds between model requests).

### Environment variables

| Variable | Purpose |
|---|---|
| `SENTRY_DSN` | Sentry project DSN (required unless `--no-sentry`) |
| `OPENROUTER_API_KEY` | model access |
| `GITHUB_TOKEN` or `GH_TOKEN` | GitHub issue search |
| `MODEL` | default model, overridden by `--model` |
| `MODEL_MIN_INTERVAL` | minimum seconds between model requests |
| `SENTRY_ENVIRONMENT` | defaults to `bench` in `run_bench.py` |

## More cards and Sentry views

| | |
|---|---|
| ![Issue 18642](assets/cards/gyo-card-18642.png) | ![Issue 18290, missed](assets/cards/gyo-card-18290.png) |
| ![Issue 21954, missed by both](assets/cards/gyo-card-21954.png) | ![Same issue, two runs in Sentry Conversations](assets/sentry/shot-4-conversations.png) |

The Sentry views behind the post are in `assets/sentry/`.
To make cards for other tasks (needs `pip install playwright && playwright install chromium`):

```bash
python tools/export_cards.py --ids 18642,19918 --rep 1 \
  --files results/v0-20261213-212249.jsonl results/v2-20261213-210447.jsonl
python tools/render_cards.py cards_data.json cards
```

## Repository layout

| Path | Role |
|---|---|
| `gyo_agent.py` | tools, prompts for v0 / v1 / v2, agent builder, one-run wrapper |
| `run_bench.py` | benchmark runner and summary |
| `scorer.py` | scoring and summaries, no network |
| `github_client.py` | GitHub client with cache, throttle and token preflight |
| `polite_http.py` | retrying HTTP transport for model calls |
| `spike.py` | Sentry and model setup (also the Day 1 spike) |
| `build_taskset.py` | builds, freezes and checks the benchmark |
| `selftest_*.py` | offline tests for the spike, task set and agent |
| `tasks/` | frozen inputs, gold labels and manifest |
| `results/` | the four valid benchmark runs, one jsonl each |
| `results/archive/` | runs excluded from the numbers, kept on purpose (see its README) |
| `tools/` | export and render the triage cards |
| `assets/` | triage cards and Sentry views used in the post |

The tag `gyo-v2-final` marks the code and results behind the numbers above.

## Limits, honestly

- **30 tasks, 3 runs each.** Enough to see an 8x cost difference, not enough for fine-grained claims.
- **Gold labels are human labels and some are noisy.** One task labelled `question` by the maintainers is called `bug` by every variant, and I suspect the gold.
- **One repository, one seed.** Results on uv may not carry over to other projects.
- **Duplicate chains.** One task is consistently matched to #19768 while gold says #16314. They may be a chain of duplicates, which I did not verify.
- **Cost figures are estimates** from token counts and OpenRouter prices, not billing data.
- **Only v2 was run on a second model.** The v0 and v1 numbers are for `gpt-oss-120b` alone.

## Stack

Pydantic AI 2.80 · Sentry Python SDK 3.1 · OpenRouter · `gpt-oss-120b` and `Qwen3-235B-A22B-2507`

## License

MIT, see `LICENSE`.
