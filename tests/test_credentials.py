"""Tests for provider configuration and secure credential storage (roadmap phase 3.2).

The OS credential store is always replaced by an in-memory fake here: these tests never read
or write the real macOS Keychain, Windows Credential Manager or Secret Service, need no
credentials and open no network connections. They prove CODER AI's own logic, not that a
real OS store works on every platform.
"""

import copy
import dataclasses
import io
import json
import logging
import os
import pickle
import sys
import tempfile
import traceback
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.cli import main
from coder_ai.config.editor import set_configured_provider, with_provider
from coder_ai.config.settings import (
    DEFAULT_CONFIG_TEMPLATE,
    ConfigError,
    Settings,
    load_settings,
    resolve_settings,
)
from coder_ai.context.limits import read_context_settings
from coder_ai.providers import ProviderConfigurationError, ProviderError, create_provider
from coder_ai.providers import credentials as credentials_module
from coder_ai.providers import registry
from coder_ai.providers.base import MissingCredential, ProviderInfo
from coder_ai.providers.credentials import (
    INSTALL_HINT,
    SERVICE,
    SOURCE_ENVIRONMENT,
    SOURCE_STORE,
    SYSTEM_BACKENDS,
    CredentialStore,
    CredentialStoreError,
    CredentialStoreLocked,
    CredentialStoreUnavailable,
    Secret,
    child_environment,
    env_var_name,
    parse_secret,
    system_backend,
)
from coder_ai.providers.registry import ProviderSpec, UnknownProviderError
from test_agent import AgentTestCase, PlanningOllama, two_tasks
from test_context_ui import ContextUITestCase
from test_providers import NoNetworkTestCase, TextOnlyProvider

SECRET = "sk-test-0123456789abcdefSECRET"
OTHER_SECRET = "sk-other-9876543210zyxwvuOTHER"


class FakeBackend:
    """An in-memory stand-in for an OS keyring backend that records every call."""

    def __init__(self, fail: Exception | None = None, fail_on: tuple[str, ...] = ()) -> None:
        """Start empty; raise fail from the calls named in fail_on (all calls if empty)."""
        self.entries: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.fail = fail
        self.fail_on = fail_on

    def _check(self, name: str, service: str, account: str) -> None:
        """Record a call and raise the configured failure."""
        self.calls.append((name, service, account))
        if self.fail is not None and (not self.fail_on or name in self.fail_on):
            raise self.fail

    def get_password(self, service: str, account: str) -> str | None:
        """Return the stored value or None."""
        self._check("get", service, account)
        return self.entries.get((service, account))

    def set_password(self, service: str, account: str, value: str) -> None:
        """Store or replace a value."""
        self._check("set", service, account)
        self.entries[(service, account)] = value

    def delete_password(self, service: str, account: str) -> None:
        """Delete a value."""
        self._check("delete", service, account)
        del self.entries[(service, account)]


class KeyringLocked(Exception):
    """Named like keyring.errors.KeyringLocked."""


class NoKeyringError(RuntimeError):
    """Named like keyring.errors.NoKeyringError."""


def key_provider(provider_id: str, received: list | None = None) -> ProviderSpec:
    """Return a test-only provider that needs an API key and records the key it gets."""
    def factory(settings, api_key):
        """Record the key and return a contract test double."""
        if received is not None:
            received.append(api_key)
        return TextOnlyProvider()

    return ProviderSpec(provider_id, provider_id.title(), local=False, requires_api_key=True,
                        description="test-only provider", factory=factory)


class KeyProviderTestCase(NoNetworkTestCase):
    """Register two test-only providers that need API keys."""

    def setUp(self) -> None:
        """Add the providers 'example' and 'second' for the duration of the test."""
        super().setUp()
        self.received: list = []
        patcher = mock.patch.dict(registry._PROVIDERS, {
            "example": key_provider("example", self.received),
            "second": key_provider("second"),
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        self.backend = FakeBackend()
        self.store = CredentialStore(self.backend, "Fake Keychain")

    def assertNoSecret(self, *texts: str) -> None:
        """Fail if any text contains a test credential."""
        for text in texts:
            self.assertNotIn(SECRET, text)
            self.assertNotIn(OTHER_SECRET, text)


class SecretTests(unittest.TestCase):
    """Secret values hide themselves everywhere except reveal()."""

    def test_redacted_in_text(self) -> None:
        """repr, str, format and f-strings never show the value."""
        secret = Secret(SECRET)
        for text in (repr(secret), str(secret), f"{secret}", format(secret, ">40"),
                     "%s %r" % (secret, secret), repr([secret]), repr({"key": secret})):
            self.assertNotIn(SECRET, text)
            self.assertIn("********", text)
        self.assertEqual(secret.reveal(), SECRET)

    def test_cannot_be_serialized(self) -> None:
        """JSON and pickle refuse a secret instead of writing it out."""
        secret = Secret(SECRET)
        with self.assertRaises(TypeError):
            json.dumps({"key": secret})
        for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
            with self.assertRaises(TypeError):
                pickle.dumps(secret, protocol)

    def test_immutable_comparable_and_unhashable(self) -> None:
        """Secrets cannot change, compare by value and are not usable as dict keys."""
        secret = Secret(SECRET)
        with self.assertRaises(AttributeError):
            secret._value = "x"  # type: ignore[misc]
        self.assertIs(copy.copy(secret), secret)
        self.assertIs(copy.deepcopy(secret), secret)
        self.assertEqual(secret, Secret(SECRET))
        self.assertNotEqual(secret, Secret(OTHER_SECRET))
        self.assertNotEqual(secret, SECRET)
        with self.assertRaises(TypeError):
            hash(secret)
        with self.assertRaises(ValueError):
            Secret("")

    def test_parse_secret(self) -> None:
        """Input is trimmed; empty, spaced, control-character and oversized keys are refused."""
        self.assertEqual(parse_secret(f"  {SECRET}\n").reveal(), SECRET)
        for bad in ("", "   \n", f"{SECRET} {SECRET}", f"{SECRET}\x1b[2J", "a" * 4097):
            with self.subTest(length=len(bad)):
                with self.assertRaises(ValueError) as caught:
                    parse_secret(bad)
                self.assertNotIn(SECRET, str(caught.exception))


class CredentialStoreTests(KeyProviderTestCase):
    """Saving, reading, replacing and deleting keys through the backend interface."""

    def test_save_and_retrieve(self) -> None:
        """A key is stored under CODER AI's service and the provider's account."""
        self.assertFalse(self.store.save("example", Secret(SECRET)))
        self.assertEqual(self.backend.entries, {(SERVICE, "example:api-key"): SECRET})
        self.assertEqual(SERVICE, "coder-ai")
        self.assertEqual(self.store.get("example"), Secret(SECRET))
        self.assertTrue(self.store.has("example"))
        self.assertTrue(all(call[1] == "coder-ai" for call in self.backend.calls))

    def test_replace(self) -> None:
        """Saving again replaces the key and reports it."""
        self.store.save("example", Secret(SECRET))
        self.assertTrue(self.store.save("example", Secret(OTHER_SECRET)))
        self.assertEqual(self.store.get("example").reveal(), OTHER_SECRET)
        self.assertEqual(len(self.backend.entries), 1)

    def test_delete(self) -> None:
        """Deleting removes the key; deleting a missing key reports False."""
        self.store.save("example", Secret(SECRET))
        self.assertTrue(self.store.delete("example"))
        self.assertIsNone(self.store.get("example"))
        self.assertFalse(self.store.delete("example"))
        self.assertNotIn("delete", [call[0] for call in self.backend.calls[-1:]])

    def test_missing(self) -> None:
        """A provider without a stored key reads as None."""
        self.assertIsNone(self.store.get("example"))
        self.assertFalse(self.store.has("example"))

    def test_providers_are_isolated(self) -> None:
        """Each provider has its own entry."""
        self.store.save("example", Secret(SECRET))
        self.store.save("second", Secret(OTHER_SECRET))
        self.assertEqual(self.store.get("example").reveal(), SECRET)
        self.assertEqual(self.store.get("second").reveal(), OTHER_SECRET)
        self.store.delete("example")
        self.assertIsNone(self.store.get("example"))
        self.assertEqual(self.store.get("second").reveal(), OTHER_SECRET)

    def test_only_known_key_providers_are_accessible(self) -> None:
        """Ollama uses no key and unknown names are refused, before the store is touched."""
        with self.assertRaisesRegex(ProviderConfigurationError, "Ollama does not use an API key"):
            self.store.save("ollama", Secret(SECRET))
        with self.assertRaises(UnknownProviderError):
            self.store.get("other-app")
        with self.assertRaises(UnknownProviderError):
            self.store.get("../example")
        with self.assertRaises(TypeError):
            self.store.save("example", SECRET)  # type: ignore[arg-type]
        self.assertEqual(self.backend.calls, [])

    def test_backend_errors_are_normalized_without_their_text(self) -> None:
        """Locked, missing, permission and other failures become store errors with no value."""
        cases = (
            (KeyringLocked(f"denied {SECRET}"), CredentialStoreLocked, "locked"),
            (NoKeyringError(f"none {SECRET}"), CredentialStoreUnavailable, "not available"),
            (PermissionError(f"no {SECRET}"), CredentialStoreLocked, "Permission denied"),
            (RuntimeError(f"dbus {SECRET}"), CredentialStoreError, "Could not read"),
            (OSError(f"disk {SECRET}"), CredentialStoreError, "Could not read"),
        )
        for failure, expected, text in cases:
            with self.subTest(failure=type(failure).__name__):
                store = CredentialStore(FakeBackend(fail=failure), "Fake Keychain")
                with self.assertRaises(expected) as caught:
                    store.save("example", Secret(SECRET))
                error = caught.exception
                self.assertIsInstance(error, ProviderError)
                self.assertIn(text, str(error))
                self.assertIn("Fake Keychain", str(error))
                self.assertIsNone(error.__cause__)
                self.assertIsNone(error.__context__)
                self.assertNoSecret(str(error), repr(error),
                                    "".join(traceback.format_exception(error)))

    def test_save_and_delete_failures(self) -> None:
        """Write and delete failures name the action, keep the old state and show no value."""
        backend = FakeBackend(fail=RuntimeError(f"write {SECRET}"), fail_on=("set", "delete"))
        store = CredentialStore(backend, "Fake Keychain")
        with self.assertRaisesRegex(CredentialStoreError, "Could not save the API key") as caught:
            store.save("example", Secret(SECRET))
        self.assertNoSecret(str(caught.exception))
        self.assertIsNone(store.get("example"))
        backend.entries[(SERVICE, "example:api-key")] = OTHER_SECRET
        with self.assertRaisesRegex(CredentialStoreError, "Could not delete the API key") as caught:
            store.delete("example")
        self.assertNoSecret(str(caught.exception))
        self.assertTrue(store.has("example"))

    def test_save_is_verified(self) -> None:
        """A backend that does not keep the key is reported instead of trusted."""
        class Forgetful(FakeBackend):
            """Accept writes and store nothing."""

            def set_password(self, service, account, value):
                """Discard the value."""

        with self.assertRaisesRegex(CredentialStoreError, "read back"):
            CredentialStore(Forgetful(), "Fake").save("example", Secret(SECRET))

    def test_status_never_reads_entries(self) -> None:
        """Checking availability does not read any entry; unavailability is explained."""
        self.store.save("example", Secret(SECRET))
        self.backend.calls.clear()
        self.assertEqual(self.store.status().backend, "Fake Keychain")
        self.assertTrue(self.store.status().available)
        self.assertEqual(self.backend.calls, [])

        def unavailable():
            """Act like a system without an OS store."""
            raise CredentialStoreUnavailable("No secure credential store is available.")

        status = CredentialStore(backend_factory=unavailable).status()
        self.assertFalse(status.available)
        self.assertIn("No secure credential store", status.problem)

    def test_no_plaintext_fallback(self) -> None:
        """Without an OS store, saving fails and nothing is written anywhere else."""
        def unavailable():
            """Act like a system without an OS store."""
            raise CredentialStoreUnavailable("No secure credential store is available.")

        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"HOME": folder}):
            with self.assertRaises(CredentialStoreUnavailable):
                CredentialStore(backend_factory=unavailable).save("example", Secret(SECRET))
            written = [path for path in Path(folder).rglob("*") if path.is_file()]
        self.assertEqual(written, [])

    def test_nothing_is_logged(self) -> None:
        """Saving, reading, deleting and failures write no credential to any log."""
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            self.store.save("example", Secret(SECRET))
            self.store.get("example")
            self.store.delete("example")
            with self.assertRaises(CredentialStoreError):
                CredentialStore(FakeBackend(fail=RuntimeError(SECRET)), "F").save(
                    "example", Secret(SECRET))
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        self.assertNoSecret(stream.getvalue(), repr(self.store))


class EnvironmentFallbackTests(KeyProviderTestCase):
    """D-002: the OS store first, then CODER_AI_<PROVIDER>_API_KEY only if the store has no key."""

    def test_variable_names(self) -> None:
        """Each provider id maps to its own variable; invalid ids are refused."""
        self.assertEqual(env_var_name("example"), "CODER_AI_EXAMPLE_API_KEY")
        self.assertEqual(env_var_name("second"), "CODER_AI_SECOND_API_KEY")
        self.assertEqual(env_var_name("openai2"), "CODER_AI_OPENAI2_API_KEY")
        for bad in ("Example", "my-provider", "my_provider", "", "a b", "../x", "1st"):
            with self.subTest(provider_id=bad):
                with self.assertRaises(ValueError):
                    env_var_name(bad)
                with self.assertRaises(ValueError):
                    ProviderSpec(bad, "X", local=False, requires_api_key=True, description="x",
                                 factory=lambda settings, key: TextOnlyProvider())

    def test_store_wins_over_environment(self) -> None:
        """A stored key is used even when the variable is also set."""
        self.store.save("example", Secret(SECRET))
        resolved = self.store.resolve("example", {"CODER_AI_EXAMPLE_API_KEY": OTHER_SECRET})
        self.assertEqual((resolved.secret.reveal(), resolved.source, resolved.variable),
                         (SECRET, SOURCE_STORE, None))
        create_provider(Settings(provider="example"), self.store,
                        {"CODER_AI_EXAMPLE_API_KEY": OTHER_SECRET})
        self.assertEqual(self.received, [Secret(SECRET)])

    def test_store_key_without_environment(self) -> None:
        """A stored key is used when no variable is set."""
        self.store.save("example", Secret(SECRET))
        self.assertEqual(self.store.resolve("example", {}).source, SOURCE_STORE)

    def test_environment_used_when_store_has_none(self) -> None:
        """The variable is used only after the store reports no key, and is not written back."""
        environ = {"CODER_AI_EXAMPLE_API_KEY": SECRET}
        resolved = self.store.resolve("example", environ)
        self.assertEqual((resolved.secret.reveal(), resolved.source, resolved.variable),
                         (SECRET, SOURCE_ENVIRONMENT, "CODER_AI_EXAMPLE_API_KEY"))
        self.assertEqual([call[0] for call in self.backend.calls], ["get"])
        create_provider(Settings(provider="example"), self.store, environ)
        self.assertEqual(self.received, [Secret(SECRET)])
        self.assertEqual(self.backend.entries, {})
        self.assertNoSecret(repr(resolved), str(resolved))

    def test_neither_source(self) -> None:
        """No stored key and no variable: the normalized missing-credential error."""
        with self.assertRaises(MissingCredential) as caught:
            create_provider(Settings(provider="example"), self.store, {"OTHER": "x"})
        self.assertIn("CODER_AI_EXAMPLE_API_KEY", str(caught.exception))
        self.assertIn("coder provider key set example", str(caught.exception))
        self.assertIsNone(self.store.resolve("example", {}))

    def test_providers_use_only_their_own_variable(self) -> None:
        """Another provider's variable is never used."""
        environ = {"CODER_AI_SECOND_API_KEY": SECRET, "CODER_AI_API_KEY": SECRET}
        self.assertIsNone(self.store.resolve("example", environ))
        self.assertEqual(self.store.resolve("second", environ).secret.reveal(), SECRET)

    def test_ollama_checks_no_source(self) -> None:
        """Ollama never touches the store or the environment."""
        class Watched(dict):
            """Fail on any read."""

            def get(self, *args):
                """Refuse reads."""
                raise AssertionError("environment read")

            __getitem__ = get

        with mock.patch.object(credentials_module, "system_backend",
                               side_effect=AssertionError("store used")):
            create_provider(Settings(), environ=Watched(CODER_AI_OLLAMA_API_KEY=SECRET))
        with self.assertRaises(ProviderConfigurationError):
            self.store.resolve("ollama", {"CODER_AI_OLLAMA_API_KEY": SECRET})
        self.assertEqual(self.backend.calls, [])

    def test_store_failures_never_fall_back(self) -> None:
        """Unavailable, locked, permission and other store failures propagate; the variable is unused."""
        environ = {"CODER_AI_EXAMPLE_API_KEY": SECRET}

        def unavailable():
            """Act like a system without an OS store."""
            raise CredentialStoreUnavailable("No secure credential store is available.")

        cases = (
            ("unavailable", CredentialStore(backend_factory=unavailable), CredentialStoreUnavailable),
            ("locked", CredentialStore(FakeBackend(fail=KeyringLocked("x")), "F"), CredentialStoreLocked),
            ("permission", CredentialStore(FakeBackend(fail=PermissionError("x")), "F"),
             CredentialStoreLocked),
            ("failure", CredentialStore(FakeBackend(fail=RuntimeError("x")), "F"), CredentialStoreError),
        )
        for name, store, expected in cases:
            with self.subTest(case=name):
                with self.assertRaises(expected):
                    store.resolve("example", environ)
                with self.assertRaises(expected):
                    create_provider(Settings(provider="example"), store, environ)
        self.assertEqual(self.received, [])

    def test_invalid_values(self) -> None:
        """Empty means missing; whitespace, control characters and oversized values are refused."""
        self.assertIsNone(self.store.resolve("example", {"CODER_AI_EXAMPLE_API_KEY": ""}))
        bad_values = ("   ", "\t\n", f" {SECRET}", f"{SECRET}\n", f"{SECRET}\x1b[2J",
                      f"{SECRET} {SECRET}", "a" * 4097)
        for value in bad_values:
            with self.subTest(length=len(value)):
                with self.assertRaises(ProviderConfigurationError) as caught:
                    self.store.resolve("example", {"CODER_AI_EXAMPLE_API_KEY": value})
                error = caught.exception
                self.assertIn("CODER_AI_EXAMPLE_API_KEY is set but is not a valid API key", str(error))
                self.assertIsNone(error.__context__)
                self.assertNoSecret(str(error), "".join(traceback.format_exception(error)))
        valid = "k" * 4096
        self.assertEqual(self.store.resolve("example", {"CODER_AI_EXAMPLE_API_KEY": valid})
                         .secret.reveal(), valid)

    def test_environment_key_is_not_logged_or_persisted(self) -> None:
        """Resolving from the environment logs nothing and writes nothing."""
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.toml"
            try:
                with mock.patch.dict(os.environ, {"CODER_AI_EXAMPLE_API_KEY": SECRET}):
                    create_provider(Settings(provider="example"), self.store)
                    set_configured_provider(config, "example")
                    settings, sources = resolve_settings(config, os.environ)
            finally:
                root.removeHandler(handler)
                root.setLevel(old_level)
            written = "".join(path.read_text() for path in Path(folder).rglob("*") if path.is_file())
        self.assertEqual(self.received, [Secret(SECRET)])
        self.assertEqual(self.backend.entries, {})
        self.assertNoSecret(stream.getvalue(), written, repr(settings), json.dumps(sources),
                            json.dumps(dataclasses.asdict(settings)))

    def test_child_environment_drops_credential_variables(self) -> None:
        """Child processes do not inherit provider keys; other variables are kept."""
        environ = {"PATH": "/bin", "CODER_AI_EXAMPLE_API_KEY": SECRET,
                   "coder_ai_second_api_key": SECRET, "CODER_AI_MODEL": "m", "LANG": "C"}
        self.assertEqual(child_environment(environ),
                         {"PATH": "/bin", "CODER_AI_MODEL": "m", "LANG": "C"})

    def test_launchers_pass_a_scrubbed_environment(self) -> None:
        """The hardware probe and the Ollama CLI check run without credential variables."""
        from coder_ai.hardware.probe import run_command
        from coder_ai.models.ollama import cli_version

        result = mock.Mock(stdout="ollama version is 0.1.0\n", returncode=0)
        with mock.patch.dict(os.environ, {"CODER_AI_EXAMPLE_API_KEY": SECRET}):
            with mock.patch("coder_ai.hardware.probe.subprocess.run", return_value=result) as run:
                run_command(["true"], 1.0)
            self.assertNotIn("CODER_AI_EXAMPLE_API_KEY", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")
            with mock.patch("coder_ai.models.ollama.subprocess.run", return_value=result) as run:
                cli_version(Path("/usr/local/bin/ollama"), [])
            self.assertNotIn("CODER_AI_EXAMPLE_API_KEY", run.call_args.kwargs["env"])
            self.assertIn("PATH", run.call_args.kwargs["env"])


class SystemBackendTests(unittest.TestCase):
    """Only OS-backed keyring backends are ever used."""

    @staticmethod
    def fake_keyring(viable: bool) -> dict[str, types.ModuleType]:
        """Return fake keyring modules whose global selection must never be used."""
        package = types.ModuleType("keyring")

        def forbidden(*args, **kwargs):
            """keyring's own backend selection could pick a plain-text backend."""
            raise AssertionError("keyring.get_keyring() must not be used")

        package.get_keyring = forbidden
        package.set_password = forbidden
        package.get_password = forbidden
        modules = {"keyring": package}
        for entries in SYSTEM_BACKENDS.values():
            for module_name, class_name, _ in entries:
                module = types.ModuleType(module_name)
                setattr(module, class_name, type(class_name, (), {"viable": viable}))
                modules[module_name] = module
        return modules

    def test_selects_the_platform_backend(self) -> None:
        """Each platform gets its own OS store and label."""
        expected = {"darwin": "macOS Keychain", "win32": "Windows Credential Manager",
                    "linux": "Secret Service"}
        with mock.patch.dict(sys.modules, self.fake_keyring(viable=True)):
            for platform, label in expected.items():
                with self.subTest(platform=platform):
                    backend, found = system_backend(platform)
                    self.assertEqual(found, label)
                    self.assertEqual(type(backend).__name__, SYSTEM_BACKENDS[platform][0][1])

    def test_unavailable_backends_raise_with_advice(self) -> None:
        """A missing OS store is an actionable error, never a fallback."""
        with mock.patch.dict(sys.modules, self.fake_keyring(viable=False)):
            for platform, text in (("linux", "Secret Service provider"), ("darwin", "Keychain"),
                                   ("win32", "Credential Manager"), ("sunos5", "not supported")):
                with self.subTest(platform=platform):
                    with self.assertRaisesRegex(CredentialStoreUnavailable, text) as caught:
                        system_backend(platform)
                    self.assertIn("never stores API keys in plain text", str(caught.exception))

    def test_missing_keyring_package(self) -> None:
        """Without the optional keyring package, the error says how to install it."""
        with mock.patch.dict(sys.modules, {"keyring": None}):
            with self.assertRaises(CredentialStoreUnavailable) as caught:
                system_backend("darwin")
        self.assertEqual(str(caught.exception), INSTALL_HINT)

    def test_allow_list_contains_only_os_backends(self) -> None:
        """No plain-text, file, encrypted-file, chained or null backend is allowed."""
        for entries in SYSTEM_BACKENDS.values():
            for module_name, _, _ in entries:
                for word in ("alt", "file", "plaintext", "chainer", "fail", "null", "encrypted"):
                    self.assertNotIn(word, module_name.lower())

    @unittest.skipUnless(__import__("importlib").util.find_spec("keyring"), "keyring not installed")
    def test_allow_list_matches_installed_keyring(self) -> None:
        """The backend classes exist in the installed keyring version (no OS store is used)."""
        import importlib

        from keyring.backend import KeyringBackend

        for entries in SYSTEM_BACKENDS.values():
            for module_name, class_name, _ in entries:
                with self.subTest(backend=f"{module_name}.{class_name}"):
                    backend_class = getattr(importlib.import_module(module_name), class_name)
                    self.assertTrue(issubclass(backend_class, KeyringBackend))

    @unittest.skipUnless(__import__("importlib").util.find_spec("keyring"), "keyring not installed")
    def test_real_keyring_errors_are_recognized(self) -> None:
        """keyring's own exception classes map to the right store errors."""
        from keyring import errors

        for failure, expected in ((errors.KeyringLocked("x"), CredentialStoreLocked),
                                  (errors.NoKeyringError("x"), CredentialStoreUnavailable),
                                  (errors.InitError("x"), CredentialStoreUnavailable),
                                  (errors.PasswordSetError("x"), CredentialStoreError)):
            with self.subTest(failure=type(failure).__name__):
                with self.assertRaises(expected):
                    with mock.patch.dict(registry._PROVIDERS, {"example": key_provider("example")}):
                        CredentialStore(FakeBackend(fail=failure), "F").get("example")


class ConfigurationTests(KeyProviderTestCase):
    """Provider selection and keeping secrets out of the config file."""

    def setUp(self) -> None:
        """Use a temporary config file."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "config.toml"

    def test_old_config_without_provider(self) -> None:
        """A config file from before provider settings keeps working and selects Ollama."""
        self.config.write_text('[ollama]\nhost = "localhost:11434"\nmodel = "m:1"\n')
        settings, sources = resolve_settings(self.config, {})
        self.assertEqual((settings.provider, sources["provider"]), ("ollama", "default"))
        self.assertEqual(settings.model, "m:1")
        self.assertEqual(load_settings(self.config, {}).provider, "ollama")

    def test_explicit_selection_switching_and_environment(self) -> None:
        """The file selects the provider; CODER_AI_PROVIDER overrides it."""
        set_configured_provider(self.config, "example")
        settings, sources = resolve_settings(self.config, {})
        self.assertEqual((settings.provider, sources["provider"]), ("example", str(self.config)))
        set_configured_provider(self.config, "ollama")
        self.assertEqual(resolve_settings(self.config, {})[0].provider, "ollama")
        settings, sources = resolve_settings(self.config, {"CODER_AI_PROVIDER": " Example "})
        self.assertEqual((settings.provider, sources["provider"]), ("example", "CODER_AI_PROVIDER"))
        with self.assertRaisesRegex(ConfigError, "Unknown provider 'nope'.*CODER_AI_PROVIDER"):
            resolve_settings(self.config, {"CODER_AI_PROVIDER": "nope"})

    def test_with_provider_keeps_other_lines(self) -> None:
        """Only the top-level provider line changes; comments and tables stay."""
        updated = with_provider(DEFAULT_CONFIG_TEMPLATE, "ollama")
        self.assertIn('\nprovider = "ollama"\n', updated)
        self.assertNotIn("# provider =", updated)
        self.assertEqual(updated.replace('provider = "ollama"', '# provider = "ollama"'),
                         DEFAULT_CONFIG_TEMPLATE)
        text = '# mine\nprovider = "old"\n\n[ollama]\nmodel = "m"\nprovider = "kept"\n'
        self.assertEqual(with_provider(text, "ollama"),
                         '# mine\nprovider = "ollama"\n\n[ollama]\nmodel = "m"\nprovider = "kept"\n')
        self.assertEqual(with_provider('[ollama]\nmodel = "m"\n', "ollama"),
                         'provider = "ollama"\n\n[ollama]\nmodel = "m"\n')

    def test_invalid_config_is_not_written(self) -> None:
        """A config file that would not parse is left unchanged."""
        self.config.write_text("[ollama\n")
        with self.assertRaises(ConfigError):
            set_configured_provider(self.config, "ollama")
        self.assertEqual(self.config.read_text(), "[ollama\n")

    def test_secrets_in_config_file_are_rejected(self) -> None:
        """Credential-like keys stop loading; the message names the key, never the value."""
        for text, key in ((f'api_key = "{SECRET}"\n', "api_key"),
                          (f'[ollama]\ntoken = "{SECRET}"\n', "ollama.token"),
                          (f'[providers.example]\napi-key = "{SECRET}"\n', "providers.example.api-key"),
                          (f'[example]\npassword = "{SECRET}"\n', "example.password"),
                          (f'[example]\nclient_secret = "{SECRET}"\n', "example.client_secret")):
            with self.subTest(key=key):
                self.config.write_text(text)
                for reader in (lambda: resolve_settings(self.config, {}),
                               lambda: read_context_settings(self.config)):
                    with self.assertRaisesRegex(ConfigError, "looks like a credential") as caught:
                        reader()
                    self.assertIn(repr(key), str(caught.exception))
                    self.assertNoSecret(str(caught.exception))

    def test_token_counts_are_not_secrets(self) -> None:
        """Ordinary settings such as context.max_tokens still load."""
        self.config.write_text("[context]\nmax_tokens = 8192\nresponse_tokens = 1024\n")
        self.assertEqual(read_context_settings(self.config).max_tokens, 8192)
        self.assertEqual(resolve_settings(self.config, {})[0].provider, "ollama")

    def test_settings_hold_no_secrets(self) -> None:
        """Settings and their serialization never contain a credential, even when one is stored."""
        self.store.save("example", Secret(SECRET))
        set_configured_provider(self.config, "example")
        settings, sources = resolve_settings(self.config, {})
        self.assertEqual({field.name for field in dataclasses.fields(Settings)},
                         {"ollama_host", "model", "provider"})
        self.assertNoSecret(json.dumps(dataclasses.asdict(settings)), json.dumps(sources),
                            repr(settings), self.config.read_text())


class CreateProviderTests(KeyProviderTestCase):
    """Creating a provider uses stored credentials only where needed."""

    def test_key_provider_gets_its_stored_key(self) -> None:
        """A provider that needs a key receives it as a Secret."""
        self.store.save("example", Secret(SECRET))
        create_provider(Settings(provider="example"), self.store)
        self.assertEqual(self.received, [Secret(SECRET)])

    def test_missing_key_is_reported(self) -> None:
        """A missing key stops creation with an actionable provider error; Ollama is not used."""
        with self.assertRaises(MissingCredential) as caught:
            create_provider(Settings(provider="example"), self.store)
        self.assertIsInstance(caught.exception, ProviderConfigurationError)
        self.assertIsInstance(caught.exception, ProviderError)
        self.assertEqual(caught.exception.kind, "missing_credential")
        self.assertIn("coder provider key set example", str(caught.exception))
        self.assertEqual(self.received, [])

    def test_store_failure_is_not_hidden(self) -> None:
        """An unavailable store is reported; no other provider is chosen instead."""
        def unavailable():
            """Act like a system without an OS store."""
            raise CredentialStoreUnavailable("No secure credential store is available.")

        with self.assertRaises(CredentialStoreUnavailable):
            create_provider(Settings(provider="example"), CredentialStore(backend_factory=unavailable))

    def test_ollama_never_touches_the_store(self) -> None:
        """Ollama needs no key; the credential store is not even looked up."""
        with mock.patch.object(credentials_module, "system_backend",
                               side_effect=AssertionError("store used")):
            provider = create_provider(Settings())
        self.assertEqual(provider.info.id, "ollama")
        self.assertEqual(registry.provider_spec("ollama").requires_api_key, False)


class ProviderCliTests(KeyProviderTestCase):
    """`coder provider`: listing, selection and key management without showing keys."""

    def setUp(self) -> None:
        """Use a temporary config file, a fake store and a clean environment."""
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "config.toml"
        for patcher in (
                mock.patch("coder_ai.config.settings.config_path", return_value=self.config),
                mock.patch.object(credentials_module, "CredentialStore", return_value=self.store),
                mock.patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("CODER_AI_PROVIDER", "CODER_AI_MODEL", "CODER_AI_OLLAMA_HOST", "OLLAMA_HOST"):
            os.environ.pop(name, None)
        self.outputs: list[str] = []

    def run_cli(self, *argv: str, stdin: str = "", tty: bool = False) -> tuple[int, str, str]:
        """Run the CLI and capture its output."""
        output, errors = io.StringIO(), io.StringIO()
        fake_stdin = io.StringIO(stdin)
        fake_stdin.isatty = lambda: tty  # type: ignore[method-assign]
        with mock.patch.object(sys, "stdin", fake_stdin), redirect_stdout(output), \
                redirect_stderr(errors):
            code = main(list(argv))
        self.outputs += [output.getvalue(), errors.getvalue()]
        return code, output.getvalue(), errors.getvalue()

    def tearDown(self) -> None:
        """No command may ever print a credential."""
        self.assertNoSecret(*self.outputs)

    def test_list_shows_default_and_does_not_touch_the_store_for_ollama(self) -> None:
        """Without configuration, Ollama is active and listed first."""
        with mock.patch.dict(registry._PROVIDERS, {"ollama": registry._PROVIDERS["ollama"]},
                             clear=True):
            code, text, _ = self.run_cli("provider")
        self.assertEqual(code, 0)
        self.assertIn("Active provider: ollama (from default)", text)
        self.assertIn("* ollama", text)
        self.assertIn("no API key needed", text)
        self.assertEqual(self.backend.calls, [])
        self.assertFalse(self.config.exists())

    def test_list_shows_key_state_but_never_the_key(self) -> None:
        """Key providers show whether a key is stored."""
        self.store.save("example", Secret(SECRET))
        code, text, _ = self.run_cli("provider", "list")
        self.assertEqual(code, 0)
        self.assertRegex(text, r"example .*API key stored")
        self.assertRegex(text, r"second .*no API key stored")

    def test_use_selects_and_persists(self) -> None:
        """`use` writes the provider to the config file and warns about a missing key."""
        code, text, _ = self.run_cli("provider", "use", "Example")
        self.assertEqual(code, 0)
        self.assertIn("Active provider set to example", text)
        self.assertIn("needs an API key", text)
        self.assertIn('provider = "example"', self.config.read_text())
        self.assertEqual(resolve_settings(self.config, {})[0].provider, "example")
        code, text, _ = self.run_cli("provider", "use", "ollama")
        self.assertEqual((code, resolve_settings(self.config, {})[0].provider), (0, "ollama"))
        self.assertNotIn("needs an API key", text)

    def test_use_reports_environment_override(self) -> None:
        """An environment override is explained instead of silently ignored."""
        os.environ["CODER_AI_PROVIDER"] = "ollama"
        self.store.save("example", Secret(SECRET))
        code, text, _ = self.run_cli("provider", "use", "example")
        self.assertEqual(code, 0)
        self.assertIn("CODER_AI_PROVIDER overrides the config file", text)

    def test_use_unknown_provider(self) -> None:
        """An unknown provider is a configuration error and nothing is written."""
        code, _, errors = self.run_cli("provider", "use", "cloud")
        self.assertEqual(code, 2)
        self.assertIn("Unknown provider 'cloud'", errors)
        self.assertFalse(self.config.exists())

    def test_set_key_with_hidden_input(self) -> None:
        """On a terminal the key is read with hidden input, saved, then replaced."""
        with mock.patch("getpass.getpass", return_value=SECRET) as prompt:
            code, text, _ = self.run_cli("provider", "key", "set", "example", tty=True)
        self.assertEqual(code, 0)
        prompt.assert_called_once()
        self.assertIn("hidden", prompt.call_args.args[0])
        self.assertIn("Saved the API key for Example in Fake Keychain", text)
        with mock.patch("getpass.getpass", return_value=OTHER_SECRET):
            code, text, _ = self.run_cli("provider", "key", "set", "example", tty=True)
        self.assertIn("Replaced the API key", text)
        self.assertEqual(self.store.get("example").reveal(), OTHER_SECRET)

    def test_set_key_non_interactive(self) -> None:
        """Without a terminal, a key is read only with --stdin; nothing is echoed."""
        with mock.patch("getpass.getpass", side_effect=AssertionError("prompted")):
            code, _, errors = self.run_cli("provider", "key", "set", "example", stdin=SECRET)
        self.assertEqual(code, 2)
        self.assertIn("--stdin", errors)
        self.assertIsNone(self.store.get("example"))
        code, text, _ = self.run_cli("provider", "key", "set", "example", "--stdin",
                                     stdin=f"{SECRET}\n")
        self.assertEqual(code, 0)
        self.assertEqual(self.store.get("example").reveal(), SECRET)

    def test_set_invalid_key(self) -> None:
        """An invalid key is refused without showing it."""
        code, _, errors = self.run_cli("provider", "key", "set", "example", "--stdin",
                                       stdin=f"{SECRET} {SECRET}\n")
        self.assertEqual(code, 2)
        self.assertIn("Not saved", errors)
        self.assertEqual(self.backend.entries, {})

    def test_ollama_needs_no_key(self) -> None:
        """Key commands for Ollama change nothing and never prompt."""
        with mock.patch("getpass.getpass", side_effect=AssertionError("prompted")):
            for action in (("set", "ollama"), ("remove", "ollama", "--yes")):
                code, _, errors = self.run_cli("provider", "key", *action, tty=True)
                self.assertEqual(code, 2)
                self.assertIn("Ollama does not use an API key", errors)
        self.assertEqual(self.backend.calls, [])

    def test_remove_key(self) -> None:
        """Removal asks for confirmation unless --yes is given."""
        code, text, _ = self.run_cli("provider", "key", "remove", "example")
        self.assertEqual((code, "No API key is stored for Example." in text), (0, True))
        self.store.save("example", Secret(SECRET))
        code, _, errors = self.run_cli("provider", "key", "remove", "example")
        self.assertEqual(code, 1)
        self.assertIn("Refusing without confirmation", errors)
        self.assertTrue(self.store.has("example"))
        code, text, _ = self.run_cli("provider", "key", "remove", "example", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Deleted the API key for Example", text)
        self.assertFalse(self.store.has("example"))

    def test_remove_key_that_vanished(self) -> None:
        """If the key disappears between the check and the deletion, removal says so."""
        self.store.save("example", Secret(SECRET))
        with mock.patch.object(self.store, "delete", return_value=False):
            code, text, _ = self.run_cli("provider", "key", "remove", "example", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("No API key is stored for Example.", text)
        self.assertNotIn("Deleted", text)

    def test_status(self) -> None:
        """Status reports the store and which keys exist, never the keys."""
        self.store.save("example", Secret(SECRET))
        code, text, _ = self.run_cli("provider", "key", "status")
        self.assertEqual(code, 0)
        self.assertIn("Secure credential storage: available (Fake Keychain)", text)
        self.assertIn("example: API key stored", text)
        self.assertIn("second: no API key stored", text)

    def test_storage_unavailable_messages(self) -> None:
        """Every key command explains an unavailable store and stores nothing elsewhere."""
        def unavailable():
            """Act like a system without an OS store."""
            raise CredentialStoreUnavailable("No secure credential store is available. Install one.")

        store = CredentialStore(backend_factory=unavailable)
        with mock.patch.object(credentials_module, "CredentialStore", return_value=store):
            code, text, _ = self.run_cli("provider", "key", "status")
            self.assertEqual(code, 1)
            self.assertIn("Secure credential storage: unavailable. No secure credential store", text)
            code, _, errors = self.run_cli("provider", "key", "set", "example", "--stdin",
                                           stdin=SECRET)
            self.assertEqual(code, 1)
            self.assertIn("Secure credential storage error: No secure credential store", errors)
            code, text, _ = self.run_cli("provider", "list")
            self.assertEqual(code, 0)
            self.assertIn("API key unknown (No secure credential store", text)

    def test_locked_store_message(self) -> None:
        """A locked store is explained without the backend's own text."""
        self.backend.fail = KeyringLocked(f"locked {SECRET}")
        code, _, errors = self.run_cli("provider", "key", "set", "example", "--stdin", stdin=SECRET)
        self.assertEqual(code, 1)
        self.assertIn("Fake Keychain is locked or denied access", errors)

    def test_environment_key_source_is_shown_never_the_value(self) -> None:
        """list and status name the variable when it supplies the key; the store still wins."""
        os.environ["CODER_AI_EXAMPLE_API_KEY"] = SECRET
        code, text, _ = self.run_cli("provider", "list")
        self.assertEqual(code, 0)
        self.assertRegex(text, r"example .*API key from CODER_AI_EXAMPLE_API_KEY")
        self.assertRegex(text, r"second .*no API key stored \(save one, or set CODER_AI_SECOND_API_KEY\)")
        code, text, _ = self.run_cli("provider", "key", "status")
        self.assertIn("example: API key from CODER_AI_EXAMPLE_API_KEY", text)
        self.store.save("example", Secret(OTHER_SECRET))
        code, text, _ = self.run_cli("provider", "key", "status")
        self.assertIn("example: API key stored", text)
        code, text, _ = self.run_cli("provider", "use", "example")
        self.assertNotIn("needs an API key", text)
        self.assertNotIn(SECRET, self.config.read_text())

    def test_invalid_environment_key_is_reported_by_name(self) -> None:
        """An invalid variable is reported without its value; planning-style creation fails."""
        os.environ["CODER_AI_EXAMPLE_API_KEY"] = f" {SECRET}"
        code, text, _ = self.run_cli("provider", "list")
        self.assertEqual(code, 0)
        self.assertIn("API key invalid (CODER_AI_EXAMPLE_API_KEY is set but is not a valid API key", text)

    def test_store_failure_does_not_use_environment_in_cli(self) -> None:
        """With a locked store, the CLI reports the store error even if the variable is set."""
        os.environ["CODER_AI_EXAMPLE_API_KEY"] = SECRET
        self.backend.fail = KeyringLocked("locked")
        code, text, _ = self.run_cli("provider", "key", "status")
        self.assertIn("example: API key unknown (Fake Keychain is locked", text)

    def test_tui_launch_uses_environment_key(self) -> None:
        """The terminal UI starts with a key from the environment when none is stored."""
        os.environ["CODER_AI_PROVIDER"] = "example"
        os.environ["CODER_AI_EXAMPLE_API_KEY"] = SECRET
        with mock.patch("coder_ai.context.limits.config_path", return_value=self.config), \
                mock.patch("coder_ai.tools.runtime.ToolRuntime.for_folder"), \
                mock.patch("coder_ai.context.manager.ContextManager.for_folder"), \
                mock.patch("coder_ai.ui.app.CoderApp.run") as run:
            code, _, _ = self.run_cli()
        self.assertEqual(code, 0)
        run.assert_called_once()
        self.assertEqual(self.received, [Secret(SECRET)])

    def test_tui_launch_reports_missing_key(self) -> None:
        """The terminal UI does not start when the provider's key is missing."""
        os.environ["CODER_AI_PROVIDER"] = "example"
        with mock.patch("coder_ai.context.limits.config_path", return_value=self.config), \
                mock.patch("coder_ai.tools.runtime.ToolRuntime.for_folder"), \
                mock.patch("coder_ai.context.manager.ContextManager.for_folder"), \
                mock.patch("coder_ai.ui.app.CoderApp.run", side_effect=AssertionError("started")):
            code, _, errors = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("Example needs an API key", errors)
        self.assertIn("coder provider key set example", errors)


class PlanMissingKeyTests(AgentTestCase):
    """`coder plan` stops before sending anything when the provider's key is missing."""

    def test_missing_key_stops_planning(self) -> None:
        """Exit code 2, an actionable message, and no request to any provider."""
        output, errors = io.StringIO(), io.StringIO()
        fake = PlanningOllama([two_tasks()])
        store = CredentialStore(FakeBackend(), "Fake")
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch.dict(registry._PROVIDERS, {"example": key_provider("example")}), \
                    mock.patch.object(credentials_module, "CredentialStore", return_value=store), \
                    mock.patch("coder_ai.context.store.context_root", return_value=self.store_dir), \
                    mock.patch("coder_ai.context.limits.config_path", return_value=self.base / "c.toml"), \
                    mock.patch("coder_ai.config.settings.config_path", return_value=self.base / "c.toml"), \
                    mock.patch("coder_ai.context.project._Detector.git"), \
                    mock.patch("coder_ai.core.ollama_client.OllamaClient", return_value=fake), \
                    mock.patch.dict(os.environ, {"CODER_AI_PROVIDER": "example"}), \
                    redirect_stdout(output), redirect_stderr(errors):
                code = main(["plan", "create", "add export"])
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 2)
        self.assertIn("Provider configuration error: Example needs an API key", errors.getvalue())
        self.assertEqual(fake.requests, [])


class ProviderCommandUITests(ContextUITestCase):
    """The /provider command shows the active provider without reading any key."""

    async def test_provider_command(self) -> None:
        """Shows the provider, its model and where to change it; nothing is sent."""
        app = self.app()
        with mock.patch.object(credentials_module, "system_backend",
                               side_effect=AssertionError("store used")):
            async with app.run_test() as pilot:
                await self.ready(pilot)
                await self.send(pilot, "/provider")
                await pilot.pause()
                text = " ".join(self.log_text(app).split())
        self.assertIn("Provider: Ollama (ollama), local", text)
        self.assertIn("no API key needed", text)
        self.assertIn("coder provider use NAME", text)
        self.assertEqual(app.provider.client.requests, [])

    def test_provider_text_for_a_key_provider(self) -> None:
        """For a key provider, /provider names both sources and reads neither."""
        app = self.app()
        provider = TextOnlyProvider()
        app.provider = provider
        environ = {"CODER_AI_EXAMPLE_API_KEY": SECRET}
        with mock.patch.dict(registry._PROVIDERS, {"example": key_provider("example")}), \
                mock.patch.object(type(provider), "info", new_callable=mock.PropertyMock,
                                  return_value=ProviderInfo("example", "Example", "https://x", False)), \
                mock.patch.object(credentials_module, "system_backend",
                                  side_effect=AssertionError("store used")), \
                mock.patch.dict(os.environ, environ):
            text = app._provider_text()
        self.assertIn("Provider: Example (example), cloud", text)
        self.assertIn("OS credential store, or CODER_AI_EXAMPLE_API_KEY if none is stored", text)
        self.assertNotIn(SECRET, text)


class ScriptedBackend(FakeBackend):
    """A fake backend whose numbered calls can fail, and that can replace like macOS does.

    keyring's macOS backend replaces an entry by deleting it and then adding the new one;
    with delete_first=True a failing write therefore loses the old entry, as it would there.
    """

    def __init__(self, fail_at: dict | None = None, delete_first: bool = True,
                 store_instead: str | None = None) -> None:
        """fail_at maps (call name, 1-based call number) to the exception that call raises."""
        super().__init__()
        self.fail_at = dict(fail_at or {})
        self.delete_first = delete_first
        self.store_instead = store_instead
        self.counts: dict[str, int] = {}

    def _check(self, name: str, service: str, account: str) -> None:
        """Record a call and raise the failure planned for this call, if any."""
        self.calls.append((name, service, account))
        self.counts[name] = self.counts.get(name, 0) + 1
        failure = self.fail_at.get((name, self.counts[name]))
        if failure is not None:
            raise failure

    def set_password(self, service: str, account: str, value: str) -> None:
        """Delete any old value first (like macOS), then store the value or a wrong one."""
        if self.delete_first:
            self.entries.pop((service, account), None)
        self._check("set", service, account)
        stored = value if self.store_instead is None else self.store_instead
        self.store_instead = None  # Only the first write is corrupted.
        self.entries[(service, account)] = stored


def keychain_error(wrapper: type[Exception], status: int) -> Exception:
    """Return an error shaped like keyring's macOS errors: a wrapper raised from api.Error."""
    api_error = type("Error", (Exception,), {"__module__": "keyring.backends.macOS.api",
                                             "__doc__": "Shaped like keyring's api.Error."})
    error = wrapper(f"Can't use keychain: ({status}, 'Unknown Error {SECRET}')")
    error.__cause__ = api_error(status, f"Unknown Error {SECRET}")
    return error


class KeyringError(Exception):
    """Named like keyring.errors.KeyringError."""


class PasswordSetError(KeyringError):
    """Named like keyring.errors.PasswordSetError."""


class PasswordDeleteError(KeyringError):
    """Named like keyring.errors.PasswordDeleteError."""


class StoreErrorAssertions(KeyProviderTestCase):
    """Shared checks for store errors."""

    def assertClean(self, error: BaseException) -> None:
        """The error has no chained backend exception and never shows a credential."""
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertNoSecret(str(error), repr(error), "".join(traceback.format_exception(error)))

    def stored(self, store_backend: FakeBackend) -> str | None:
        """Return the raw value the fake holds for 'example'."""
        return store_backend.entries.get((SERVICE, "example:api-key"))


class ReplacementTests(StoreErrorAssertions):
    """save() verifies the key and puts the previous state back when it cannot finish."""

    def store_with(self, backend: ScriptedBackend, previous: str | None = OTHER_SECRET):
        """Return a store over backend, holding previous for 'example' if given."""
        if previous is not None:
            backend.entries[(SERVICE, "example:api-key")] = previous
        return CredentialStore(backend, "Fake Keychain")

    def test_first_save_and_replacement_succeed(self) -> None:
        """First save returns False, replacement True; each write is read back."""
        backend = ScriptedBackend()
        store = self.store_with(backend, previous=None)
        self.assertFalse(store.save("example", Secret(SECRET)))
        self.assertEqual([call[0] for call in backend.calls], ["get", "set", "get"])
        self.assertTrue(store.save("example", Secret(OTHER_SECRET)))
        self.assertEqual(self.stored(backend), OTHER_SECRET)

    def test_failed_write_restores_the_previous_key(self) -> None:
        """A write that deleted the old key and then failed puts the old key back."""
        for failure, expected in ((RuntimeError(f"add {SECRET}"), CredentialStoreError),
                                  (KeyringLocked(f"add {SECRET}"), CredentialStoreLocked),
                                  (PermissionError(f"add {SECRET}"), CredentialStoreLocked)):
            with self.subTest(failure=type(failure).__name__):
                backend = ScriptedBackend({("set", 1): failure})
                store = self.store_with(backend)
                with self.assertRaises(expected) as caught:
                    store.save("example", Secret(SECRET))
                self.assertIs(type(caught.exception), expected)
                self.assertIn("Could not save" if expected is CredentialStoreError else "Fake",
                              str(caught.exception))
                self.assertIn("The previous API key was restored.", str(caught.exception))
                self.assertEqual(self.stored(backend), OTHER_SECRET)
                self.assertClean(caught.exception)

    def test_failed_write_that_kept_the_old_key(self) -> None:
        """A backend that fails without deleting leaves the old key alone; nothing is rewritten."""
        backend = ScriptedBackend({("set", 1): RuntimeError("x")}, delete_first=False)
        store = self.store_with(backend)
        with self.assertRaisesRegex(CredentialStoreError,
                                    "previous API key is unchanged") as caught:
            store.save("example", Secret(SECRET))
        self.assertEqual(backend.counts["set"], 1)
        self.assertEqual(self.stored(backend), OTHER_SECRET)
        self.assertClean(caught.exception)

    def test_failed_first_write_stores_nothing(self) -> None:
        """Without a previous key, a failed write leaves the store empty."""
        backend = ScriptedBackend({("set", 1): RuntimeError("x")})
        store = self.store_with(backend, previous=None)
        with self.assertRaisesRegex(CredentialStoreError, "Nothing was stored") as caught:
            store.save("example", Secret(SECRET))
        self.assertIsNone(self.stored(backend))
        self.assertNotIn("delete", backend.counts)
        self.assertClean(caught.exception)

    def test_failed_read_back_restores_the_previous_key(self) -> None:
        """If the new key cannot be read back, the previous key is put back and verified."""
        backend = ScriptedBackend({("get", 2): KeyringError(f"read {SECRET}")})
        store = self.store_with(backend)
        with self.assertRaisesRegex(CredentialStoreError,
                                    "previous API key was restored") as caught:
            store.save("example", Secret(SECRET))
        self.assertIn("Could not read", str(caught.exception))
        self.assertEqual(self.stored(backend), OTHER_SECRET)
        self.assertClean(caught.exception)

    def test_wrong_value_read_back(self) -> None:
        """A different value read back is not trusted: the old key returns, or the entry goes."""
        backend = ScriptedBackend(store_instead="sk-garbled")
        store = self.store_with(backend)
        with self.assertRaisesRegex(CredentialStoreError,
                                    "read back.*previous API key was restored"):
            store.save("example", Secret(SECRET))
        self.assertEqual(self.stored(backend), OTHER_SECRET)

        backend = ScriptedBackend(store_instead="sk-garbled")
        store = self.store_with(backend, previous=None)
        with self.assertRaisesRegex(CredentialStoreError, "unverified entry was removed") as caught:
            store.save("example", Secret(SECRET))
        self.assertIsNone(self.stored(backend))
        self.assertEqual(backend.entries, {})  # Nothing orphaned or duplicated.
        self.assertClean(caught.exception)

    def test_rollback_failures_are_reported(self) -> None:
        """When putting the old state back fails, the error says the key may be lost."""
        cases = (
            ("restore write fails", {("set", 1): RuntimeError("a"), ("set", 2): RuntimeError("b")},
             OTHER_SECRET, "could not be restored and may be lost"),
            ("state cannot be checked", {("set", 1): RuntimeError("a"),
                                         ("get", 2): RuntimeError("b")},
             OTHER_SECRET, "could not be checked"),
            ("cleanup fails", {("delete", 1): RuntimeError("b")}, None,
             "An unverified entry may remain"),
        )
        for name, fail_at, previous, text in cases:
            with self.subTest(case=name):
                backend = ScriptedBackend(fail_at, store_instead="sk-garbled"
                                          if previous is None else None)
                store = self.store_with(backend, previous)
                with self.assertRaises(CredentialStoreError) as caught:
                    store.save("example", Secret(SECRET))
                self.assertIn(text, str(caught.exception))
                self.assertClean(caught.exception)

    def test_failure_before_writing_changes_nothing(self) -> None:
        """If the current key cannot be read first, nothing is written."""
        backend = ScriptedBackend({("get", 1): KeyringLocked("x")})
        store = self.store_with(backend)
        with self.assertRaises(CredentialStoreLocked):
            store.save("example", Secret(SECRET))
        self.assertNotIn("set", backend.counts)
        self.assertEqual(self.stored(backend), OTHER_SECRET)

    def test_cli_reports_the_outcome_without_the_key(self) -> None:
        """`coder provider key set` exits 1 and says the previous key was restored."""
        backend = ScriptedBackend({("set", 1): RuntimeError(f"add {SECRET}")})
        store = self.store_with(backend)
        output, errors = io.StringIO(), io.StringIO()
        fake_stdin = io.StringIO(SECRET)
        with mock.patch.object(credentials_module, "CredentialStore", return_value=store), \
                mock.patch.object(sys, "stdin", fake_stdin), redirect_stdout(output), \
                redirect_stderr(errors):
            code = main(["provider", "key", "set", "example", "--stdin"])
        self.assertEqual(code, 1)
        self.assertIn("Secure credential storage error: Could not save", errors.getvalue())
        self.assertIn("The previous API key was restored.", errors.getvalue())
        self.assertNoSecret(output.getvalue(), errors.getvalue())
        self.assertEqual(self.stored(backend), OTHER_SECRET)


class KeychainErrorClassificationTests(StoreErrorAssertions):
    """macOS Keychain result codes, simulated with errors shaped like keyring 25.7.0's."""

    def operations(self, store: CredentialStore):
        """Return (name, action) pairs for read, write and delete."""
        return (("read", lambda: store.get("example")),
                ("write", lambda: store.save("example", Secret(SECRET))),
                ("delete", lambda: store.delete("example")))

    def backend_failing(self, operation: str, error: Exception) -> FakeBackend:
        """Return a backend holding a key whose given operation raises error."""
        name = {"read": "get", "write": "set", "delete": "delete"}[operation]
        backend = FakeBackend(fail=error, fail_on=(name,))
        backend.entries[(SERVICE, "example:api-key")] = OTHER_SECRET
        return backend

    def test_status_codes_per_operation(self) -> None:
        """-128 and -25308 mean locked; -25293 and unknown codes stay generic; text is dropped."""
        wrappers = {"read": KeyringError, "write": PasswordSetError, "delete": PasswordDeleteError}
        cases = ((-128, CredentialStoreLocked, "locked or denied access"),
                 (-25308, CredentialStoreLocked, "cannot ask to be unlocked"),
                 (-25293, CredentialStoreError, "Could not"),
                 (-67030, CredentialStoreError, "Could not"),
                 (-99999, CredentialStoreError, "Could not"))
        for status, expected, text in cases:
            for operation, wrapper in wrappers.items():
                with self.subTest(status=status, operation=operation):
                    backend = self.backend_failing(operation, keychain_error(wrapper, status))
                    store = CredentialStore(backend, "Fake Keychain")
                    action = dict(self.operations(store))[operation]
                    with self.assertRaises(expected) as caught:
                        action()
                    self.assertIs(type(caught.exception), expected)
                    self.assertIn(text, str(caught.exception))
                    self.assertIn(f"OSStatus {status}", str(caught.exception))
                    self.assertClean(caught.exception)
                    self.assertEqual(self.stored(backend), OTHER_SECRET)

    def test_item_not_found(self) -> None:
        """-25300 means no key: reading gives None (as keyring does); deleting returns False."""
        backend = FakeBackend()
        self.assertIsNone(CredentialStore(backend, "F").get("example"))
        backend = self.backend_failing("delete", keychain_error(PasswordDeleteError, -25300))
        self.assertFalse(CredentialStore(backend, "F").delete("example"))

    def test_permission_errors_per_operation(self) -> None:
        """PermissionError in read, write or delete is reported as locked/denied."""
        for operation in ("read", "write", "delete"):
            with self.subTest(operation=operation):
                backend = self.backend_failing(operation, PermissionError(f"no {SECRET}"))
                store = CredentialStore(backend, "Fake Keychain")
                with self.assertRaisesRegex(CredentialStoreLocked, "Permission denied") as caught:
                    dict(self.operations(store))[operation]()
                self.assertClean(caught.exception)
                self.assertEqual(self.stored(backend), OTHER_SECRET)

    def test_no_environment_fallback_after_any_read_failure(self) -> None:
        """Every simulated read failure propagates; the variable is never used."""
        environ = {"CODER_AI_EXAMPLE_API_KEY": SECRET}
        for error in (keychain_error(KeyringLocked, -128), keychain_error(KeyringError, -25308),
                      keychain_error(KeyringError, -25293), keychain_error(KeyringError, -99999),
                      PermissionError("x")):
            with self.subTest(error=str(error.__cause__ or error)[:12]):
                store = CredentialStore(FakeBackend(fail=error), "Fake Keychain")
                with self.assertRaises(CredentialStoreError) as caught:
                    store.resolve("example", environ)
                self.assertClean(caught.exception)
                with self.assertRaises(CredentialStoreError):
                    create_provider(Settings(provider="example"), store, environ)
        self.assertEqual(self.received, [])

    def test_status_is_read_only_from_macos_errors(self) -> None:
        """Only an integer first argument of keyring's macOS api errors counts as a status."""
        status = credentials_module._keychain_status
        self.assertEqual(status(keychain_error(KeyringError, -25308)), -25308)
        self.assertIsNone(status(RuntimeError(-25308)))
        other = KeyringError("x")
        other.__cause__ = OSError(-25308, "not from the macOS backend")
        self.assertIsNone(status(other))
        shaped = type("Error", (Exception,), {"__module__": "keyring.backends.macOS.api"})
        self.assertIsNone(status(shaped("-25308")))
        self.assertIsNone(status(shaped(True)))


@unittest.skipUnless(sys.platform == "darwin"
                     and __import__("importlib").util.find_spec("keyring"),
                     "needs keyring's macOS backend module")
class RealMacOSBackendWrapperTests(StoreErrorAssertions):
    """keyring's real macOS Keyring class, with every Security call replaced by a fake.

    The three api functions are always patched together, so the real Keychain is never
    reached: this checks keyring's own error wrapping, not the OS.
    """

    def run_with(self, find=None, add=None, delete=None):
        """Patch keyring's macOS api calls and return a store over the real backend class."""
        from keyring.backends import macOS
        from keyring.backends.macOS import api

        def refuse(*args, **kwargs):
            """Fail loudly if an unplanned Security call happens."""
            raise AssertionError("unexpected Keychain call")

        patcher = mock.patch.multiple(api, find_generic_password=find or refuse,
                                      set_generic_password=add or refuse,
                                      delete_generic_password=delete or refuse)
        patcher.start()
        self.addCleanup(patcher.stop)
        return CredentialStore(macOS.Keyring(), "macOS Keychain"), api

    def raising(self, status: int):
        """Return a fake api call that fails with the given OSStatus, as the real one does."""
        from keyring.backends.macOS import api

        def call(*args, **kwargs):
            """Raise api.Error for status, through keyring's own status mapping."""
            api.Error.raise_for_status(status)

        return call

    def test_real_wrapping_is_classified(self) -> None:
        """Real keyring wrapping of each status, for read and delete."""
        cases = ((-128, CredentialStoreLocked), (-25308, CredentialStoreLocked),
                 (-25293, CredentialStoreError), (-99999, CredentialStoreError))
        for status, expected in cases:
            with self.subTest(status=status, operation="read"):
                store, _ = self.run_with(find=self.raising(status))
                with self.assertRaises(expected) as caught:
                    store.get("example")
                self.assertIs(type(caught.exception), expected)
                self.assertIn(f"OSStatus {status}", str(caught.exception))
                self.assertClean(caught.exception)
            with self.subTest(status=status, operation="delete"):
                store, _ = self.run_with(find=lambda *a: OTHER_SECRET, delete=self.raising(status))
                with self.assertRaises(expected) as caught:
                    store.delete("example")
                self.assertIs(type(caught.exception), expected)
                self.assertClean(caught.exception)

    def test_real_not_found(self) -> None:
        """-25300 reads as no key, and a key that vanished before deletion returns False."""
        store, _ = self.run_with(find=self.raising(-25300))
        self.assertIsNone(store.get("example"))
        store, _ = self.run_with(find=lambda *a: OTHER_SECRET, delete=self.raising(-25300))
        self.assertFalse(store.delete("example"))


if __name__ == "__main__":
    unittest.main()
