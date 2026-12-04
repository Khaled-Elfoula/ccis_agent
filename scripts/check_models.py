"""Check every model in the configured chain: reachable, key accepted, tools, shape.

The one check a test suite cannot make, because it needs the network and a real key.
Run it once after setting the keys, and again after changing the chain:

Usage: py scripts/check_models.py

For each model it prints whether the provider was reachable, whether the key was
accepted, whether the model answered text, and whether it called a tool, with the
shape of each reply. Nothing here prints a key.
"""

import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.llm import ProviderError, ToolSpec, build_providers  # noqa: E402
from agent.llm.types import user_message  # noqa: E402

TIMEOUT = 30.0
AUTH_STATUS = {401, 403}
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


@dataclass
class Probe:
    """One question put to one model: whether it worked, and what came back."""

    ok: bool
    shape: str
    error: str | None = None
    status: int | None = None


def check_text(provider, timeout: float = TIMEOUT) -> Probe:
    """Run one plain question and report the shape of the reply."""
    try:
        reply = provider.complete(
            "You are a connectivity check.", [user_message(TEXT_PROMPT)], None, timeout=timeout
        )
    except ProviderError as exc:
        return Probe(False, "no reply", str(exc), exc.status)
    text = (reply.text or "").strip()
    shape = f"text={text!r}, tool_calls={len(reply.tool_calls)}"
    if not text:
        return Probe(False, "empty reply", "empty reply")
    return Probe(True, shape)


def check_tools(provider, timeout: float = TIMEOUT) -> Probe:
    """Run one question that needs a tool and report the call it made."""
    try:
        reply = provider.complete(
            "You are a connectivity check.",
            [user_message(TOOL_PROMPT)],
            [PROBE_TOOL],
            timeout=timeout,
        )
    except ProviderError as exc:
        return Probe(False, "no reply", str(exc), exc.status)
    for call in reply.tool_calls:
        if call.name == PROBE_TOOL.name:
            return Probe(True, f"{call.name} {call.arguments}")
    return Probe(False, "no tool call", "the model answered without calling the tool")


def reachable(probe: Probe) -> bool:
    """True when the provider answered at all: an HTTP status means it was reached."""
    return probe.error is None or probe.status is not None


def key_accepted(probe: Probe) -> bool:
    """True unless the provider rejected the key itself."""
    return probe.status not in AUTH_STATUS


def report(
    provider,
    timeout: float = TIMEOUT,
    text: Probe | None = None,
    tools: Probe | None = None,
) -> list[str]:
    """The printed facts for one model, probing it when no probe is given."""
    text = check_text(provider, timeout) if text is None else text
    tools = check_tools(provider, timeout) if tools is None else tools
    lines = [
        provider.key,
        f"  reachable: {'yes' if reachable(text) else 'no'}",
        f"  key accepted: {'yes' if key_accepted(text) else 'no'}",
        f"  text: {'yes' if text.ok else 'no'} (shape: {text.shape})",
        f"  tool calls: {'yes' if tools.ok else 'no'} (shape: {tools.shape})",
    ]
    if text.error:
        lines.append(f"  error: {text.error}")
    return lines


def main(providers=None, timeout: float = TIMEOUT) -> int:
    """Check every provider in the chain and say which one can serve a turn."""
    chain = build_providers() if providers is None else list(providers)
    if not chain:
        print("no provider is configured: set GEMINI_API_KEY or PRIMARY_PROVIDER_API_KEY")
        return 1

    print("chain: " + " -> ".join(provider.key for provider in chain))
    answering = 0
    for provider in chain:
        text = check_text(provider, timeout)
        tools = check_tools(provider, timeout)
        print()
        print("\n".join(report(provider, timeout, text, tools)))
        if text.ok:
            answering += 1
        if getattr(provider, "kind", "") == "openai":
            if tools.ok:
                print("  tool calls work: set PRIMARY_PROVIDER_LAST=0 to put the gateway first")
            else:
                print("  keep PRIMARY_PROVIDER_LAST=1 to leave the gateway last")

    if not answering:
        print()
        print("no model answered: check the keys, the model names and the network")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
