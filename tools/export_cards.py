"""Export the data the triage cards need, from your own result files. Read-only.

  python tools/export_cards.py --ids 18642,19918 \
      --files results/v0-20261213-212249.jsonl results/v2-20261213-210447.jsonl

Writes cards_data.json (no secrets: issue titles, gold, Gyo's answers, tokens, tool counts).
"""
import argparse, json
from collections import defaultdict
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--ids", required=True)
ap.add_argument("--files", nargs="+", required=True)
ap.add_argument("--rep", type=int, default=1, help="which repetition is shown on the card")
ap.add_argument("--out", default="cards_data.json")
a = ap.parse_args()
ids = [int(x) for x in a.ids.split(",")]

inputs = {j["number"]: j for j in map(json.loads, Path("tasks/inputs.jsonl").read_text().splitlines())}
gold = {j["number"]: j for j in map(json.loads, Path("tasks/gold.jsonl").read_text().splitlines())}
runs = defaultdict(lambda: defaultdict(list))   # task -> variant -> records
for f in a.files:
    for line in Path(f).read_text().splitlines():
        r = json.loads(line)
        if r["task"] in ids:
            runs[r["task"]][r["variant"]].append(r)

out = []
for n in ids:
    g = gold[n]
    card = {"task": n, "title": inputs[n]["title"], "url": g.get("url"),
            "created_at": inputs[n].get("created_at"),
            "gold": {"is_duplicate": g["is_duplicate"], "label": g["label"], "duplicate_of": g["duplicate_of"]},
            "variants": {}}
    for v, recs in runs[n].items():
        recs.sort(key=lambda r: r["rep"])
        shown = next((r for r in recs if r["rep"] == a.rep), recs[0])
        card["variants"][v] = {
            "model": shown.get("model"), "rep": shown["rep"], "pred": shown["pred"], "error": shown["error"],
            "correct": shown["score"]["correct"],
            "input_tokens": shown.get("input_tokens"), "output_tokens": shown.get("output_tokens"),
            "requests": shown.get("requests"), "tool_calls": shown.get("tool_calls"), "seconds": shown.get("seconds"),
            "reps_correct": sum(r["score"]["correct"] for r in recs), "reps_total": len(recs),
        }
    out.append(card)
Path(a.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
print(f"wrote {a.out} for tasks {ids}")
for c in out:
    print(c["task"], {v: f'{d["reps_correct"]}/{d["reps_total"]} correct, {(d["input_tokens"] or 0)+(d["output_tokens"] or 0):,} tokens (rep {d["rep"]})' for v, d in c["variants"].items()})
