"""Verify a model end to end before it may be activated."""

import json
import time
from dataclasses import dataclass

import httpx

from coder_ai.compatibility import assess_model
from coder_ai.compatibility.schema import SUITABLE, Assessment
from coder_ai.core.ollama_client import OllamaClient
from coder_ai.hardware.models import HardwareProfile
from coder_ai.models.discovery import discover_models
from coder_ai.models.schema import OllamaStatus
from coder_ai.tools.capability import CapabilityGate
from coder_ai.tools.validation import (
    FAILED as TOOL_FAILED,
    NOT_OBSERVED as TOOL_NOT_OBSERVED,
    TEXT_ONLY as TOOL_TEXT_ONLY,
    VERIFIED as TOOL_VERIFIED,
    validate_tool_calling,
)

TOOL_NOT_TESTED = "not_tested"
__all__ = ["TOOL_FAILED", "TOOL_NOT_OBSERVED", "TOOL_NOT_TESTED", "TOOL_TEXT_ONLY",
           "TOOL_VERIFIED", "VerificationResult", "check_tool_calling", "describe", "verify_model"]

INFERENCE_PROMPT = "Reply with exactly the word: ready"
INFERENCE_OPTIONS = {"temperature": 0, "num_predict": 16}
_ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError)


@dataclass(frozen=True)
class VerificationResult:
    """Each verification stage, reported separately."""

    model: str
    discovered: bool
    inspected: bool
    assessment: Assessment | None
    completion_capable: bool | None
    inference_ok: bool
    inference_latency_seconds: float | None
    inference_reply: str | None
    tool_check: str
    tool_detail: str | None
    problems: tuple[str, ...]

    @property
    def verified(self) -> bool:
        """Return True only if every essential stage passed."""
        return (self.discovered and self.inspected and self.inference_ok
                and self.completion_capable is not False
                and self.assessment is not None and self.assessment.classification in SUITABLE)


def check_tool_calling(client: OllamaClient, name: str) -> tuple[str, str]:
    """Run the structured tool-call test; return (status, reason). Nothing is executed."""
    result = validate_tool_calling(client, name)
    return result.status, result.reason


def _inference(client: OllamaClient, name: str, build: str | None = None
               ) -> tuple[bool, float | None, str | None, str | None]:
    """Run one tiny local prompt (recorded in the audit journal); return ok, latency, reply
    and error. build is the digest Ollama already reported for the model, if any."""
    from coder_ai.providers.audited import invocation

    started = time.perf_counter()
    with invocation("ollama", name, "setup_check", build=build, messages=1) as call:
        try:
            message = client.chat_once([{"role": "user", "content": INFERENCE_PROMPT}],
                                       options=INFERENCE_OPTIONS, model=name)
        except _ERRORS as error:
            call.fail(error)
            return False, None, None, f"The test prompt failed: {error}"
    latency = round(time.perf_counter() - started, 2)
    reply = str(message.get("content") or "").strip()
    if not reply:
        return False, latency, None, "The model returned an empty reply."
    return True, latency, reply[:80], None


def verify_model(
    client: OllamaClient,
    status: OllamaStatus,
    name: str,
    profile: HardwareProfile,
    gate: CapabilityGate | None = None,
) -> VerificationResult:
    """Discover, inspect, reassess and test one model; only the test result is saved."""
    problems: list[str] = []
    inventory = discover_models(client, status, inspect={name})
    model = inventory.find(name)
    if model is None:
        detail = "; ".join(inventory.errors) or "it is not in Ollama's model list"
        return VerificationResult(name, False, False, None, None, False, None, None,
                                  TOOL_NOT_TESTED, None, (f"Ollama cannot find {name}: {detail}",))

    inspected = model.inspected and model.inspection_error is None
    if not inspected:
        problems.append(f"Could not read {name}'s metadata: {model.inspection_error}")
    assessment = assess_model(model, profile)
    if assessment.classification not in SUITABLE:
        problems.append(f"Reassessment: {assessment.summary}")
        return VerificationResult(model.name, True, inspected, assessment,
                                  model.has_capability("completion"), False, None, None,
                                  TOOL_NOT_TESTED, None, tuple(problems))

    completion = model.has_capability("completion")
    if completion is False:
        problems.append(f"{name} does not support text generation.")

    inference_ok, latency, reply, error = _inference(client, model.name, model.digest)
    if error:
        problems.append(error)

    if not inference_ok:
        tool, detail = TOOL_NOT_TESTED, None
    elif model.has_capability("tools"):
        if gate is not None:
            capability = gate.verify(client, model.name, model.digest, status.api_version)
            tool, detail = capability.state, capability.detail
        else:
            tool, detail = check_tool_calling(client, model.name)
    else:
        tool, detail = TOOL_NOT_TESTED, "Ollama does not report tool support for this model."

    return VerificationResult(model.name, True, inspected, assessment, completion,
                              inference_ok, latency, reply, tool, detail, tuple(problems))


def describe(result: VerificationResult) -> list[tuple[str, str]]:
    """Return (status, text) lines describing each verification stage."""
    lines = [("OK" if result.discovered else "FAIL", "Model discovered by Ollama")]
    if not result.discovered:
        return lines
    lines.append(("OK" if result.inspected else "FAIL", "Metadata inspected"))
    if result.assessment is not None:
        suitable = result.assessment.classification in SUITABLE
        lines.append(("OK" if suitable else "FAIL",
                      f"Compatibility reassessed: {result.assessment.classification}"))
    if result.inference_ok:
        lines.append(("OK", f"Local inference test passed in {result.inference_latency_seconds}s "
                            f"(reply: {json.dumps(result.inference_reply)})"))
    elif result.assessment is not None and result.assessment.classification in SUITABLE:
        lines.append(("FAIL", "Local inference test failed"))
    tool_status = {TOOL_VERIFIED: "OK", TOOL_NOT_TESTED: "INFO"}.get(result.tool_check, "WARN")
    lines.append((tool_status, f"Tool calling: {result.tool_check.replace('_', ' ')}"
                               + (f" - {result.tool_detail}" if result.tool_detail else "")))
    return lines
