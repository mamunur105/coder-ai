"""Central task router: analysis plus provider/model selection (Phase 7.1)."""

from __future__ import annotations

from coder_ai.agent.schema import Task
from coder_ai.model_registry import ModelRefused, ModelRegistry
from coder_ai.providers.base import ChatProvider
from coder_ai.routing.analysis import analyze_task
from coder_ai.routing.reviewers import list_reviewer_status
from coder_ai.routing.types import (
    CAP_EXTERNAL_REVIEW_CLI,
    CAP_NATIVE_TOOL_CALLING,
    TaskAnalysis,
    RoutingDecision,
    _NONE,
)
from coder_ai.tools.capability import Capability


class TaskRouter:
    """Route plan tasks to local execution or external reviewers with explainable rules."""

    def __init__(self, registry: ModelRegistry, capability: Capability | None = None) -> None:
        """Use the active model registry and optional precomputed tool capability."""
        self._registry = registry
        self._capability = capability

    def analyze(self, task: Task) -> TaskAnalysis:
        """Return deterministic analysis for a task."""
        return analyze_task(task)

    def route_execution(
        self,
        task: Task,
        provider: ChatProvider,
        model: str,
        capability: Capability | None = None,
    ) -> RoutingDecision:
        """Validate explicit provider/model for task execution; never pick another provider."""
        analysis = analyze_task(task)
        cap = capability if capability is not None else self._capability
        extra: list[str] = []

        if analysis.role == "reviewer":
            return RoutingDecision(
                analysis,
                "refused",
                "not_execution_task",
                reasons=("This task is classified for external review, not `plan run` execution.",
                          "Use `coder review` for reviewer tasks."),
            )

        if not provider.info.local:
            return RoutingDecision(
                analysis,
                "refused",
                "provider_not_local",
                provider_id=provider.info.id,
                model_id=model,
                reasons=("Only the local Ollama provider may execute plan tasks in Phase 7.1.",
                          "External CLIs are reviewers only."),
            )

        if CAP_NATIVE_TOOL_CALLING in analysis.required_capabilities:
            if cap is None:
                return RoutingDecision(
                    analysis,
                    "refused",
                    "tool_calling_missing",
                    provider_id=provider.info.id,
                    model_id=model,
                    reasons=("Tool-calling capability has not been checked for this model.",),
                )
            if not cap.enabled or cap.model != model:
                return RoutingDecision(
                    analysis,
                    "refused",
                    "tool_calling_missing",
                    provider_id=provider.info.id,
                    model_id=model,
                    reasons=(cap.notice() if cap else "Model has not passed the tool-call test.",),
                )

        try:
            self._registry.eligible(model)
        except ModelRefused as error:
            reason = "model_remote_refused" if "remotely" in str(error).lower() else "model_ineligible"
            return RoutingDecision(
                analysis,
                "refused",
                reason,
                provider_id=provider.info.id,
                model_id=model,
                reasons=(str(error),),
            )

        extra.append("local_executor_selected")
        if CAP_NATIVE_TOOL_CALLING in analysis.required_capabilities:
            extra.append("tool_calling_required")
        extra.append("explicit_selection_valid")
        return RoutingDecision(
            analysis,
            "selected",
            "local_executor_selected",
            provider_id=provider.info.id,
            model_id=model,
            reasons=tuple(extra),
        )

    def route_review(
        self,
        task: Task,
        *,
        reviewer_id: str | None = None,
        allow_executor_task: bool = False,
    ) -> RoutingDecision:
        """Suggest or validate a CLI reviewer; Gemini is never auto-selected."""
        analysis = analyze_task(task)
        if (
            not allow_executor_task
            and analysis.role != "reviewer"
            and CAP_EXTERNAL_REVIEW_CLI not in analysis.required_capabilities
        ):
            return RoutingDecision(
                analysis,
                "refused",
                "reviewer_separate_from_executor",
                reasons=("This task is not classified as an external code-review task.",),
            )

        statuses = {item.reviewer_id: item for item in list_reviewer_status()}

        if reviewer_id is not None:
            from coder_ai.review.registry import normalize_review_provider

            normalized = normalize_review_provider(reviewer_id)
            status = statuses.get(normalized)
            if status is None or not status.probe_enabled:
                return RoutingDecision(
                    analysis,
                    "refused",
                    "no_reviewer_eligible",
                    reviewer_id=normalized,
                    reasons=(status.reason if status else "Unknown reviewer.",),
                )
            if normalized == "gemini-cli":
                return RoutingDecision(
                    analysis,
                    "selected",
                    "reviewer_explicit_unverified",
                    reviewer_id=normalized,
                    reasons=("Gemini CLI read-only mode is not live-verified; explicit use only.",),
                )
            return RoutingDecision(
                analysis,
                "selected",
                "reviewer_explicit",
                reviewer_id=normalized,
            )

        for candidate in ("claude-code", "openai-codex"):
            status = statuses[candidate]
            if status.auto_routing_allowed:
                return RoutingDecision(
                    analysis,
                    "selected",
                    "reviewer_selected",
                    reviewer_id=candidate,
                    reasons=(f"Automatic reviewer: {candidate} is available.",),
                )

        if statuses["gemini-cli"].probe_enabled:
            return RoutingDecision(
                analysis,
                "no_match",
                "gemini_not_auto_routed",
                reviewer_id=_NONE,
                reasons=("Gemini CLI is installed but not eligible for automatic routing.",
                          statuses["gemini-cli"].reason),
            )

        return RoutingDecision(
            analysis,
            "no_match",
            "no_reviewer_eligible",
            reasons=tuple(
                status.reason for status in statuses.values() if status.reason
            ) or ("No CLI reviewer is available.",),
        )