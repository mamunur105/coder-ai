"""Codex CLI adapter identifiers (ADR-035)."""

PROVIDER_ID = "openai-codex"
EGRESS_DESTINATION = "openai:codex-cli"
DEFAULT_TIMEOUT_SECONDS = 300.0
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_PROMPT_BYTES = 500_000

FORBIDDEN_ARGV_TOKENS = frozenset({
    "--yolo",
    "--dangerously-bypass-approvals-and-sandbox",
    "--worktree",
    "--add-dir",
    "--save-project-trust",
})

REQUIRED_EXEC_HELP_MARKERS = (
    "--sandbox",
    "--json",
    "--ignore-user-config",
    "--ephemeral",
    "read-only",
)

REQUIRED_TOP_HELP_MARKERS = (
    "exec",
)