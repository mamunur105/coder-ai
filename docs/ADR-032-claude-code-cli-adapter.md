# ADR-032: Claude Code CLI adapter (Phase 6.1)

- **Status:** Implemented (Phase 6.1), 2026-12-12. Implements [ADR-031](ADR-031-claude-code-reviewer-boundary.md) Option A.
- **Verification:** automated tests on macOS (`tests/test_claude_code_reviewer.py`, `tests/test_review_packet.py`). **Not verified:** manual §8.1 live subscription review; Windows/Linux; every supported `claude` CLI version.
- **Index:** [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md#index). Related: [ADR-030](ADR-030-cloud-egress-gate.md), [ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-official-claude-code-cli-integration).

## Summary

- **`ReviewProvider`** (`coder_ai/review/`): separate from `ChatProvider`; not listed in `coder provider` or model routing.
- **`ClaudeCodeReviewer`** (`coder_ai/providers/claude_code/`): prompt-only `claude -p` with `--tools ""`, `--setting-sources user`, `--strict-mcp-config`, `--no-session-persistence`, `--permission-prompts none`, `--output-format json`; neutral temp cwd; scrubbed env (no `ANTHROPIC_*` / `CODER_AI_*_API_KEY`).
- **Egress:** `packet_from_text()` + `EgressGate.transfer()` per review; audit `review.requested` / `review.completed` (metadata only) plus `egress.*`.
- **CLI:** `coder review status`, `coder review run --task Tn | --packet-file PATH`.
- **Enablement:** `probe_claude_cli()` must find required flags in `claude --help`; otherwise the adapter stays disabled.
- **Packet builder:** `packet_for_task()` includes task fields, verification record summary, and bounded `git diff` when available.

## Out of scope

- Option B worktree self-read; write-capable CLI; D-004 escalation UX (unchanged).