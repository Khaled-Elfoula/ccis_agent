"""Check every model in the configured chain with a short two-step tool conversation.

The one check a test suite cannot make, because it needs the network and a real key.
Run it once after setting the keys, and again after changing the chain:

Usage: py scripts/check_models.py

Each model is asked to call a dummy tool, is given the result, and is asked again:
the second request is the one a Gemini 3-family model rejects with a 400 when the
thought signature of the function call is not sent back, so it must be answered.
Nothing here prints a key.
"""

import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.llm import ProviderError, ToolSpec, build_providers  # noqa: E402
from agent.llm.types import tool_call_turn, tool_result_turn, user_message  # noqa: E402

TIMEOUT = 30.0
AUTH_STATUS = {401, 403}
STEPS = 2
SYSTEM = "You are a connectivity check."
TOOL_PROMPT = "Call the report_city tool with the city Riyadh. Do not answer in words."
AGAIN = "Call the report_city tool again with the city Riyadh."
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
    """One model put through the two-step conversation."""

    ok: bool
    shape: str
    error: str | None = None
    status: int | None = None
    tool_calls: int = 0


def check_two_step(provider, timeout: float = TIMEOUT) -> Probe:
    """Ask for the dummy tool twice: the second request follows a function response.

    Step 1 shows that function calling works. Step 2 is the request a Gemini 3-family
    model rejects with a 400 when the thought signature of the call is not sent back,
    so it must be answered, whether the model calls the tool again or writes text.
    """
    messages = [user_message(TOOL_PROMPT)]
    calls = 0
    for step in range(1, STEPS + 1):
        try:
            reply = provider.complete(SYSTEM, messages, [PROBE_TOOL], timeout=timeout)
        except ProviderError as exc:
            return Probe(False, f"step {step}: no reply", str(exc), exc.status, calls)
        call = next(
            (item for item in reply.tool_calls if item.name == PROBE_TOOL.name), None
        )
        if call is None:
            if step == 1:
                return Probe(
                    False,
                    "step 1: no tool call",
                    "the model answered without calling the tool",
                    None,
                    calls,
                )
            return Probe(
                True, f"{PROBE_TOOL.name} x{calls}, then a text answer", None, None, calls
            )
        calls += 1
        messages.append(tool_call_turn(reply))
        messages.append(
            tool_result_turn(call, {"city": call.arguments.get("city"), "next": AGAIN})
        )
    return Probe(True, f"{PROBE_TOOL.name} x{calls}", None, None, calls)


def reachable(probe: Probe) -> bool:
    """True when the provider answered at all: an HTTP status means it was reached."""
    return probe.error is None or probe.status is not None


def key_accepted(probe: Probe) -> bool:
    """True unless the provider rejected the key itself."""
    return probe.status not in AUTH_STATUS


def report(provider, probe: Probe) -> list[str]:
    """The printed facts for one model: pass or fail, and why."""
    if probe.ok:
        return [f"{provider.key}: pass ({probe.shape})"]
    lines = [f"{provider.key}: fail ({probe.shape})"]
    if probe.error:
        lines.append(f"  error: {probe.error}")
    return lines


def gateway_report(provider, probe: Probe) -> list[str]:
    """The extra facts for the gateway: reachable, key accepted and tool calls."""
    supported = "yes" if probe.tool_calls else "no"
    lines = [
        f"  reachable: {'yes' if reachable(probe) else 'no'}",
        f"  key accepted: {'yes' if key_accepted(probe) else 'no'}",
        f"  tool calls supported: {supported}",
    ]
    if not probe.tool_calls:
        lines.append(
            "  the gateway cannot serve a turn: tool calls are not emulated, "
            "it stays last in the chain"
        )
    return lines


def main(providers=None, timeout: float = TIMEOUT) -> int:
    """Put every provider in the chain through the two-step conversation."""
    chain = build_providers() if providers is None else list(providers)
    if not chain:
        print("no provider is configured: set GEMINI_API_KEY or PRIMARY_PROVIDER_API_KEY")
        return 1

    print("chain: " + " -> ".join(provider.key for provider in chain))
    passing = 0
    for provider in chain:
        probe = check_two_step(provider, timeout)
        print()
        print("\n".join(report(provider, probe)))
        if getattr(provider, "kind", "") == "openai":
            print("\n".join(gateway_report(provider, probe)))
        if probe.ok:
            passing += 1

    print()
    if not passing:
        print("no model passed the two-step tool conversation: check the keys and the network")
        return 1
    print(f"{passing} of {len(chain)} models passed the two-step tool conversation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
