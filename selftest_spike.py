"""Offline check of the Sentry wiring: no API key, no DSN, no network.

A fake model calls the tool and returns a result; a fake transport captures what
Sentry would send. We then assert that agent, chat and tool spans exist and carry
tokens, the conversation ID and the user.
"""

from __future__ import annotations

import asyncio
import json

import sentry_sdk
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sentry_sdk.transport import Transport

import spike


class CaptureTransport(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.items: list[dict] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            raw = item.payload.get_bytes()
            try:
                self.items.append({"type": item.type, "body": json.loads(raw)})
            except ValueError:
                pass


def fake_model(messages, info: AgentInfo) -> ModelResponse:
    called = any(isinstance(p, ToolReturnPart) for m in messages for p in getattr(m, "parts", []))
    if not called:
        part = ToolCallPart(tool_name="list_labels", args={})
    else:
        out = info.output_tools[0].name
        part = ToolCallPart(tool_name=out, args={"label": "regression", "reason": "worked on 2.2.x"})
    return ModelResponse(parts=[part], usage=RequestUsage(input_tokens=120, output_tokens=30))


def all_spans(items: list[dict]) -> list[dict]:
    spans = []
    for it in items:
        body = it["body"]
        if it["type"] == "transaction":
            spans.append({**body.get("contexts", {}).get("trace", {}), "description": body.get("transaction")})
            spans.extend(body.get("spans", []))
        elif it["type"] == "span":
            spans.extend(body.get("items", [body]))
    return spans


def main() -> None:
    transport = CaptureTransport()
    spike.init_sentry("https://k@o0.ingest.sentry.io/0", release="gyo@selftest", transport=transport)
    agent = spike.build_agent(FunctionModel(fake_model, model_name="openai/gpt-oss-120b"))
    asyncio.run(spike.run_once(agent, variant="selftest"))
    sentry_sdk.flush(timeout=5)

    spans = all_spans(transport.items)
    print(f"\ncaptured {len(transport.items)} envelope items, {len(spans)} spans")
    for s in spans:
        data = s.get("data") or s.get("attributes") or {}
        flat = {k: (v.get("value") if isinstance(v, dict) and "value" in v else v) for k, v in data.items()}
        keys = [k for k in flat if k.startswith("gen_ai.") and any(t in k for t in ("usage", "conversation", "tool.name", "agent.name", "request.model"))]
        print(f"- op={s.get('op') or flat.get('sentry.op')} name={s.get('description') or s.get('name')}")
        for k in sorted(keys):
            print(f"    {k} = {flat[k]}")

    text = json.dumps(transport.items)
    checks = {
        "agent span": "invoke_agent" in text,
        "chat span": "gen_ai.chat" in text or '"chat ' in text,
        "tool span": "execute_tool" in text,
        "input tokens": "gen_ai.usage.input_tokens" in text,
        "conversation id": "conv_selftest_" in text,
        "user": "gyo-spike" in text,
        "variant tag": "selftest" in text,
    }
    print()
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
