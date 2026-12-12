"""Offline test of the task-set builder: synthetic issues, no network."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import build_taskset as b

BODY = "x" * 300


def node(n, labels=(), reason="COMPLETED", canon=None, body=BODY, comments=3, author="User", created=None):
    created = created or f"2026-03-{(n % 27) + 1:02d}T10:00:00Z"
    timeline = []
    if canon:
        timeline = [{"canonical": {"number": canon, "createdAt": "2026-02-01T00:00:00Z",
                                   "repository": {"nameWithOwner": "astral-sh/uv"}}}]
    return {
        "number": n, "url": f"https://github.com/astral-sh/uv/issues/{n}", "title": f"Issue {n}",
        "body": body, "createdAt": created, "closedAt": "2026-04-01T00:00:00Z", "stateReason": reason,
        "author": {"__typename": author, "login": "u"}, "comments": {"totalCount": comments},
        "labels": {"nodes": [{"name": l} for l in labels]},
        "timelineItems": {"nodes": timeline},
    }


def pool():
    p = {"duplicate": [node(1000 + i, reason="DUPLICATE", canon=500 + i) for i in range(20)]}
    for k, base in (("bug", 2000), ("enhancement", 3000), ("question", 4000), ("documentation", 5000)):
        p[k] = [node(base + i, labels=[k]) for i in range(30)]
    return p


def main() -> None:
    # classification rules
    assert b.classify(node(1, ["bug"])) == ("bug", None)
    assert b.classify(node(2, ["bug", "question"])) is None, "two type labels are ambiguous"
    assert b.classify(node(3, [])) is None, "no type label"
    assert b.classify(node(4, ["bug"], body="short")) is None
    assert b.classify(node(5, ["bug"], comments=99)) is None
    assert b.classify(node(6, ["bug"], author="Bot")) is None
    assert b.classify(node(7, ["bug", "bot:ai-policy-close"])) is None
    assert b.classify(node(8, reason="DUPLICATE", canon=3)) == ("duplicate", 3)
    assert b.classify(node(9, reason="DUPLICATE")) is None, "duplicate without canonical link"
    assert b.classify(node(100, reason="DUPLICATE", canon=50)) == ("duplicate", 50)
    assert b.classify(node(10, reason="DUPLICATE", canon=50)) is None, "canonical number higher than the issue"
    assert b.classify(node(11, reason="DUPLICATE", canon=11)) is None, "canonical must be older"
    # both GitHub duplicate mechanisms are understood
    closed_ev = node(200, reason="DUPLICATE")
    closed_ev["timelineItems"]["nodes"] = [{"duplicateOf": {"number": 77, "createdAt": "2026-02-01T00:00:00Z",
                                                           "repository": {"nameWithOwner": "astral-sh/uv"}}}]
    assert b.classify(closed_ev) == ("duplicate", 77), "ClosedEvent.duplicateOf"
    two = node(201, reason="DUPLICATE", canon=5)
    two["timelineItems"]["nodes"] += closed_ev["timelineItems"]["nodes"]
    assert b.classify(two) is None, "two different targets are ambiguous"
    same = node(202, reason="DUPLICATE", canon=77)
    same["timelineItems"]["nodes"] += closed_ev["timelineItems"]["nodes"]
    assert b.classify(same) == ("duplicate", 77), "both events pointing to the same issue are fine"
    assert b.reject_reason(node(9, reason="DUPLICATE")) == "closed as duplicate but no link found"
    assert b.reject_reason(node(1, ["bug"])) is None
    print("PASS  classification rules")

    # deterministic selection with the right mix
    t1, t2 = b.select_tasks(pool()), b.select_tasks(pool())
    assert [t["gold"]["number"] for t in t1] == [t["gold"]["number"] for t in t2]
    assert len(t1) == 30
    mix = {}
    for t in t1:
        g = t["gold"]
        k = "duplicate" if g["is_duplicate"] else g["label"]
        mix[k] = mix.get(k, 0) + 1
    assert mix == b.QUOTA, mix
    assert all(t["gold"]["duplicate_of"] for t in t1 if t["gold"]["is_duplicate"])
    print("PASS  deterministic 30-task selection", mix)

    # the agent-facing file must not leak ground truth
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "tasks"
        m = b.write_taskset(t1, out)
        inputs = (out / "inputs.jsonl").read_text()
        for secret in ("duplicate_of", "is_duplicate", "all_labels", '"label"', "stateReason"):
            assert secret not in inputs, f"leak: {secret}"
        keys = set(json.loads(inputs.splitlines()[0]))
        assert keys == {"number", "title", "body", "created_at"}, keys
        assert m["count"] == 30 and b.check_frozen(out)
        (out / "gold.jsonl").write_text("tampered\n")
        assert not b.check_frozen(out)
    print("PASS  no leakage in inputs.jsonl; freeze detects tampering")


if __name__ == "__main__":
    main()
