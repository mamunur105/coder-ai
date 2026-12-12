"""Gemini CLI adapter identifiers (ADR-036)."""

PROVIDER_ID = "gemini-cli"
EGRESS_DESTINATION = "google:gemini-cli"
DEFAULT_TIMEOUT_SECONDS = 300.0
AUTH_PROBE_TIMEOUT = 30.0
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_PROMPT_BYTES = 500_000

AUTH_PROBE_PROMPT = 'Return only this JSON object with no markdown: {"findings":[]}'

FORBIDDEN_ARGV_TOKENS = frozenset({
    "--yolo",
    "-y",
    "--worktree",
    "-w",
    "--skip-trust",
    "--allowed-tools",
    "--policy",
    "--admin-policy",
    "--include-directories",
    "--resume",
    "--session-file",
    "--session-id",
    "--acp",
    "--experimental-acp",
    "--raw-output",
    "--accept-raw-output-risk",
    "--prompt-interactive",
    "-i",
})

REQUIRED_HELP_MARKERS = (
    "--prompt",
    "--approval-mode",
    "plan",
    "--output-format",
    "json",
    "--extensions",
    "none",
)