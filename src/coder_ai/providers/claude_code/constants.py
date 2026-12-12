"""Claude Code adapter identifiers."""

PROVIDER_ID = "claude-code"
EGRESS_DESTINATION = "anthropic:claude-code-cli"
DEFAULT_TIMEOUT_SECONDS = 300.0
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_PROMPT_BYTES = 500_000

FORBIDDEN_ARGV_TOKENS = frozenset({
    "--bare",
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--add-dir",
    "--worktree",
    "-w",
    "--mcp-config",
})

REQUIRED_HELP_MARKERS = (
    "-p,",
    "--print",
    "--tools",
    "--setting-sources",
    "--no-session-persistence",
    "--output-format",
    "--strict-mcp-config",
    "--permission-prompts",
)