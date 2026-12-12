# ADR-035: OpenAI Codex CLI adapter (Phase 6.2)

- **Status:** Implemented (Phase 6.2), 2026-12-12. Implements [ADR-034](ADR-034-cli-first-external-agents.md).
- **Verification:** automated tests (`tests/test_codex_cli_reviewer.py`). **Not verified:** live Codex CLI login or network; Windows/Linux.
- **Boundary:** Independent of [D-003](ARCHITECTURE_DECISIONS.md) / [ADR-031](ADR-031-claude-code-reviewer-boundary.md) (Claude only).

## Decision

Phase 6.2 delivers a **prompt-only read-only reviewer** via the official **`codex exec`** command:

| Control | Choice |
|---------|--------|
| Mode | `codex exec` (non-interactive) |
| Sandbox | `--sandbox read-only` (default safe sandbox per OpenAI docs) |
| Config | `--ignore-user-config` (no project/user execpolicy rules) |
| Persistence | `--ephemeral` (no rollout files) |
| Output | `--json` JSONL; extract last `agent_message` text |
| CWD | Neutral temporary directory (outside project) |
| Packet | CODER AI-built review packet only ([ADR-031](ADR-031-claude-code-reviewer-boundary.md) pattern) |
| Egress | `EgressGate.transfer()` + audit `review.*` / `egress.*` |
| Auth | User's Codex login (`codex login status` exit code only; no credential read) |
| Forbidden | `--yolo`, `--dangerously-bypass-approvals-and-sandbox`, `--worktree`, `workspace-write`, `danger-full-access` |

If `codex` is missing, help markers are absent, or `codex login status` fails, the adapter stays **disabled**.

## Provider id

`openai-codex` (`ReviewProvider`, not `ChatProvider`).

## Supersedes

[ADR-033](ADR-033-openai-provider.md) (OpenAI REST ChatProvider) — withdrawn; code removed.