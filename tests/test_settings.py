"""Tests for configuration loading, host normalization and config files."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import audit_isolation  # noqa: F401  Keeps tests off the real audit journal.

from coder_ai.config import settings as settings_module
from coder_ai.config.settings import (
    ConfigError,
    Settings,
    is_loopback_host,
    load_settings,
    normalize_host,
    resolve_settings,
    write_default_config,
)


class TempConfigMixin:
    """Provide a temporary directory and config path for each test."""

    def setUp(self) -> None:
        """Create a fresh temporary directory."""
        self._tmp = tempfile.TemporaryDirectory()
        self.config = Path(self._tmp.name) / "config.toml"

    def tearDown(self) -> None:
        """Remove the temporary directory."""
        self._tmp.cleanup()

    def write(self, text: str) -> None:
        """Write text to the temporary config file."""
        self.config.write_text(text, encoding="utf-8")


class DefaultsTests(TempConfigMixin, unittest.TestCase):
    """Verify defaults when no config file or environment is present."""

    def test_defaults_without_config_file(self) -> None:
        """Use the local endpoint and Qwen Coder by default."""
        settings, sources = resolve_settings(self.config, {})
        self.assertEqual(settings, Settings("http://localhost:11434", "qwen2.5-coder:7b"))
        self.assertEqual(sources, {"ollama_host": "default", "model": "default", "provider": "default"})

    def test_default_template_is_valid_and_changes_nothing(self) -> None:
        """Load the generated template as plain defaults."""
        self.assertTrue(write_default_config(self.config))
        self.assertEqual(load_settings(self.config, {}), Settings())

    def test_default_template_does_not_override_ollama_host(self) -> None:
        """Keep OLLAMA_HOST effective after setup writes the template."""
        write_default_config(self.config)
        settings = load_settings(self.config, {"OLLAMA_HOST": "gpu-box:9999"})
        self.assertEqual(settings.ollama_host, "http://gpu-box:9999")


class PrecedenceTests(TempConfigMixin, unittest.TestCase):
    """Verify the documented order: defaults, OLLAMA_HOST, file, CODER_AI_*."""

    def test_config_file_sets_custom_host_and_model(self) -> None:
        """Read host and model from the [ollama] table."""
        self.write('[ollama]\nhost = "http://gpu-box:11434"\nmodel = "llama3:8b"\n')
        settings, sources = resolve_settings(self.config, {})
        self.assertEqual(settings, Settings("http://gpu-box:11434", "llama3:8b"))
        self.assertEqual(sources["model"], str(self.config))

    def test_ollama_host_env_is_used_without_config(self) -> None:
        """Honour Ollama's own OLLAMA_HOST variable."""
        settings = load_settings(self.config, {"OLLAMA_HOST": "127.0.0.1:8080"})
        self.assertEqual(settings.ollama_host, "http://127.0.0.1:8080")

    def test_config_file_overrides_ollama_host_env(self) -> None:
        """Prefer an explicit config file value over OLLAMA_HOST."""
        self.write('[ollama]\nhost = "http://from-file:11434"\n')
        settings = load_settings(self.config, {"OLLAMA_HOST": "from-env"})
        self.assertEqual(settings.ollama_host, "http://from-file:11434")

    def test_coder_ai_env_overrides_everything(self) -> None:
        """Let CODER_AI_* variables win over the file."""
        self.write('[ollama]\nhost = "http://from-file:11434"\nmodel = "file-model"\n')
        env = {"CODER_AI_OLLAMA_HOST": "http://env:1", "CODER_AI_MODEL": "env-model"}
        self.assertEqual(load_settings(self.config, env), Settings("http://env:1", "env-model"))

    def test_blank_environment_values_are_ignored(self) -> None:
        """Treat empty environment variables as unset."""
        env = {"OLLAMA_HOST": " ", "CODER_AI_MODEL": ""}
        self.assertEqual(load_settings(self.config, env), Settings())


class InvalidConfigTests(TempConfigMixin, unittest.TestCase):
    """Verify that broken configuration fails loudly instead of silently."""

    def test_invalid_toml_raises(self) -> None:
        """Report TOML syntax errors."""
        self.write("[ollama\n")
        with self.assertRaises(ConfigError):
            load_settings(self.config, {})

    def test_non_string_model_raises(self) -> None:
        """Reject a model that is not a string."""
        self.write("[ollama]\nmodel = 7\n")
        with self.assertRaises(ConfigError):
            load_settings(self.config, {})

    def test_non_table_section_raises(self) -> None:
        """Reject an [ollama] value that is not a table."""
        self.write('ollama = "x"\n')
        with self.assertRaises(ConfigError):
            load_settings(self.config, {})


class HostNormalizationTests(unittest.TestCase):
    """Verify Ollama host strings become usable base URLs."""

    def test_bare_host_gets_scheme_and_default_port(self) -> None:
        """Add http:// and :11434 to a bare hostname."""
        self.assertEqual(normalize_host("gpu-box"), "http://gpu-box:11434")

    def test_host_with_port_gets_scheme(self) -> None:
        """Add http:// to host:port."""
        self.assertEqual(normalize_host("localhost:8080"), "http://localhost:8080")

    def test_full_url_is_kept_without_trailing_slash(self) -> None:
        """Keep explicit URLs, including https without a port."""
        self.assertEqual(normalize_host("https://ollama.example.com/"), "https://ollama.example.com")

    def test_bind_all_address_maps_to_loopback(self) -> None:
        """Map 0.0.0.0 to 127.0.0.1 so clients can connect on every OS."""
        self.assertEqual(normalize_host("0.0.0.0"), "http://127.0.0.1:11434")

    def test_ipv6_host_is_bracketed(self) -> None:
        """Keep IPv6 literals valid inside the URL."""
        self.assertEqual(normalize_host("http://[::1]:11434"), "http://[::1]:11434")

    def test_invalid_values_raise(self) -> None:
        """Reject empty values, bad schemes and bad ports."""
        for value in ("", "ftp://host", "http://", "host:notaport"):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                normalize_host(value)

    def test_loopback_detection(self) -> None:
        """Distinguish this machine from remote hosts."""
        self.assertTrue(is_loopback_host("http://localhost:11434"))
        self.assertTrue(is_loopback_host("http://127.0.0.1:11434"))
        self.assertTrue(is_loopback_host("http://[::1]:11434"))
        self.assertFalse(is_loopback_host("http://gpu-box:11434"))


class ConfigFileTests(TempConfigMixin, unittest.TestCase):
    """Verify config file creation and platform directories."""

    def test_write_default_config_never_overwrites(self) -> None:
        """Leave an existing config file untouched."""
        self.write("# my settings\n")
        self.assertFalse(write_default_config(self.config))
        self.assertEqual(self.config.read_text(encoding="utf-8"), "# my settings\n")

    def test_write_default_config_creates_parent_directories(self) -> None:
        """Create missing parent directories."""
        nested = self.config.parent / "a" / "b" / "config.toml"
        self.assertTrue(write_default_config(nested))
        self.assertTrue(nested.is_file())

    def test_template_warns_against_secrets(self) -> None:
        """Tell users not to store credentials in the file."""
        self.assertIn("Never put API keys", settings_module.DEFAULT_CONFIG_TEMPLATE)

    def test_paths_come_from_platformdirs_outside_repository(self) -> None:
        """Use platformdirs with the app name and no author directory."""
        with mock.patch.object(settings_module.platformdirs, "user_config_dir",
                               return_value="/cfg/coder-ai") as user_config_dir:
            self.assertEqual(settings_module.config_path(), Path("/cfg/coder-ai/config.toml"))
        user_config_dir.assert_called_once_with("coder-ai", appauthor=False)

        repo_root = Path(__file__).resolve().parents[1]
        for directory in (settings_module.config_dir(), settings_module.log_dir()):
            self.assertFalse(directory.resolve().is_relative_to(repo_root))


if __name__ == "__main__":
    unittest.main()
