"""Scoring against tasks/gold.jsonl. Pure functions, no network.

A run is `correct` when:
  * the issue is a duplicate in gold  -> predicted duplicate_of equals the gold canonical issue
  * the issue is not a duplicate      -> predicted label equals gold label AND duplicate_of is null
"""

from __future__ import annotations


def expected_text(gold: dict) -> str:
    return f"duplicate of #{gold['duplicate_of']}" if gold["is_duplicate"] else str(gold["label"])


def predicted_text(pred: dict | None) -> str:
    if pred is None:
        return "no answer"
    return f"duplicate of #{pred['duplicate_of']}" if pred.get("duplicate_of") else str(pred.get("label"))


def score(pred: dict | None, gold: dict) -> dict:
    pred_dup = bool(pred and pred.get("duplicate_of"))
    gold_dup = bool(gold["is_duplicate"])
    exact = gold_dup and pred_dup and pred["duplicate_of"] == gold["duplicate_of"]
    label_ok = (not gold_dup) and bool(pred) and pred.get("label") == gold["label"]
    return {
        "correct": bool(exact) if gold_dup else bool(label_ok and not pred_dup),
        "gold_duplicate": gold_dup,
        "predicted_duplicate": pred_dup,
        "duplicate_exact": bool(exact),
        "label_correct": label_ok if not gold_dup else None,
    }


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 3) if d else None


def summarize(records: list[dict]) -> dict:
    s = [r["score"] for r in records]
    non_dup = [x for x in s if not x["gold_duplicate"]]
    dup = [x for x in s if x["gold_duplicate"]]
    tp = sum(1 for x in s if x["gold_duplicate"] and x["predicted_duplicate"])
    predicted = sum(1 for x in s if x["predicted_duplicate"])
    tokens = [r["input_tokens"] + r["output_tokens"] for r in records if r.get("input_tokens") is not None]
    secs = sorted(r["seconds"] for r in records if r.get("seconds") is not None)
    return {
        "runs": len(records),
        "errors": sum(1 for r in records if r.get("error")),
        "correct_rate": _rate(sum(x["correct"] for x in s), len(s)),
        "label_accuracy": _rate(sum(1 for x in non_dup if x["label_correct"]), len(non_dup)),
        "duplicate_recall": _rate(tp, len(dup)),
        "duplicate_precision": _rate(tp, predicted),
        "duplicate_exact": _rate(sum(x["duplicate_exact"] for x in dup), len(dup)),
        "false_duplicates": sum(1 for x in non_dup if x["predicted_duplicate"]),
        "tokens_per_run": round(sum(tokens) / len(tokens)) if tokens else None,
        "seconds_p50": secs[len(secs) // 2] if secs else None,
        "seconds_max": secs[-1] if secs else None,
        "repeated_calls": sum(r.get("repeated_calls", 0) for r in records),
    }
