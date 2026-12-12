"""Provider API keys in the operating system's credential store, never in plain text.

Keys are kept only in an OS-backed store: the macOS Keychain, Windows Credential Manager,
or a Secret Service provider on Linux (such as GNOME Keyring or KWallet's Secret Service).
Access goes through the optional ``keyring`` package, but only to these backends: keyring's
own backend selection and configuration are ignored, so a plain-text or file backend is never
used, even if one is installed. If no OS store is available, an error says so; there is no
fallback.

CODER AI reads and writes only its own entries (service ``coder-ai``, account
``<provider>:api-key``) and only for providers that use an API key (ADR-013). Key values never
appear in messages, logs, ``repr()`` or serialized data.

D-002: the OS store is the primary source. Only when the store reports that no key is stored
is the provider's own environment variable (``CODER_AI_<PROVIDER>_API_KEY``) used. A store
that is unavailable, locked or failing is reported, never bypassed. Keys from the environment
are never written anywhere, and credential variables are removed from child-process
environments (``child_environment``).
"""

from __future__ import annotations

import hmac
import importlib
import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, NoReturn

from coder_ai import audit
from coder_ai.audit import Action, AuditEvent, Outcome, Resource, ResourceKind
from coder_ai.providers.base import ProviderConfigurationError
from coder_ai.providers.registry import PROVIDER_ID_PATTERN, ProviderSpec, provider_spec

SERVICE = "coder-ai"
MAX_SECRET_LENGTH = 4096
SOURCE_STORE = "OS credential store"
SOURCE_ENVIRONMENT = "environment variable"
_CREDENTIAL_VARIABLE = re.compile(r"CODER_AI_[A-Z][A-Z0-9]*_API_KEY")
INSTALL_HINT = ("Secure credential storage needs the optional keyring package. "
                "Install it with: pip install 'coder-ai[credentials]'")

# OS-backed keyring backends, by platform, in order of preference: (module, class, label).
SYSTEM_BACKENDS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "darwin": (("keyring.backends.macOS", "Keyring", "macOS Keychain"),),
    "win32": (("keyring.backends.Windows", "WinVaultKeyring", "Windows Credential Manager"),),
    "linux": (("keyring.backends.SecretService", "Keyring", "Secret Service"),
              ("keyring.backends.libsecret", "Keyring", "Secret Service (libsecret)")),
}
_UNAVAILABLE_ADVICE = {
    "darwin": "The macOS Keychain could not be used.",
    "win32": "Windows Credential Manager could not be used.",
    "linux": ("No Secret Service provider is running. Install and unlock one, such as GNOME "
              "Keyring or KeePassXC with Secret Service enabled. Headless systems and "
              "containers usually have none."),
}


class CredentialStoreError(ProviderConfigurationError):
    """The credential store failed. The message never contains a credential."""

    kind = "credential_store_failed"


class CredentialStoreUnavailable(CredentialStoreError):
    """No OS-backed credential store can be used on this system."""

    kind = "credential_store_unavailable"


class CredentialStoreLocked(CredentialStoreError):
    """The credential store is locked or access was denied."""

    kind = "credential_store_locked"


class Secret:
    """A credential value that hides itself from repr, str, formatting and serialization."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        """Hold value; it must be a non-empty string."""
        if not isinstance(value, str) or not value:
            raise ValueError("A credential must be a non-empty string.")
        object.__setattr__(self, "_value", value)

    def reveal(self) -> str:
        """Return the actual value. Only pass it to the provider or the credential store."""
        return self._value

    def __repr__(self) -> str:
        """Return a redacted representation."""
        return "Secret('********')"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        """Return a redacted representation for f-strings and format()."""
        return repr(self)

    def __eq__(self, other: object) -> bool:
        """Compare two secrets in constant time."""
        if not isinstance(other, Secret):
            return NotImplemented
        return hmac.compare_digest(self._value.encode(), other._value.encode())

    __hash__ = None  # type: ignore[assignment]

    def __setattr__(self, name: str, value: Any) -> NoReturn:
        """Refuse changes: a secret is immutable."""
        raise AttributeError("Secret is immutable.")

    def __reduce_ex__(self, protocol: Any) -> NoReturn:
        """Refuse pickling, so a secret is never written out by accident."""
        raise TypeError("Secrets cannot be serialized.")

    def __copy__(self) -> Secret:
        """Return self; secrets are immutable."""
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> Secret:
        """Return self; secrets are immutable."""
        return self


def parse_secret(text: str, strip: bool = True) -> Secret:
    """Return a Secret from user input, raising ValueError (without the value) if invalid.

    Typed or piped input is trimmed (strip=True). Values from the environment are used
    exactly as given (strip=False), so surrounding whitespace makes them invalid.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("The API key is empty.")
    value = text.strip() if strip else text
    if len(value) > MAX_SECRET_LENGTH:
        raise ValueError(f"The API key is longer than {MAX_SECRET_LENGTH} characters.")
    if any(char.isspace() or not char.isprintable() for char in value):
        raise ValueError("The API key contains spaces or control characters.")
    return Secret(value)


def env_var_name(provider_id: str) -> str:
    """Return the environment variable that may hold a provider's API key."""
    if not PROVIDER_ID_PATTERN.fullmatch(provider_id):
        raise ValueError(f"Provider id {provider_id!r} must be lower-case letters and digits.")
    return f"CODER_AI_{provider_id.upper()}_API_KEY"


def child_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment without credential variables, for child processes."""
    environ = os.environ if environ is None else environ
    return {name: value for name, value in environ.items()
            if not _CREDENTIAL_VARIABLE.fullmatch(name.upper())}


@dataclass(frozen=True)
class ResolvedKey:
    """A provider's API key and where it came from; the key's repr is redacted."""

    secret: Secret
    source: str
    variable: str | None = None


def _key_from_environment(environ: Mapping[str, str], variable: str) -> tuple[Secret | None, str | None]:
    """Return (key, None), (None, None) if unset or empty, or (None, problem) if invalid.

    Kept separate so the raw value never lives in a frame that raises.
    """
    try:
        raw = environ.get(variable)
        if raw is None or raw == "":
            return None, None
        return parse_secret(raw, strip=False), None
    except ValueError as error:
        return None, str(error)


@dataclass(frozen=True)
class StoreStatus:
    """Whether secure storage can be used. Checking it never reads any entry."""

    available: bool
    backend: str
    problem: str | None = None


def _platform_key(platform: str) -> str:
    """Return the SYSTEM_BACKENDS key for a sys.platform value."""
    return "linux" if platform.startswith("linux") else platform


def system_backend(platform: str | None = None) -> tuple[Any, str]:
    """Return (backend, label) for this platform's OS credential store.

    Raises CredentialStoreUnavailable if keyring is not installed or no OS store works.
    Never returns a plain-text, file-based or chained backend.
    """
    key = _platform_key(sys.platform if platform is None else platform)
    try:
        importlib.import_module("keyring")
    except ImportError:
        raise CredentialStoreUnavailable(INSTALL_HINT) from None
    for module_name, class_name, label in SYSTEM_BACKENDS.get(key, ()):
        try:
            backend_class = getattr(importlib.import_module(module_name), class_name)
            if backend_class.viable:
                return backend_class(), label
        except Exception:  # A backend that cannot even load is simply not available.
            continue
    advice = _UNAVAILABLE_ADVICE.get(key, f"Secure credential storage is not supported on {key}.")
    raise CredentialStoreUnavailable(f"No secure credential store is available. {advice} "
                                     "CODER AI never stores API keys in plain text.")


def _error_names(error: BaseException) -> set[str]:
    """Return the class names in the error's hierarchy."""
    return {cls.__name__ for cls in type(error).__mro__}


# macOS Security framework result codes (OSStatus, documented in Apple's SecBase.h).
KEYCHAIN_USER_CANCELED = -128  # errSecUserCanceled: access was denied or the prompt cancelled.
KEYCHAIN_AUTH_FAILED = -25293  # errSecAuthFailed: ambiguous (password, access control, signing).
KEYCHAIN_ITEM_NOT_FOUND = -25300  # errSecItemNotFound.
KEYCHAIN_INTERACTION_NOT_ALLOWED = -25308  # errSecInteractionNotAllowed: locked, no UI here.
_KEYCHAIN_API_MODULE = "keyring.backends.macOS.api"


def _keychain_status(error: BaseException) -> int | None:
    """Return the macOS OSStatus behind a keyring error, or None if there is none.

    keyring's macOS backend raises its own errors ``from`` an ``api.Error`` whose first
    argument is the OSStatus. Only that integer is read; the error's text is never used.
    """
    for candidate in (error, error.__cause__):
        if candidate is None or type(candidate).__module__ != _KEYCHAIN_API_MODULE:
            continue
        status = candidate.args[0] if candidate.args else None
        if isinstance(status, int) and not isinstance(status, bool):
            return status
    return None


def _translate(error: Exception, action: str, label: str) -> CredentialStoreError:
    """Return a credential-free error for a backend failure; the backend's text is dropped.

    Only conditions that clearly mean "locked or denied" become CredentialStoreLocked.
    Ambiguous failures, such as errSecAuthFailed, stay a generic CredentialStoreError.
    """
    names = _error_names(error)
    kind = type(error).__name__
    status = _keychain_status(error)
    if status is not None:
        kind = f"{kind}, OSStatus {status}"
    if status == KEYCHAIN_INTERACTION_NOT_ALLOWED:
        return CredentialStoreLocked(f"{label} is locked and cannot ask to be unlocked here. "
                                     f"Unlock it and try again ({kind}).")
    if "KeyringLocked" in names or status == KEYCHAIN_USER_CANCELED:
        return CredentialStoreLocked(f"{label} is locked or denied access. Unlock it and try "
                                     f"again ({kind}).")
    if names & {"NoKeyringError", "InitError"}:
        return CredentialStoreUnavailable(f"{label} is not available ({kind}).")
    if isinstance(error, PermissionError):
        return CredentialStoreLocked(f"Permission denied by {label} ({kind}).")
    return CredentialStoreError(f"Could not {action} the API key in {label} ({kind}).")


class CredentialStore:
    """Save, read, replace and delete provider API keys in the OS credential store.

    Saving, replacing and deleting are critical audit events (ADR-021): each is recorded
    before the store is changed, and nothing changes if it cannot be recorded. Only the
    provider, the operation, the store's name and the outcome are kept, never a key or its
    length.
    """

    def __init__(self, backend: Any = None, label: str = "the credential store",
                 backend_factory: Callable[[], tuple[Any, str]] = system_backend) -> None:
        """Use backend if given; otherwise find the OS store when it is first needed."""
        self._backend = backend
        self._label = label
        self._factory = backend_factory

    def __repr__(self) -> str:
        """Describe the store without touching it."""
        return f"CredentialStore({self._label!r})"

    def _resolve(self) -> tuple[Any, str]:
        """Return the backend and its label, finding the OS store once."""
        if self._backend is None:
            self._backend, self._label = self._factory()
        return self._backend, self._label

    def status(self) -> StoreStatus:
        """Report whether the OS credential store can be used, without reading any entry."""
        try:
            _, label = self._resolve()
        except CredentialStoreError as error:
            return StoreStatus(False, self._label, str(error))
        return StoreStatus(True, label)

    @staticmethod
    def _account(provider: str) -> tuple[ProviderSpec, str]:
        """Return the provider and its account name; only providers that use API keys."""
        spec = provider_spec(provider)
        if not spec.requires_api_key:
            raise ProviderConfigurationError(f"{spec.name} does not use an API key; nothing is "
                                             "stored for it.")
        return spec, f"{spec.id}:api-key"

    def _call(self, action: str, operation: Callable[[Any], Any]) -> Any:
        """Run operation on the backend, translating failures without their text.

        The translated error is raised outside the except block, so the backend's exception
        (whose message or frames could hold a key) is not kept as __cause__ or __context__.
        """
        backend, label = self._resolve()
        try:
            return operation(backend)
        except CredentialStoreError:
            raise
        except Exception as error:  # Backends raise many types; none may leak a value.
            failure = _translate(error, action, label)
        raise failure

    def get(self, provider: str) -> Secret | None:
        """Return the provider's stored API key, or None if there is none."""
        _, account = self._account(provider)
        value = self._call("read", lambda backend: backend.get_password(SERVICE, account))
        if value is None:
            return None
        if not isinstance(value, str) or not value:
            raise CredentialStoreError(f"The stored entry for {provider} is not a valid API key.")
        return Secret(value)

    def resolve(self, provider: str, environ: Mapping[str, str] | None = None) -> ResolvedKey | None:
        """Return the provider's API key from the store, else from its environment variable.

        The environment is consulted only when the store reports that no key is stored; store
        errors propagate. An invalid variable is a ProviderConfigurationError naming the
        variable, never its value. Returns None if neither source has a key.
        """
        secret = self.get(provider)
        spec, _ = self._account(provider)
        if secret is not None:
            return ResolvedKey(secret, SOURCE_STORE)
        variable = env_var_name(spec.id)
        secret, problem = _key_from_environment(os.environ if environ is None else environ, variable)
        if problem is not None:
            raise ProviderConfigurationError(f"{variable} is set but is not a valid API key: {problem}")
        return None if secret is None else ResolvedKey(secret, SOURCE_ENVIRONMENT, variable)

    def has(self, provider: str) -> bool:
        """Return True if an API key is stored for the provider."""
        return self.get(provider) is not None

    def _intent(self, spec: ProviderSpec, action: Action) -> AuditEvent:
        """Return the audit intent for changing a provider's stored key."""
        return AuditEvent("credential.changed", Outcome.REQUESTED, audit.actor("credential_store"),
                          action=action, resource=Resource(ResourceKind.CREDENTIAL, spec.id),
                          metadata={"backend": self._label})

    def save(self, provider: str, secret: Secret) -> bool:
        """Store or replace the provider's API key; return True if one was replaced.

        The key is read back to verify it. If writing or verifying fails, the previous state
        is put back where possible: the previous key is restored, or a new, unverified entry
        is removed. The error raised says which happened. This is not atomic: OS stores may
        replace an entry by deleting it first, so a crash mid-write can still lose the old key.
        """
        if not isinstance(secret, Secret):
            raise TypeError("save() needs a Secret.")
        spec, account = self._account(provider)
        previous = self.get(provider)  # A failure here propagates before anything changes.
        action = Action.SAVE if previous is None else Action.REPLACE
        with audit.get_journal().critical(self._intent(spec, action)):
            failure = self._write(provider, account, secret)
            if failure is None:
                return previous is not None
            outcome = self._restore(provider, account, previous)
            raise type(failure)(f"{failure} {outcome}")

    def _write(self, provider: str, account: str, secret: Secret) -> CredentialStoreError | None:
        """Write the key and read it back; return the failure, or None if it is stored."""
        try:
            self._call("save", lambda backend: backend.set_password(SERVICE, account,
                                                                    secret.reveal()))
            stored = self.get(provider)
        except CredentialStoreError as error:
            return error
        if stored != secret:
            return CredentialStoreError("The API key could not be read back after saving it.")
        return None

    def _restore(self, provider: str, account: str, previous: Secret | None) -> str:
        """Put back the state from before a failed save; return a sentence describing it.

        Never raises CredentialStoreError, so the original failure is what callers see.
        """
        try:
            current = self.get(provider)
        except CredentialStoreError:
            return ("Whether the previous API key is still stored could not be checked; check "
                    "it and save the key again if needed.")
        if current == previous:
            return ("The previous API key is unchanged." if previous is not None
                    else "Nothing was stored.")
        try:
            if previous is None:
                self._call("delete", lambda backend: backend.delete_password(SERVICE, account))
            else:
                self._call("save", lambda backend: backend.set_password(SERVICE, account,
                                                                        previous.reveal()))
            restored = self.get(provider) == previous
        except CredentialStoreError:
            restored = False
        if previous is None:
            return ("The unverified entry was removed." if restored else
                    "An unverified entry may remain; delete it and save the key again.")
        return ("The previous API key was restored." if restored else
                "The previous API key could not be restored and may be lost; save it again.")

    def delete(self, provider: str) -> bool:
        """Remove the provider's API key; return False if none was stored."""
        spec, account = self._account(provider)
        if not self.has(provider):
            return False

        def remove(backend: Any) -> bool:
            """Delete the entry; False if it disappeared since it was checked."""
            try:
                backend.delete_password(SERVICE, account)
            except Exception as error:
                if _keychain_status(error) == KEYCHAIN_ITEM_NOT_FOUND:
                    return False
                raise
            return True

        with audit.get_journal().critical(self._intent(spec, Action.REMOVE)):
            return self._call("delete", remove)
