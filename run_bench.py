"""Run Gyo on the frozen task set and score it.

  python run_bench.py --smoke                 # 3 tasks (a duplicate, a bug, an enhancement), 1 run each
  python run_bench.py --ids 17309,18642       # chosen tasks
  python run_bench.py --variant v0 --reps 3   # full baseline: 30 tasks x 3 runs

One-time setup:  git clone --filter=blob:none https://github.com/astral-sh/uv .cache/uv   (full history, not --depth 1)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

import sentry_sdk
from dotenv import load_dotenv

import gyo_agent
import scorer
import spike
from github_client import GitHub

TASK_DIR = Path("tasks")
SMOKE_IDS = [18642, 19324, 17674]  # duplicate of #16934, bug, enhancement


def load_tasks() -> list[tuple[dict, dict]]:
    inputs = [json.loads(l) for l in (TASK_DIR / "inputs.jsonl").read_text().splitlines()]
    gold = {g["number"]: g for g in map(json.loads, (TASK_DIR / "gold.jsonl").read_text().splitlines())}
    return [(t, gold[t["number"]]) for t in inputs]


def clean_dsn() -> str | None:
    dsn = (os.getenv("SENTRY_DSN") or "").strip().strip("'\"")
    if not dsn.startswith("https://") or "@" not in dsn:
        raise SystemExit("SENTRY_DSN is missing or malformed in .env (use --no-sentry to run without Sentry).")
    return dsn


def repo_sha(repo_dir: Path) -> str:
    """HEAD of the clone; also checks the clone has full history, which the per-issue snapshots need."""
    clone_cmd = f"git clone --filter=blob:none https://github.com/astral-sh/uv {repo_dir}"
    try:
        head = subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], text=True).strip()
        shallow = subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", "--is-shallow-repository"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit(f"{repo_dir} is not a git clone. Run: {clone_cmd}")
    if shallow != "false":
        raise SystemExit(f"{repo_dir} is a shallow clone. Gyo needs the history. Run: rm -rf {repo_dir} && {clone_cmd}")
    return head


async def main_async(args) -> None:
    tasks = load_tasks()
    if args.smoke:
        args.ids = ",".join(map(str, SMOKE_IDS))
    if args.ids:
        wanted = {int(x) for x in args.ids.split(",")}
        tasks = [t for t in tasks if t[0]["number"] in wanted]
    if not tasks:
        raise SystemExit("No matching tasks.")

    repo_dir = Path(args.repo_dir)
    sha = repo_sha(repo_dir)
    gh = GitHub("astral-sh/uv")
    model = spike.openrouter_model(args.model)
    agent = gyo_agent.build_agent(model, args.variant)

    out = Path("results")
    out.mkdir(exist_ok=True)
    path = out / f"{args.variant}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    print(f"model={args.model} variant={args.variant} repo HEAD {sha[:10]} tasks={len(tasks)} reps={args.reps}")

    # Each task sees the code as it was just before its issue was opened. Download those snapshots first.
    check = getattr(gh, "preflight", None)
    if check:
        try:
            print(check())
        except RuntimeError as e:
            raise SystemExit(f"STOP: {e}")
    # Only v0 reads code; v1 and v2 have no repository tools, so nothing to download.
    revs = sorted({gyo_agent.repo_rev_before(repo_dir, t["created_at"]) for t, _ in tasks}) if args.variant == "v0" else []
    for i, rev in enumerate(revs, 1):
        print(f"preparing code snapshot {i}/{len(revs)} ({rev[:10]}), slow the first time...", flush=True)
        gyo_agent.warm_up(repo_dir, rev)
    print()

    records = []
    for task, gold in tasks:
        for rep in range(1, args.reps + 1):
            r = await gyo_agent.run_one(agent, gh, repo_dir, task, gold, args.variant, rep)
            r.update(model=args.model, repo_head=sha)
            records.append(r)
            with open(path, "a") as f:
                f.write(json.dumps(r) + "\n")
            mark = "OK  " if r["score"]["correct"] else "MISS"
            tok = (r.get("input_tokens") or 0) + (r.get("output_tokens") or 0)
            print(f"{mark} #{task['number']:<6} expected {scorer.expected_text(gold):<18} got {scorer.predicted_text(r['pred']):<18}"
                  f" {tok:>6} tok {r['seconds']:>5}s  tools={r.get('tool_calls', {})}"
                  + (f"  ERROR {r['error']}" if r["error"] else ""))

    import polite_http
    if polite_http.stats["retries"]:
        print(f"\nnote: {polite_http.stats['retries']} model requests were retried after a rate-limit answer")
    bad = [x for x in records if x.get("infra_errors")]
    if bad:
        print(f"\nWARNING: {len(bad)} of {len(records)} runs had GitHub errors inside the agent's tools. "
              "Their scores are not valid. Fix GitHub access and rerun.")
    print("\nSUMMARY")
    for k, v in scorer.summarize(records).items():
        print(f"  {k:<20} {v}")
    print(f"\nresults: {path}")


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", default="v0")
    ap.add_argument("--model", default=os.getenv("MODEL", spike.DEFAULT_MODEL))
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--ids", default="")
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--repo-dir", default=".cache/uv")
    ap.add_argument("--no-sentry", action="store_true")
    args = ap.parse_args()

    os.environ.setdefault("SENTRY_ENVIRONMENT", "bench")
    spike.init_sentry(None if args.no_sentry else clean_dsn(), release=f"gyo@{args.variant}")
    asyncio.run(main_async(args))
    sentry_sdk.flush(timeout=15)


if __name__ == "__main__":
    main()
