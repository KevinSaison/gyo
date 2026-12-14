"""Gyo, Day 1 spike.

Proves the stack before we build anything else:
  1. one agent run with one tool call reaches Sentry with model, tool and token spans
  2. Sentry computes a cost for the chosen model
  3. the run shows up in Explore > Agents > Conversations

Run:  python spike.py            (uses MODEL from .env)
      python spike.py --model qwen/qwen3-235b-a22b-2507
"""

from __future__ import annotations

import argparse
import asyncio
import os
import uuid

import sentry_sdk
import sentry_sdk.ai
from dotenv import load_dotenv
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from sentry_sdk.integrations.openai import OpenAIIntegration
from sentry_sdk.integrations.pydantic_ai import PydanticAIIntegration

AGENT_NAME = "Gyo"
DEFAULT_MODEL = "openai/gpt-oss-120b"  # open-weight, priced on OpenRouter

# A real-looking issue so the model has a reason to call the tool.
SAMPLE_ISSUE = (
    "Issue #4821: Crash on startup after upgrading to 2.3.0\n\n"
    "After `pip install -U mylib`, importing it raises "
    "`AttributeError: module 'mylib' has no attribute 'config'`. "
    "Worked fine on 2.2.x. Python 3.12, Ubuntu 24.04."
)

REPO_LABELS = ["bug", "regression", "documentation", "enhancement", "question", "packaging"]


class Triage(BaseModel):
    label: str
    reason: str


def init_sentry(dsn: str | None, release: str, transport=None) -> None:
    """Sentry setup shared by the spike and later by the real agent."""
    sentry_sdk.init(
        dsn=dsn,
        transport=transport,
        release=release,
        environment=os.getenv("SENTRY_ENVIRONMENT", "spike"),
        traces_sample_rate=1.0,
        # Prompts, outputs and tool I/O must be captured for AI Spans and Conversations.
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
        integrations=[
            # handled_tool_call_exceptions: report tool errors Pydantic AI swallows (silent failures)
            PydanticAIIntegration(handled_tool_call_exceptions=True),
        ],
        # Pydantic AI already reports the chat spans; the OpenAI client would double them.
        disabled_integrations=[OpenAIIntegration()],
    )


def build_agent(model: Model) -> Agent[None, Triage]:
    agent = Agent(
        model,
        name=AGENT_NAME,
        output_type=Triage,
        instructions=(
            "You triage GitHub issues. Always call list_labels first, "
            "then pick exactly one label from that list."
        ),
    )

    @agent.tool_plain
    def list_labels() -> list[str]:
        """Return the labels available in this repository."""
        return REPO_LABELS

    return agent


def openrouter_model(name: str) -> Model:
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        raise SystemExit("OPENROUTER_API_KEY is missing from .env")
    import polite_http  # waits and retries on 429 instead of failing the run
    return OpenAIChatModel(name, provider=OpenRouterProvider(api_key=key, app_title="Gyo",
                                                             http_client=polite_http.client()))


async def run_once(agent: Agent[None, Triage], variant: str = "spike") -> Triage:
    conversation_id = f"conv_{variant}_{uuid.uuid4().hex[:12]}"
    with sentry_sdk.isolation_scope():
        sentry_sdk.set_user({"id": "gyo-spike", "username": "gyo-spike"})
        sentry_sdk.set_tag("variant", variant)
        sentry_sdk.ai.set_conversation_id(conversation_id)
        result = await agent.run(SAMPLE_ISSUE)
    usage = result.usage
    print(f"conversation id : {conversation_id}")
    print(f"output          : {result.output}")
    print(f"tokens          : in={usage.input_tokens} out={usage.output_tokens} requests={usage.requests}")
    return result.output


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=os.getenv("MODEL", DEFAULT_MODEL))
    args = parser.parse_args()

    dsn = (os.getenv("SENTRY_DSN") or "").strip().strip("'\"")
    if not dsn:
        raise SystemExit("SENTRY_DSN is missing from .env")
    if not dsn.startswith("https://") or "@" not in dsn or ".sentry.io/" not in dsn:
        raise SystemExit(
            "SENTRY_DSN doesn't look like a DSN. It must be the full URL, e.g.\n"
            "  SENTRY_DSN=https://abc123...@o123456.ingest.de.sentry.io/4501234567890\n"
            "Find it in Sentry: Settings > Projects > (your project) > Client Keys (DSN)."
        )

    init_sentry(dsn, release="gyo@spike")
    print(f"model           : {args.model}")
    asyncio.run(run_once(build_agent(openrouter_model(args.model))))
    sentry_sdk.flush(timeout=10)
    print("\nSent. Now check Sentry (see README, 'Day 1 checks').")


if __name__ == "__main__":
    main()
