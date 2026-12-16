"""Render cards_data.json into PNG triage cards (needs playwright + chromium)."""
import json, sys, html
from pathlib import Path
from playwright.sync_api import sync_playwright

data = json.loads(Path(sys.argv[1] if len(sys.argv) > 1 else "cards_data.json").read_text())
outdir = Path(sys.argv[2] if len(sys.argv) > 2 else "cards"); outdir.mkdir(exist_ok=True)
e = html.escape

CSS = """
:root{--bg:#0e1116;--card:#151a22;--line:#262d38;--tx:#e8ecf2;--mu:#8b96a8;--ok:#3ddc97;--bad:#ff6b6b;--ac:#8b7cff;--warn:#ffc857}
*{box-sizing:border-box;margin:0}
body{background:#0b0e13;font-family:Inter,ui-sans-serif,system-ui,-apple-system,'Segoe UI',sans-serif;color:var(--tx);padding:28px;width:1120px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;overflow:hidden}
.hd{padding:22px 28px 18px;border-bottom:1px solid var(--line);display:flex;gap:14px;align-items:flex-start;justify-content:space-between}
.repo{font:600 12px ui-monospace,Menlo,monospace;color:var(--mu);letter-spacing:.04em;text-transform:uppercase}
.ttl{font-size:23px;font-weight:650;margin-top:6px;line-height:1.25}
.num{color:var(--ac)}
.gold{flex:none;text-align:right}
.gold .k{font:600 11px ui-monospace,monospace;color:var(--mu);letter-spacing:.06em;text-transform:uppercase}
.gold .v{margin-top:6px}
.pills{display:flex;gap:8px;flex-wrap:wrap}
.pill{font:600 13px ui-monospace,Menlo,monospace;padding:5px 11px;border-radius:999px;background:#1d2430;border:1px solid var(--line)}
.pill.dup{background:rgba(139,124,255,.14);border-color:rgba(139,124,255,.5);color:#c9c2ff}
.cols{display:grid;gap:0}
.cols.c2{grid-template-columns:1fr 1fr}
.pan{padding:22px 28px 24px}
.pan+.pan{border-left:1px solid var(--line)}
.ph{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px}
.vn{font:700 13px ui-monospace,monospace;letter-spacing:.05em}
.model{color:var(--mu);font:500 12px ui-monospace,monospace;margin-left:8px}
.badge{font:700 12px ui-monospace,monospace;padding:5px 11px;border-radius:8px;letter-spacing:.05em}
.badge.ok{background:rgba(61,220,151,.13);color:var(--ok);border:1px solid rgba(61,220,151,.45)}
.badge.bad{background:rgba(255,107,107,.13);color:var(--bad);border:1px solid rgba(255,107,107,.45)}
.big{font-size:44px;font-weight:750;letter-spacing:-.02em;margin:14px 0 2px;font-variant-numeric:tabular-nums}
.big small{font-size:15px;font-weight:500;color:var(--mu);letter-spacing:0;margin-left:6px}
.bar{height:8px;border-radius:99px;background:#1d2430;overflow:hidden;margin:10px 0 16px}
.bar i{display:block;height:100%;border-radius:99px}
.tools{display:flex;gap:7px;flex-wrap:wrap;margin-top:4px}
.t{font:600 12px ui-monospace,monospace;padding:4px 9px;border-radius:7px;background:#1b222d;color:#b7c0cf;border:1px solid var(--line)}
.t b{color:var(--tx)}
.t.heavy{border-color:rgba(255,200,87,.5);color:var(--warn)}
.quote{white-space:pre-wrap;margin-top:16px;padding:14px 16px;border-left:3px solid var(--ac);background:#10151c;border-radius:0 10px 10px 0;color:#cfd6e2;font-size:14px;line-height:1.55}
.quote .q{font:600 11px ui-monospace,monospace;color:var(--mu);letter-spacing:.06em;text-transform:uppercase;margin-bottom:6px}
.conf{display:flex;align-items:center;gap:10px;color:var(--mu);font:500 12px ui-monospace,monospace;margin-top:10px}
.ft{padding:12px 28px;border-top:1px solid var(--line);color:var(--mu);font:500 12px ui-monospace,monospace;display:flex;justify-content:space-between}
"""
def fmt(n): return f"{n:,}"
def answer_pills(pred):
    if not pred: return '<span class="pill">no answer</span>'
    s = f'<span class="pill">{e(str(pred.get("label")))}</span>'
    if pred.get("duplicate_of"): s += f'<span class="pill dup">duplicate of #{pred["duplicate_of"]}</span>'
    return f'<div class="pills">{s}</div>'
def gold_pills(g):
    return (f'<div class="pills" style="justify-content:flex-end"><span class="pill dup">duplicate of #{g["duplicate_of"]}</span></div>'
            if g["is_duplicate"] else f'<div class="pills" style="justify-content:flex-end"><span class="pill">{e(g["label"])}</span></div>')

def panel(v, d, maxtok):
    ok = d["correct"]
    tok = (d.get("input_tokens") or 0) + (d.get("output_tokens") or 0)
    h = f'<div class="ph"><div><span class="vn">gyo@{v}</span><span class="model">{e((d.get("model") or "").split("/")[-1])}</span></div>'
    h += f'<span class="badge {"ok" if ok else "bad"}">{"✔ CORRECT" if ok else "✘ MISSED"}</span></div>'
    h += answer_pills(d["pred"])
    if tok:
        pct = max(3, round(100 * tok / maxtok))
        h += f'<div class="big">{fmt(tok)}<small>tokens</small></div>'
        h += f'<div class="bar"><i style="width:{pct}%;background:{"var(--warn)" if pct>50 else "var(--ok)"}"></i></div>'
    tc = d.get("tool_calls")
    if tc:
        h += '<div class="tools">' + "".join(
            f'<span class="t{" heavy" if k in ("grep_repo","read_file") and n>=3 else ""}">{e(k)} <b>×{n}</b></span>' for k, n in tc.items()) + '</div>'
    p = d.get("pred") or {}
    if p.get("confidence") is not None:
        h += f'<div class="conf">confidence {p["confidence"]:.2f}</div>'
    if p.get("reply_draft"):
        h += f'<div class="quote"><div class="q">reply draft (not scored)</div>{e(p["reply_draft"])}</div>'
    return f'<div class="pan">{h}</div>'

def card_html(c):
    vs = c["variants"]; order = [v for v in ("v0", "v1", "v2") if v in vs]
    maxtok = max(((vs[v].get("input_tokens") or 0) + (vs[v].get("output_tokens") or 0)) for v in order) or 1
    cols = "".join(panel(v, vs[v], maxtok) for v in order)
    reps = " · ".join(f'gyo@{v}: {vs[v]["reps_correct"]}/{vs[v]["reps_total"]} runs correct' for v in order if vs[v].get("reps_total"))
    return f"""<div class="card"><div class="hd"><div><div class="repo">astral-sh/uv · issue</div>
<div class="ttl"><span class="num">#{c['task']}</span> {e(c['title'])}</div></div>
<div class="gold"><div class="k">expected (gold)</div><div class="v">{gold_pills(c['gold'])}</div></div></div>
<div class="cols c{len(order)}">{cols}</div>
<div class="ft"><span>{e(reps)}</span><span>traced with Sentry Agent Tracing</span></div></div>"""

with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1176, "height": 600}, device_scale_factor=2)
    for c in data:
        pg.set_content(f"<style>{CSS}</style><body>{card_html(c)}</body>")
        pg.locator(".card").screenshot(path=str(outdir / f"gyo-card-{c['task']}.png"))
        print("rendered", outdir / f"gyo-card-{c['task']}.png")
    b.close()
