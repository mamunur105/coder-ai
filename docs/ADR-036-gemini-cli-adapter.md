# ADR-036: Google Gemini CLI adapter (Phase 6.3)

- **Status:** Implemented (Phase 6.3), 2026-12-12. Implements [ADR-034](ADR-034-cli-first-external-agents.md).
- **Verification:** automated tests (`tests/test_gemini_cli_reviewer.py`). **Not verified:** live Gemini CLI Google login or network; read-only behavior of `--approval-mode plan` on a live agent session; Windows/Linux.
- **Boundary:** Independent of [D-003](ARCHITECTURE_DECISIONS.md) / [ADR-031](ADR-031-claude-code-reviewer-boundary.md) and [ADR-035](ADR-035-openai-codex-cli-adapter.md).

## Decision

Phase 6.3 delivers a **prompt-only read-only reviewer** via the official **`gemini`** CLI headless mode:

| Control | Choice |
|---------|--------|
| Mode | `gemini -p` (non-interactive; [headless docs](https://google-gemini.github.io/gemini-cli/docs/cli/headless.html)) |
| Read-only | `--approval-mode plan` (CLI help lists `plan` as read-only; **not live-proven** in this repo) |
| Extensions | `-e none` (disable all extensions per configuration docs) |
| Output | `-o json`; parse `response` field ([JSON schema](https://google-gemini.github.io/gemini-cli/docs/cli/headless.html)) |
| CWD | Neutral temporary directory (outside project) |
| Packet | CODER AI-built review packet only |
| Egress | `EgressGate.transfer()` + audit `review.*` / `egress.*` |
| Auth | Cached Gemini CLI login via user's `HOME`; headless auth probe (`-p` minimal JSON) exit/JSON only — **no** `GEMINI_API_KEY` / `GOOGLE_API_KEY` / ADC env to child |
| Forbidden | `--yolo`, `--worktree`, `--skip-trust`, `auto_edit`/`yolo` approval modes, extra policies, MCP/tool allow lists, session resume, ACP, raw output |

If `gemini` is missing, required help markers are absent, auth probe fails, JSON reports `error`, `warnings` (blocked tools), or file stats show modifications, the adapter stays **disabled** or the review **fails**.

## Provider id

`gemini-cli` (`ReviewProvider`, not `ChatProvider`).

## Limitations

- Project-level Gemini settings/hooks may still exist; mitigation is empty temp cwd + extensions none + plan mode, not a full settings bypass flag (unlike Codex `--ignore-user-config`).
- `--sandbox` is not enabled by default: sandbox defaults tie to yolo modes; enabling `-s` was not proven safe for read-only review in automated tests.
- Live verification that `plan` mode prevents writes/tool side effects is **manual / owner-only**.