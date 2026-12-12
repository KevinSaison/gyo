"""Gyo, Day 2: build and freeze the benchmark task set.

Pulls closed issues from astral-sh/uv with GitHub GraphQL, keeps the ones that have
a trustworthy ground truth, samples 30 with a fixed seed, and writes:

  tasks/inputs.jsonl   what the agent may see (number, title, body, created_at)
  tasks/gold.jsonl     what the scorer compares against (never shown to the agent)
  tasks/manifest.json  config, counts and sha256 of both files = the "freeze"

Usage:
  export GITHUB_TOKEN=...            # or: gh auth login   (the script falls back to `gh auth token`)
  python build_taskset.py            # build
  python build_taskset.py --diagnose # if a kind has too few usable issues: shows why
  python build_taskset.py --check    # later: verify the frozen files were not touched
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO = "astral-sh/uv"
CREATED = "2026-01-01..2026-11-30"  # recent enough that open-weight models have not memorised it
SEED = 2026
TASK_DIR = Path("tasks")

# Ground truth for labels = the single human "type" label. Duplicates are scored separately.
TYPE_LABELS = ["bug", "enhancement", "question", "documentation"]
QUOTA = {"duplicate": 10, "bug": 9, "enhancement": 6, "question": 3, "documentation": 2}  # = 30

MIN_BODY, MAX_BODY, MAX_COMMENTS = 200, 4000, 25

QUERY = """
query($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 50, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on Issue {
        number url title body createdAt closedAt stateReason
        author { __typename login }
        comments { totalCount }
        labels(first: 30) { nodes { name } }
        timelineItems(first: 30, itemTypes: [CLOSED_EVENT, MARKED_AS_DUPLICATE_EVENT]) {
          nodes {
            ... on ClosedEvent {
              duplicateOf { ... on Issue { number createdAt repository { nameWithOwner } } }
            }
            ... on MarkedAsDuplicateEvent {
              canonical { ... on Issue { number createdAt repository { nameWithOwner } } }
            }
          }
        }
      }
    }
  }
}
"""


# ---------------------------------------------------------------- GitHub access
def token() -> str:
    t = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if t:
        return t
    try:
        return subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        sys.exit("No GitHub token. Set GITHUB_TOKEN or run `gh auth login`.")


def gql(query: str, variables: dict) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token()}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.load(resp)
    if "errors" in data:
        sys.exit(f"GraphQL error: {data['errors']}")
    return data["data"]


def fetch_nodes(search_query: str, limit: int = 300) -> list[dict]:
    nodes, after = [], None
    while len(nodes) < limit:
        page = gql(QUERY, {"q": search_query, "after": after})["search"]
        nodes += [n for n in page["nodes"] if n]
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    return nodes


def fetch_candidates() -> dict[str, list[dict]]:
    base = f"repo:{REPO} is:issue is:closed created:{CREATED} sort:created-asc"
    pool = {"duplicate": fetch_nodes(f"{base} reason:duplicate")}
    for label in TYPE_LABELS:
        pool[label] = fetch_nodes(f"{base} label:{label} -reason:duplicate")
    return pool


# ---------------------------------------------------------------- eligibility
def label_names(node: dict) -> list[str]:
    return [n["name"] for n in node["labels"]["nodes"]]


def common_ok(node: dict) -> bool:
    body = (node.get("body") or "").strip()
    labels = label_names(node)
    author = node.get("author") or {}
    return (
        MIN_BODY <= len(body) <= MAX_BODY
        and node["comments"]["totalCount"] <= MAX_COMMENTS
        and author.get("__typename") != "Bot"
        and not any(l.startswith("bot:") or l in ("internal", "great writeup") for l in labels)
    )


def canonical_links(node: dict) -> list[dict]:
    """Every issue this one was linked to as a duplicate, from either GitHub mechanism:
    ClosedEvent.duplicateOf ("Close as duplicate") or MarkedAsDuplicateEvent.canonical ("Duplicate of #N")."""
    links = []
    for ev in node["timelineItems"]["nodes"]:
        if not ev:
            continue
        target = ev.get("duplicateOf") or ev.get("canonical")
        if target and target.get("number"):
            links.append(target)
    return links


def duplicate_target(node: dict) -> int | None:
    """Canonical issue number if this issue was closed as a duplicate of ONE older issue in the same repo."""
    if node.get("stateReason") != "DUPLICATE":
        return None
    links = {t["number"]: t for t in canonical_links(node)}
    if len(links) != 1:
        return None
    canon = next(iter(links.values()))
    if canon.get("repository", {}).get("nameWithOwner", "").lower() != REPO.lower():
        return None
    if canon["number"] >= node["number"] or canon["createdAt"] >= node["createdAt"]:
        return None
    return canon["number"]


def reject_reason(node: dict) -> str | None:
    """Why an issue is unusable, or None if usable. Used by --diagnose."""
    body = (node.get("body") or "").strip()
    labels = label_names(node)
    if len(body) < MIN_BODY:
        return "body too short"
    if len(body) > MAX_BODY:
        return "body too long"
    if node["comments"]["totalCount"] > MAX_COMMENTS:
        return "too many comments"
    if (node.get("author") or {}).get("__typename") == "Bot":
        return "bot author"
    if any(l.startswith("bot:") or l in ("internal", "great writeup") for l in labels):
        return "bot/internal label"
    if node.get("stateReason") == "DUPLICATE":
        links = {t["number"] for t in canonical_links(node)}
        if not links:
            return "closed as duplicate but no link found"
        if len(links) > 1:
            return "several duplicate targets"
        return None if duplicate_target(node) else "target is not an older issue of this repo"
    types = [l for l in labels if l in TYPE_LABELS]
    if len(types) != 1:
        return f"{len(types)} type labels"
    return None


def diagnose(pool: dict[str, list[dict]]) -> None:
    from collections import Counter

    print(f"{'kind':<14}{'fetched':>8}{'usable':>8}   rejected because")
    for kind, nodes in pool.items():
        why = Counter(reject_reason(n) or "usable" for n in nodes)
        usable = why.pop("usable", 0)
        detail = ", ".join(f"{k} ({v})" for k, v in why.most_common())
        print(f"{kind:<14}{len(nodes):>8}{usable:>8}   {detail}")


def classify(node: dict) -> tuple[str, int | None] | None:
    """Return (kind, duplicate_of) or None if the issue is not usable."""
    if not common_ok(node):
        return None
    dup = duplicate_target(node)
    if dup is not None:
        return "duplicate", dup
    if node.get("stateReason") == "DUPLICATE":
        return None  # closed as duplicate but without a clean canonical link: unusable
    types = [l for l in label_names(node) if l in TYPE_LABELS]
    if len(types) != 1:
        return None
    return types[0], None


def select_tasks(pool: dict[str, list[dict]], seed: int = SEED, quota: dict[str, int] = QUOTA) -> list[dict]:
    rng = random.Random(seed)
    chosen, seen = [], set()
    for kind in quota:  # fixed order => deterministic
        eligible = {}
        for node in pool.get(kind, []):
            c = classify(node)
            if c and c[0] == kind and node["number"] not in seen:
                eligible[node["number"]] = (node, c[1])
        numbers = sorted(eligible)
        if len(numbers) < quota[kind]:
            sys.exit(f"Not enough eligible '{kind}' issues: {len(numbers)} < {quota[kind]}. Widen CREATED or lower the quota.")
        for n in rng.sample(numbers, quota[kind]):
            seen.add(n)
            chosen.append((eligible[n][0], kind, eligible[n][1]))
    chosen.sort(key=lambda t: t[0]["number"])
    return [to_task(node, kind, dup) for node, kind, dup in chosen]


def to_task(node: dict, kind: str, dup: int | None) -> dict:
    return {
        "input": {
            "number": node["number"],
            "title": node["title"],
            "body": (node["body"] or "").strip(),
            "created_at": node["createdAt"],
        },
        "gold": {
            "number": node["number"],
            "url": node["url"],
            "is_duplicate": kind == "duplicate",
            "duplicate_of": dup,
            "label": None if kind == "duplicate" else kind,
            "all_labels": label_names(node),
        },
    }


# ---------------------------------------------------------------- freeze
def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_taskset(tasks: list[dict], out: Path = TASK_DIR) -> dict:
    out.mkdir(exist_ok=True)
    for name, key in (("inputs.jsonl", "input"), ("gold.jsonl", "gold")):
        with open(out / name, "w", encoding="utf-8") as f:
            for t in tasks:
                f.write(json.dumps(t[key], ensure_ascii=False, sort_keys=True) + "\n")
    manifest = {
        "repo": REPO,
        "created_range": CREATED,
        "seed": SEED,
        "quota": QUOTA,
        "count": len(tasks),
        "sha256": {n: sha256(out / n) for n in ("inputs.jsonl", "gold.jsonl")},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def check_frozen(out: Path = TASK_DIR) -> bool:
    manifest = json.loads((out / "manifest.json").read_text())
    ok = True
    for name, digest in manifest["sha256"].items():
        good = sha256(out / name) == digest
        print(f"{'OK  ' if good else 'FAIL'} {name}")
        ok &= good
    return ok


def summary(tasks: list[dict]) -> None:
    print(f"\n{len(tasks)} tasks")
    print(f"{'#':>6}  {'expected':<14} title")
    for t in tasks:
        g = t["gold"]
        exp = f"dup of #{g['duplicate_of']}" if g["is_duplicate"] else g["label"]
        print(f"{g['number']:>6}  {exp:<14} {t['input']['title'][:80]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="verify the frozen files")
    ap.add_argument("--diagnose", action="store_true", help="show how many issues are usable per kind, and why others are rejected")
    args = ap.parse_args()
    if args.check:
        sys.exit(0 if check_frozen() else 1)
    if args.diagnose:
        diagnose(fetch_candidates())
        return
    if (TASK_DIR / "manifest.json").exists():
        sys.exit("tasks/manifest.json exists: the task set is frozen. Delete tasks/ only on purpose.")
    tasks = select_tasks(fetch_candidates())
    write_taskset(tasks)
    summary(tasks)
    print("\nFrozen. Next: git add tasks && git commit -m 'Freeze task set' && git tag taskset-v1")


if __name__ == "__main__":
    main()
