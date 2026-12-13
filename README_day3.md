# Gyo v0 (Day 3)

Five tools (`search_issues`, `get_issue`, `grep_repo`, `read_file`, `list_labels`), JSON output
(`label`, `duplicate_of`, `files`, `reply_draft`, `confidence`), a scorer, and a runner.
Drop these files in the repo root, next to `spike.py` and `tasks/`.

## 1. Tidy the repo (2 minutes)

```bash
git push origin taskset-v1          # the tag exists only on your machine until you push it
git rm -r --cached __pycache__ -q   # two .pyc files were committed by accident
git add .gitignore && git commit -m "Ignore caches"
git push
```

## 2. One-time setup

```bash
# Full history is required (not --depth 1): each task sees the code as it was just before its issue.
# If you already have a shallow clone:  rm -rf .cache/uv
git clone --filter=blob:none https://github.com/astral-sh/uv .cache/uv
export GITHUB_TOKEN=...                                            # or `gh auth login`; needed for issue search
```

## 3. Check, then smoke-test on 3 tasks

```bash
python selftest_agent.py       # offline, 4 PASS lines
python run_bench.py --smoke    # tasks 18642 (duplicate of #16934), 19324 (bug), 17674 (enhancement)
```

The first run is slow (GitHub search is throttled to ~2 s per query). Answers are cached in `.cache/github`,
so later runs are fast and identical, which keeps before/after comparisons fair.

Results go to `results/v0-<timestamp>.jsonl`. In Sentry, filter by release `gyo@v0`, environment `bench`.

## How a run is scored

- Duplicate in gold: correct only if `duplicate_of` equals the gold issue.
- Not a duplicate: correct only if `label` equals gold AND `duplicate_of` is null.
- A crash or no answer counts as wrong and is recorded with its error.

## Leakage rules built into the tools

The agent only sees issues created before the task issue, never the task issue itself, no comments,
and cannot add GitHub search qualifiers (":" is stripped from queries).


## Update after the first smoke test (Dec 12)

- Temporal leakage fixed: the agent greps/reads the code at the last commit before the issue was created
  (`git rev-list --before`), never HEAD. The revision is stored per run as `repo_rev`.
- First run downloads those snapshots ("preparing code snapshot i/n"). It can take several minutes. Later runs are fast.
- `REQUEST_LIMIT` raised from 20 to 30 (run #17674 hit the limit while still exploring).
- `run_bench.py` refuses a shallow clone and prints the exact command to fix it.

## Variants (Dec 14)

- `v0`: baseline, 5 tools (search_issues, get_issue, grep_repo, read_file, list_labels), asks for `files`.
- `v1`: v0 without the repository tools and without `files`. Question: do code tools help the score at all?
- `v2`: v1 plus a duplicate-search method (1 to 3 keywords, at least 3 queries, compare symptom) and a hint when a search returns 0 results.

Run: `python run_bench.py --variant v1 --reps 3`, then `--variant v2 --reps 3`. v1 and v2 do not need the code snapshots.
