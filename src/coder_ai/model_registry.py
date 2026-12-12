"""The model registry: the active provider's models, their availability and capabilities.

Core policy (ADR-020), on top of the provider-neutral types in providers/models.py:
- Only the active provider is asked. No other provider is created, contacted or given
  credentials, and nothing falls back to another provider or model.
- Discovery is live and cached in memory for the session only; refresh() forgets it. Nothing
  about availability is written to disk. Only empirical tool-call results are stored, by the
  capability gate, per provider, model and exact build.
- Remote models are refused (ADR-015): there is no consent for sending data off this computer
  yet. check_local() is called before anything is sent to a model, and eligible() before a
  model is selected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from coder_ai.providers.base import (
    ChatProvider,
    ProviderConfigurationError,
    ProviderError,
    ProviderUnavailable,
    UnsupportedCapability,
)
from coder_ai.providers.models import (
    Availability,
    CapabilityProfile,
    CapabilityStatus,
    Evidence,
    ModelDescriptor,
    ModelRef,
    Support,
    resolve_profile,
)

if TYPE_CHECKING:
    from coder_ai.context.limits import ContextSettings, ContextWindow
    from coder_ai.tools.capability import CapabilityGate


def record_refusal(provider: ChatProvider, model: str, reason: str, message: str) -> None:
    """Record a refused model in the audit journal (a critical event).

    The refusal stands even if it cannot be recorded; the journal reports that failure.
    """
    from coder_ai import audit
    from coder_ai.audit import AuditEvent, ErrorSummary, Outcome, ProviderIdentity, Resource
    from coder_ai.audit import ResourceKind

    provider_id = provider.info.id
    identity = ProviderIdentity(provider_id if audit.is_provider_id(provider_id) else "unknown",
                                audit.identifier(model))
    audit.get_journal().record(AuditEvent(
        "security.refused", Outcome.REFUSED, audit.actor("model_registry"),
        resource=Resource(ResourceKind.MODEL, audit.identifier(model)), provider=identity,
        error=ErrorSummary("model_refused", message), metadata={"reason": reason}))


class ModelRefused(ProviderConfigurationError):
    """CODER AI will not use or select this model; nothing was sent to it."""

    kind = "model_refused"


def remote_refusal(model: str, provider_name: str) -> str:
    """Explain why a remote model is refused, without suggesting a workaround."""
    return (f"{model} runs remotely through {provider_name}, not on this computer, so "
            "requests to it would send your data elsewhere. CODER AI does not use remote models "
            "until consent for sending data off this computer exists (ADR-015). Nothing was "
            "sent. Choose a local model: `coder models list` shows them.")


def location(descriptor: ModelDescriptor) -> str:
    """Return 'local', 'remote (refused)' or 'unknown' for display."""
    if descriptor.remote is None:
        return "unknown"
    return "remote (refused)" if descriptor.remote else "local"


class ModelRegistry:
    """Discover and describe the active provider's models; never touches another provider."""

    def __init__(self, provider: ChatProvider, gate: CapabilityGate | None = None) -> None:
        """Use the active provider and, optionally, the gate holding tool-call test results."""
        self.provider = provider
        self.gate = gate
        self._models: list[ModelDescriptor] | None = None
        self._details: dict[ModelRef, ModelDescriptor] = {}

    def __repr__(self) -> str:
        """Describe the registry without contacting the provider."""
        return f"ModelRegistry({self.provider.info.id!r})"

    @property
    def provider_id(self) -> str:
        """Return the active provider's id."""
        return self.provider.info.id

    def ref(self, model: str) -> ModelRef:
        """Return the identity of a model name, normalized by the provider's adapter."""
        return ModelRef(self.provider_id, self.provider.normalize_model_id(model))

    def for_provider(self, provider: ChatProvider) -> ModelRegistry:
        """Return a registry for a replacement provider instance.

        The session cache is kept only if the new instance is the same provider at the same
        endpoint (a model switch); otherwise discovery starts again.
        """
        registry = ModelRegistry(provider, self.gate)
        old, new = self.provider.info, provider.info
        if (old.id, old.endpoint) == (new.id, new.endpoint):
            registry._models, registry._details = self._models, dict(self._details)
        return registry

    def refresh(self) -> None:
        """Forget discovered models, so the next request asks the provider again."""
        self._models = None
        self._details.clear()

    def models(self) -> list[ModelDescriptor]:
        """Return the provider's models, asking it once per session.

        Raises UnsupportedCapability if the provider cannot list models and another
        ProviderError if it cannot be reached; failures are not cached.
        """
        if self._models is None:
            self._models = list(self.provider.describe_models())
        return list(self._models)

    def lookup(self, model: str) -> ModelDescriptor:
        """Return a model's description with its availability; never raises ProviderError.

        Available: the provider lists it. Not installed: the provider answered without it.
        Unknown: the provider cannot list models or could not be reached; the configured
        model is still returned, with the reason.
        """
        ref = self.ref(model)
        name = self.provider.info.name
        try:
            listed = self.models()
        except UnsupportedCapability:
            return ModelDescriptor(ref, model.strip(), availability=Availability.UNKNOWN,
                                   detail=f"{name} cannot list its models.")
        except ProviderError as error:
            return ModelDescriptor(ref, model.strip(), availability=Availability.UNKNOWN,
                                   detail=f"Could not ask {name} for its models: {error}")
        found = next((item for item in listed if item.ref == ref), None)
        if found is None:
            return ModelDescriptor(ref, model.strip(), availability=Availability.NOT_INSTALLED,
                                   detail=f"{name} does not have {ref.model_id}.")
        return found

    def details(self, model: str) -> ModelDescriptor:
        """Return lookup() plus the provider's extra metadata for an available, local model.

        Remote models get no further request, since even a metadata request might reach the
        remote service. If the details cannot be read, the listed description is returned.
        """
        listed = self.lookup(model)
        if listed.availability is not Availability.AVAILABLE or listed.remote:
            return listed
        if listed.ref not in self._details:
            try:
                described = self.provider.describe_model(listed.ref.model_id, listed)
            except ProviderError:
                described = None
            if described is None or described.ref != listed.ref:
                return listed
            self._details[listed.ref] = described
        return self._details[listed.ref]

    def tool_evidence(self, descriptor: ModelDescriptor) -> CapabilityStatus | None:
        """Return the saved tool-call test result for this exact build, or None if untested."""
        if self.gate is None or not descriptor.build_id:
            return None
        from coder_ai.tools.capability import CAP_FAILED, CAP_VERIFIED

        capability = self.gate.known(descriptor.ref.model_id, descriptor.build_id,
                                     descriptor.ref.provider_id)
        if capability is None:
            return None
        if capability.state == CAP_VERIFIED:
            support = Support.SUPPORTED
        elif capability.state == CAP_FAILED:
            support = Support.UNKNOWN
        else:
            support = Support.UNSUPPORTED
        detail = f"tested {capability.validated_at or 'earlier'}: {capability.state}"
        return CapabilityStatus(support, Evidence.VERIFIED_TEST, detail)

    def tool_state(self, descriptor: ModelDescriptor) -> str:
        """Return the tool-call test state for this exact build in words, for display."""
        if not self.provider.capabilities.native_tool_calling:
            return "unsupported"
        if self.gate is None or not descriptor.build_id:
            return "not tested"
        capability = self.gate.known(descriptor.ref.model_id, descriptor.build_id,
                                     descriptor.ref.provider_id)
        return "not tested" if capability is None else capability.state.replace("_", " ")

    def profile(self, model: str, descriptor: ModelDescriptor | None = None) -> CapabilityProfile:
        """Return the model's resolved capability profile."""
        descriptor = descriptor or self.details(model)
        return resolve_profile(descriptor.ref, self.provider.capabilities, descriptor,
                               self.tool_evidence(descriptor))

    def context_window(self, model: str, settings: ContextSettings,
                       descriptor: ModelDescriptor | None = None) -> ContextWindow:
        """Return the usable context window and how it is known (the existing rules).

        A descriptor from details() for the same model already holds the provider's model
        maximum, read by the same rule as max_context(), so it is not asked for again.
        """
        from coder_ai.context.limits import model_max_context, resolve_window, runtime_context

        model_max = None
        if descriptor is not None and descriptor.ref == self.ref(model):
            model_max = descriptor.context_length
        if model_max is None:
            model_max = model_max_context(self.provider, model)
        return resolve_window(runtime_context(self.provider, model), model_max, settings,
                              self.provider.info.name)

    def eligible(self, model: str) -> ModelDescriptor:
        """Return the model if it may be selected; raise ModelRefused with the reason if not.

        For local providers, only models that are not reported as remote are eligible.
        Cloud API providers rely on the egress gate instead of this remote-model guard.
        """
        descriptor = self.lookup(model)
        name = self.provider.info.name
        if descriptor.availability is Availability.NOT_INSTALLED:
            raise ModelRefused(f"{descriptor.ref.model_id} is not installed in {name}. "
                               "`coder models list` shows the installed models.")
        if descriptor.availability is Availability.UNKNOWN:
            raise ModelRefused(f"{model.strip()} cannot be selected: its availability is "
                               f"unknown. {descriptor.detail}")
        if not self.provider.info.local:
            return descriptor
        if descriptor.remote:
            message = remote_refusal(descriptor.ref.model_id, name)
            record_refusal(self.provider, descriptor.ref.model_id, "remote_model", message)
            raise ModelRefused(message)
        return descriptor

    def check_local(self, model: str) -> None:
        """Refuse a remote model before anything is sent to it.

        Raises ModelRefused if a *local* provider reports the model as remote, and
        ProviderUnavailable if the provider lists models but could not be asked, so a model
        is never used without knowing it is local. Cloud API providers skip the remote-model
        guard; Phase 6.0 egress consent applies before data leaves this machine.

        Only a cached "available" entry is trusted. Any other cached answer is asked again
        once, since the model may have been added meanwhile, possibly as a remote one.
        """
        if not self.provider.info.local:
            return
        if not self.provider.capabilities.model_listing:
            return
        cached = self._models is not None
        descriptor = self.lookup(model)
        if cached and descriptor.availability is not Availability.AVAILABLE:
            self.refresh()
            descriptor = self.lookup(model)
        if descriptor.remote:
            message = remote_refusal(descriptor.ref.model_id, self.provider.info.name)
            record_refusal(self.provider, descriptor.ref.model_id, "remote_model", message)
            raise ModelRefused(message)
        if descriptor.availability is Availability.UNKNOWN:
            reason = descriptor.detail.rstrip()
            if reason and reason[-1] not in ".!?":
                reason += "."
            message = (f"Could not confirm that {model.strip()} runs on this computer. "
                       f"{reason} Nothing was sent.")
            record_refusal(self.provider, model, "unconfirmed_locality", message)
            raise ProviderUnavailable(message)
