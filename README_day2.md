# Gyo, Day 2: task set

Target repo: **astral-sh/uv**. Ground truth: the single human type label (bug, enhancement, question, documentation) and, for duplicates, the canonical issue GitHub recorded when the issue was closed as a duplicate.

## Run (2 minutes)

```bash
export GITHUB_TOKEN=...        # or `gh auth login`
python selftest_taskset.py     # offline, must print 3 PASS
python build_taskset.py        # pulls, samples 30, writes tasks/
```

Read the printed table. If a title looks wrong for its expected label, tell me before you commit.

Then freeze it:

```bash
python build_taskset.py --check
git add tasks && git commit -m "Freeze task set" && git tag taskset-v1
```

After the tag, never edit `tasks/`. Fixes to the agent change the agent, not the benchmark.

## Rules the agent's tools must follow (Day 3)

- The agent sees `inputs.jsonl` only. `gold.jsonl` is read by the scorer only.
- `search_issues` returns only issues **created before** the task issue, and never the task issue itself.
- Search results may show older issues' titles and bodies, not their labels or closing reason for the task issue.

## If `build_taskset.py` says "Not enough eligible ... issues"

```bash
python build_taskset.py --diagnose
```

It prints, for each kind, how many issues were fetched, how many are usable, and why the others were rejected. Send me that table.
