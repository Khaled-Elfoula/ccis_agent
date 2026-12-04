"""Check every model in the configured chain: reachable, answers text, calls tools.

The one check a test suite cannot make, because it needs the network and a real key.
Run it once after setting the keys, and again after changing the chain:

Usage: py scripts/check_models.py

Nothing here prints a key. A model that cannot call tools is still usable as an answer
model, so the script says whether PRIMARY_PROVIDER_LAST should be set.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.llm import ProviderError, ToolSpec, build_providers  # noqa: E402
from agent.llm.types import user_message  # noqa: E402

TIMEOUT = 30.0
TEXT_PROMPT = "Answer with the single word: ready"
TOOL_PROMPT = "Call the report_city tool with the city Riyadh. Do not answer in words."
PROBE_TOOL = ToolSpec(
    name="report_city",
    description="Report the city you were asked about.",
    parameters={
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
)


def check_text(provider, timeout: float = TIMEOUT) -> str:
    """Run one plain question: "ok", or what went wrong."""
    try:
        reply = provider.complete(
            "You are a connectivity check.", [user_message(TEXT_PROMPT)], None, timeout=timeout
        )
    except ProviderError as exc:
        return f"failed: {exc}"
    return "ok" if (reply.text or "").strip() else "failed: empty reply"


def check_tools(provider, timeout: float = TIMEOUT) -> str:
    """Run one question that needs a tool: "ok", or what went wrong."""
    try:
        reply = provider.complete(
            "You are a connectivity check.",
            [user_message(TOOL_PROMPT)],
            [PROBE_TOOL],
            timeout=timeout,
        )
    except ProviderError as exc:
        return f"failed: {exc}"
    if any(call.name == PROBE_TOOL.name for call in reply.tool_calls):
        return "ok"
    return "missing: the model answered without calling the tool"


def main(providers=None, timeout: float = TIMEOUT) -> int:
    """Check every provider in the chain and say which one can serve a turn."""
    chain = build_providers() if providers is None else list(providers)
    if not chain:
        print("no provider is configured: set GEMINI_API_KEY or PRIMARY_PROVIDER_API_KEY")
        return 1

    answering = 0
    for provider in chain:
        text = check_text(provider, timeout)
        tools = check_tools(provider, timeout)
        print(f"{provider.key}: text {text}; tool calls {tools}")
        if text == "ok":
            answering += 1
        if getattr(provider, "kind", "") == "openai" and tools != "ok":
            print("  the gateway cannot call tools: set PRIMARY_PROVIDER_LAST=1 to keep it last")

    if not answering:
        print("no model answered: check the keys, the model names and the network")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
