# Instructions for AI coding agents (CODER AI)

Canonical product docs: [docs/PROJECT_VISION.md](docs/PROJECT_VISION.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/ROADMAP.md](docs/ROADMAP.md) · [docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md)

## AI runtime and integration strategy

1. **Ollama is the only local LLM runtime.** Local models run through Ollama. Do not add other local runtimes without an explicit owner decision.
2. **External AI providers use official CLI agents** when a suitable official CLI exists (OpenAI Codex CLI, Anthropic Claude Code CLI, Google Gemini CLI, etc.). Do not add direct REST API adapters for those providers as an alternative to their official CLIs.
3. **No parallel API-key paths for those CLIs.** Do not configure OpenAI/Anthropic/Google API keys in CODER AI for Codex/Claude/Gemini CLI use. Do not extract, copy, or reuse CLI credentials. CLIs authenticate through their own supported login flows.
4. **CLI integrations are optional.** CODER AI must work with Ollama alone. Missing CLIs or logins must not break local use. Never silently fall back to direct API calls or another paid provider ([ADR-014](docs/ARCHITECTURE_DECISIONS.md)).
5. **One adapter per CLI.** Reuse shared review/egress patterns; do not assume identical flags, output formats, or permission models. Verify each CLI version's official documentation and test required restrictions before enabling an adapter.
6. **Security is mandatory.** Preserve audit journal, egress gate, policy engine, bounded subprocess execution, environment scrubbing, and credential isolation. Each CLI needs its own documented, tested permission boundary ([ADR-034](docs/ADR-034-cli-first-external-agents.md)). Claude Code is governed by [D-003](docs/ARCHITECTURE_DECISIONS.md) / [ADR-031](docs/ADR-031-claude-code-reviewer-boundary.md); other CLIs need their own ADR/boundary. Disable an integration if read-only behavior cannot be proven. No project-data transfer without egress consent.

## Workflow

- Follow [docs/ROADMAP.md](docs/ROADMAP.md) phase order; do not skip mandatory phases.
- Record architecture changes in ADRs; do not rewrite history—supersede prior decisions explicitly.
- Run tests (`PYTHONNETWORKDISABLED=1` where applicable) before committing completed phase work.
- Do not force-push `dev`/`main`.