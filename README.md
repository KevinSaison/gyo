# Gyo: Day 1 spike

Goal: decide by tonight whether the stack (Pydantic AI + OpenRouter open-weight model + Sentry) is good enough to build on.

## Setup (5 minutes)

1. Get an OpenRouter API key at openrouter.ai (add a few dollars of credit; the spike costs under one cent).
2. In this folder:

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env    # then paste SENTRY_DSN and OPENROUTER_API_KEY
```

3. Optional offline check (no keys needed): `python selftest_spike.py` should end with 7 PASS lines.
4. Real run: `python spike.py`, then run it two more times so the dashboards have a few points.

## Day 1 checks in Sentry

Open your `gyo` project and tick each one.

| # | Where in Sentry | What you should see | If it fails |
| --- | --- | --- | --- |
| 1 | Dashboards → search "Agents" → Overview | Agent **Gyo**, LLM calls, tokens, 1 tool call per run | Check the DSN; wait 1–2 min; rerun |
| 2 | Same page, traces table → click a trace (AI Spans) | `invoke_agent Gyo` → `chat …` → `execute_tool list_labels` → `chat …`, with prompts and outputs visible | If prompts are missing, `data_collection` is not applied |
| 3 | Overview traces table, **Total cost** column / Models dashboard | A cost above $0 | Model name not in Sentry's price lists: try another OpenRouter model (`--model …`) |
| 4 | Explore → Agents → Conversations | One conversation per run, user `gyo-spike`, tool `list_labels` | Note the conversation id the script printed and search it |
| 5 | Overview "Agent Runs" | Release `gyo@spike` | Cosmetic, not blocking |

## Go / no-go

- **Go** if checks 1, 2 and 4 pass. Check 3 failing is not blocking: we can send our own cost per span.
- **No-go on the harness** if no tool span appears: switch to the OpenAI Agents SDK (it also infers conversation IDs).
- **Model choice**: run once with `--model qwen/qwen3-235b-a22b-2507` (or any open-weight model on OpenRouter) to find our comparison model; keep the one whose cost shows up.

Send back: a screenshot of the AI Spans view, the cost value, and whether Conversations shows the run.
