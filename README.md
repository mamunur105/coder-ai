# CODER AI

**A local-first, cost-efficient, autonomous AI coding platform. Today: a local AI coding terminal powered by Ollama.**

CODER AI is an interactive terminal application, built with [Textual](https://textual.textualize.io/), that pairs you with a coding model running on your own machine through [Ollama](https://ollama.com/). [Qwen2.5-Coder](https://ollama.com/library/qwen2.5-coder) is the recommended default model. By default your code and prompts never leave your computer.

> **Status: early development (0.1.0.dev0).** CODER AI is not yet published on PyPI or Homebrew. Install it from source as described below.

## Project direction

CODER AI aims to do as much software development work as reasonably possible with **local AI models**, to reduce the cost of AI-assisted development without giving up quality, security or control.

- **Local AI is the primary engine.** Suitable local models (through Ollama first) do the work; tools are enabled only for models that pass a capability test.
- **Premium AI is optional (Controlled Escalation).** Local models may be switched automatically under your policy. When they are not enough, CODER AI may *ask* to use a premium provider, explaining what would be sent and why. It never escalates silently, approving a plan never counts as premium permission, and no paid API usage is ever started automatically.
- **External AI uses official CLIs only** ([AGENTS.md](AGENTS.md), [ADR-034](docs/ADR-034-cli-first-external-agents.md)): optional read-only reviewers via **`coder review`** (`claude-code`, `openai-codex`, `gemini-cli`). You log in through each vendor's CLI; CODER AI does not manage API keys for Codex/Claude/Gemini or extract CLI credentials. Missing CLIs do not affect local Ollama use.
- **No premium subscription is required.** Every core workflow works with local models only.

Most of this is planned, not built. Today CODER AI can create and edit project text files only after you approve that exact call. It does not delete files, roll a write back, run commands of the model's choosing, or talk to any premium or cloud provider. See [implementation status](docs/ARCHITECTURE.md#implementation-status).

## Project documentation

These version-controlled documents are the source of truth for the project. Read them before planning or implementing significant work:

- [Project vision](docs/PROJECT_VISION.md): product identity, mission, principles, requirements and safety constraints
- [Architecture](docs/ARCHITECTURE.md): principles, implementation status, target architecture, workflow, data-flow boundaries and known risks
- [Architecture decisions](docs/ARCHITECTURE_DECISIONS.md): accepted decisions (ADRs) and decisions pending the owner's approval
- [Roadmap](docs/ROADMAP.md): completed phases and the planned Phases 3 to 10

## Features

### Implemented

- Interactive Textual terminal UI with a scrolling conversation view
- Chat with a local Ollama model (default `qwen2.5-coder:7b`)
- Non-blocking requests, so the UI stays responsive while the model thinks
- Streaming chat answers in the terminal UI: text appears as the model writes it, and **Esc** stops the answer at once, even before the first word arrives (the text so far stays visible but is not saved to the conversation)
- Copy the last answer or the whole conversation to the clipboard
- `coder` and `coder-ai` commands, plus `--version` and `--help`
- `coder doctor`: checks Python, configuration, Ollama connectivity and installed models
- `coder setup`: guided first-time setup that checks your computer and Ollama, picks a suitable model, downloads one only with your consent, verifies it and activates it
- `coder hardware`: read-only profile of OS, CPU, memory, GPU and model storage, with `--json` output
- `coder models`: detects the Ollama CLI and service and lists installed models with their metadata, with `--json` output
- `coder models compatibility` / `coder models recommend`: rates installed models against the detected hardware and recommends the most suitable one (read-only)
- `coder models test-tools`: tests whether installed models make genuine structured tool calls; `coder models recommend --tools` recommends a model that passed
- Model selection: `coder models list`, `coder models show NAME` and `coder models use NAME` list the active provider's models with their availability, location and capabilities (each with its evidence) and change the configured model after confirmation; `/model` does the same in the terminal for the current session only. Remote (Ollama Cloud) models are refused
- Project context: CODER AI scans the project folder read-only, detects its type, languages, frameworks and layout, and adds the most relevant files to each request (`coder context`, `/project`)
- Conversation memory per project: earlier messages, the active task, requirements, decisions and open items are saved locally and resumed next time (`/session`, `/new`, `/clear`)
- Context budget: requests are fitted to the model's real context window, and the UI says what did not fit
- Planning: the local model turns a development request into a reviewable plan of small tasks with dependencies, acceptance criteria and verification steps; CODER AI validates it, keeps it a draft until you approve it, and tracks the task states you set (`coder plan`, `/plan`). Planning itself never edits files; after approval you can run one task at a time with tools (`coder plan run TASK`), with per-call approvals controlled by your **autonomy level** (`coder autonomy show`; default `approve_each_action`)
- Execution reporting and recovery: `coder plan report` (optional `--json`) summarises execution, verification, review and supervisor state without secrets; interrupted runs need `coder plan run TASK --recover` after inspection
- Approved file writes: `create_file`, `write_file` and `edit_file` change text inside the project only after you approve that one call (`write_file` and `edit_file` also require typing `approve`). They do not follow symlinks or leave the project. `rollback_changeset` can undo an AI write (not Git); it refuses if you edited the file since
- Configurable Ollama host and model, stored outside the repository
- Audit journal: a local, append-only record of model requests, tool calls, approvals and protected changes, without prompts, code or credentials (`coder audit`; see [Audit journal](#audit-journal))
- Provider selection (`coder provider`, `/provider`); Ollama is the default. OpenAI is available when you explicitly select it and store an API key. Provider API keys can be kept only in the operating system's credential store, never in the config file (`coder provider key`). Cloud providers require per-request egress consent (Phase 6.0)

### Planned

The detailed, phased plan is in [docs/ROADMAP.md](docs/ROADMAP.md). In summary:

- Project-aware agents that carry out approved plans: coding, testing and review
- Safety layer: project-only file access, approval before writes, deletions and risky commands
- Optional external providers through explicit configuration, including the official Claude Code CLI with your own login
- Cost-aware routing that prefers local models and reports premium usage
- Independent verification before work is reported as done
- PyPI and Homebrew distribution

## Requirements

- Python 3.11 or newer
- [Ollama](https://ollama.com/download), installed and running
- A coding model. The recommended default is about 4.7 GB and runs comfortably with 16 GB of memory:

  ```bash
  ollama pull qwen2.5-coder:7b
  ```

## Installation (from source)

```bash
git clone https://github.com/mamunur105/coder-ai.git
cd coder-ai

python3.12 -m venv .venv          # any Python 3.11 or newer; plain python3 may be older (on macOS, /usr/bin/python3 can be 3.9)
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python --version                   # must report 3.11 or newer
pip install -e ".[dev]"
```

This installs the `coder` and `coder-ai` commands into the virtual environment.

Ollama needs no API key. Storing provider API keys needs the optional `credentials` extra (the `keyring` package): `pip install -e ".[dev,credentials]"`. See [Providers and API keys](#providers-and-api-keys).

## Usage

```bash
coder setup      # guided setup: choose, download (with consent), verify and activate a model
coder doctor     # diagnose Python, config, Ollama connectivity and models
coder hardware   # show this computer's hardware profile (add --json for JSON)
coder models     # show Ollama's status and installed models
coder models list [--json]   # list the provider's models (availability, location, tool test), or the inventory as JSON
coder models show NAME [--json]  # one model's capabilities, each with its evidence
coder models use NAME [--yes]    # make NAME the configured model (asks first)
coder models compatibility [--json]   # rate installed models for this hardware
coder models recommend [--json]       # show the most suitable installed model
coder models recommend --tools       # best model for project tools (tested ones only)
coder models test-tools [MODEL|--all]  # test for genuine structured tool calls
coder context [show]   # what CODER AI knows about the current project (add --json)
coder context refresh  # rescan the project; only changed files are re-read
coder context find "where is the config loaded"  # which files a request would retrieve
coder context session  # this project's current conversation
coder context clear [--sessions]  # delete the saved index (and conversations)
coder plan create "add a CSV export"  # ask the local model for a draft plan
coder plan [status]    # progress, dependencies and the next task (add --json)
coder plan approve     # approve the draft after reviewing it (asks first)
coder plan run T1          # run one approved task with tools (needs a tool-capable model)
coder plan run T1 --recover  # clear an interrupted run record, then retry
coder plan run T1 --no-verify  # skip deterministic checks after the run
coder plan verify T1       # re-run allowlisted checks; completes the task when they pass
coder plan task done T1 "tests pass"  # mark a task as you work through it
coder plan replan "also export JSON"  # revise the plan; finished tasks are kept
coder audit [status]  # where the audit journal is, its head and health
coder audit verify     # check the journal's hash chain (exit 1 on a problem)
coder audit list [--limit N] [--type T] [--outcome O]  # recent events, newest first
coder audit export FILE  # write a verifiable copy (never overwrites)
coder audit archive    # keep the journal and start a linked new one (asks first)
coder audit resolve    # record unknown outcomes of interrupted protected actions (asks first)
coder            # open the interactive terminal (coder-ai does the same)
coder --version
coder --help
```

In the terminal, type a request and press **Enter**. The answer appears as the model writes it; press **Esc** to stop it. A stopped answer stays on screen but is not saved to the conversation memory. **Up/Down** recalls earlier prompts. Press **Ctrl+Q** to exit. Type `/help` for the context commands described in [Project and conversation context](#project-and-conversation-context), `/plan help` for [planning](#planning-and-task-tracking), and `/reviewers` for external CLI reviewer availability. With an approved plan and a tool-capable model, `/plan run T1` executes one task with the same per-call approvals as the CLI.

Without installing, you can also run `python coder.py` or `PYTHONPATH=src python -m coder_ai` from the repository root, as long as the dependencies are installed.

## First-time setup

After installing CODER AI and [Ollama](https://ollama.com/download), run:

```bash
coder setup
```

Setup walks through six steps and changes nothing without asking:

1. **Checking this computer:** operating system, CPU, memory, GPU (VRAM or unified memory), free storage.
2. **Checking Ollama:** whether the CLI is installed and the service is running. If Ollama is missing or stopped, setup explains what to do and lets you check again. It never installs or starts Ollama, and never changes the configured host.
3. **Looking at installed models:** every installed model is rated for this hardware.
4. **Choosing a model:** if an installed model is suitable, it is recommended, so nothing needs to be downloaded. Otherwise setup recommends a download from a small list of known coding models (the Qwen2.5-Coder family) that fit the hardware. Press Enter to accept the recommendation, `m` to choose another suitable model, or `q` to quit. Unsupported and not-recommended models are never offered. If you have already configured a different suitable model, it stays the default choice.
5. **Getting the model ready:** for a download, setup first shows the model, its approximate download size, your free storage before and after, and its compatibility, then asks `Download ...? [y/N]`. Pressing Enter means no. If less than 2 GB would remain, or free storage is unknown, you must type `yes` in full; if the model cannot fit, setup refuses. The download runs through your local Ollama with progress shown. Setup then verifies the model separately at each stage: Ollama lists it, its metadata can be read, it is re-rated with its real metadata, a short local test prompt succeeds (with the response time shown), and, if Ollama reports tool support, a harmless test tool call is tried. The tool is never executed. The tool result is reported as `verified` (a structured call), `text only` (the call was written as plain text), `not observed`, `not tested` or `failed`. Metadata alone never counts as proof of tool calling.
6. **Activating:** only a model that passed verification can be activated. If it differs from your current model, setup asks before changing it (Enter means no), then writes only the `model` line of your config file, keeping your other settings and comments. The write is atomic, so a failure leaves the previous file intact.

Afterwards, run `coder doctor` to see everything, including when the model was last verified.

**If something goes wrong,** nothing is activated, and your last working configuration stays as it was. A failed or interrupted download is never retried with another model, and nothing is deleted. Ollama may keep a partial download and resume it next time. Ctrl+C stops setup safely at any point. In a non-interactive terminal, setup only reports its recommendation and never downloads or activates anything.

| Exit code | Meaning |
|---|---|
| 0 | A verified model is active |
| 1 | Setup did not finish (Ollama unavailable, declined, failed verification, or quit) |
| 2 | The config file is invalid; setup does not change it |
| 130 | Cancelled with Ctrl+C |

Setup records the last successful verification in `setup-state.json` next to the config file: model name, time, classification, test response time, tool-check result and Ollama version. It stores no secrets or hardware identifiers.

Recommendations and download sizes are estimates. They do not guarantee that a model will run well on your computer.

## Ollama setup

1. Install Ollama from <https://ollama.com/download> (on macOS, `brew install ollama` also works).
2. Start it: open the Ollama app, or run `ollama serve`.
3. Pull a model: `ollama pull qwen2.5-coder:7b`.
4. Run `coder doctor` or `coder models` to confirm that CODER AI can reach Ollama and find the model.

CODER AI never downloads models by itself.

## Configuration

`coder setup` creates a commented configuration file in your platform's standard location:

| Platform | Config file | Logs directory |
|---|---|---|
| macOS | `~/Library/Application Support/coder-ai/config.toml` | `~/Library/Logs/coder-ai/` |
| Linux | `~/.config/coder-ai/config.toml` | `~/.local/state/coder-ai/log/` |
| Windows | `%LOCALAPPDATA%\coder-ai\config.toml` | `%LOCALAPPDATA%\coder-ai\Logs\` |

```toml
# provider = "ollama"

[ollama]
# host = "http://localhost:11434"
# model = "qwen2.5-coder:7b"
```

Settings are applied in this order, later ones winning:

1. Built-in defaults (provider `ollama`, `http://localhost:11434`, `qwen2.5-coder:7b`)
2. The `OLLAMA_HOST` environment variable
3. The config file
4. The `CODER_AI_PROVIDER`, `CODER_AI_OLLAMA_HOST` and `CODER_AI_MODEL` environment variables

`provider` selects the AI provider. Ollama (local) is the default and currently the only provider; an unknown name is reported as a configuration error. Existing config files without a `provider` line keep working unchanged. Choosing the provider never contacts it, downloads anything or switches to another provider (see [Architecture: provider-neutral interface](docs/ARCHITECTURE.md#provider-neutral-interface)).

Hosts can be written as `host`, `host:port` or a full URL. `coder setup` never overwrites an existing config file. API keys, tokens and passwords are not allowed in the config file: a key named like `api_key`, `token`, `secret`, `password` or `credentials` (in any table) stops CODER AI with a configuration error that names the key, never its value.

### Providers and API keys

```
coder provider                      # list providers and show the active one (same as `coder provider list`)
coder provider use NAME             # make NAME the active provider (writes `provider` to the config file)
coder provider key set NAME         # save or replace NAME's API key (hidden input)
coder provider key set NAME --stdin # read the key from standard input, for scripts
coder provider key remove NAME      # delete NAME's stored key (asks first; --yes skips)
coder provider key status           # check whether secure credential storage is available
```

In the terminal UI, `/provider` shows the active provider; changes are made with `coder provider` and take effect the next time CODER AI starts.

### Models

`coder models list` shows the models of the active provider only, with their availability (`available`, `not installed` or `unknown`), location (`local`, `remote (refused)` or `unknown`) and the tool-call test state for that exact build. `coder models show NAME` adds the capability profile: each capability is `supported`, `unsupported` or `unknown`, together with its evidence (`provider_api`, `verified_test`, `provider_metadata` or `none`). Metadata can only restrict; it never enables tools, and unknown never counts as supported.

`coder models use NAME` writes the model to the config file after confirmation (`--yes` skips the question). It accepts only a model the provider lists and does not report as remote, and does not test it; `coder setup` remains the full verification workflow. If `CODER_AI_MODEL` is set, it still overrides the file, and the command says so.

In the terminal UI, `/model` lists the models and the session model's capabilities, and `/model NAME` switches **this session only** after a Yes/No question (No is the default); the config file is not changed. A switch is refused while an answer, a tool turn or planning is running. The conversation is kept, the context window is recomputed, and project tools stay off until the new model's exact build has passed the tool-call test. Switching provider in the terminal UI is not supported.

**Remote models are refused.** There is no consent mechanism yet for sending data to an external service ([ADR-015](docs/ARCHITECTURE_DECISIONS.md#adr-015-explicit-consent-for-external-data-transfer)), so CODER AI refuses an Ollama Cloud model, one Ollama reports with `remote_host`/`remote_model`, at startup (from the config file or `CODER_AI_MODEL`, exit code 2), before every model request, and when selecting a model. If Ollama cannot be asked whether a model is local, the request is not sent. Design: [ADR-020](docs/ADR-020-model-identity-registry-and-capability-profiles.md).

- **Ollama** is the default and needs no API key. The key commands refuse it and never touch the credential store for it. No cloud provider is implemented yet (roadmap phase 6), so today no provider uses a stored key.
- **Choosing a provider** only happens when you run `coder provider use`, edit `provider` in the config file, or set `CODER_AI_PROVIDER` (which overrides the file for that environment). CODER AI never switches provider by itself and never falls back to a paid API. If the active provider needs a key and none is stored, `coder` and `coder plan` stop with an error that says how to add one.
- **Where keys are kept:** only in the operating system's credential store, under the service name `coder-ai` and the account `<provider>:api-key`:

  | Platform | Credential store | Requirement |
  |---|---|---|
  | macOS | Keychain (login keychain) | None beyond the `credentials` extra |
  | Windows | Windows Credential Manager | None beyond the `credentials` extra |
  | Linux | Secret Service (for example GNOME Keyring, or KeePassXC with Secret Service enabled) | A running, unlocked Secret Service provider and a D-Bus session. Headless servers and containers usually have none |

- **If no secure store is available** (extra not installed, no Secret Service, locked keychain, access denied), the command fails with an explanation. CODER AI never stores a key in plain text instead, and it ignores keyring's own backend configuration, so file-based or plain-text keyring backends are never used even if installed.
- **Environment variable fallback:** each provider that uses a key has its own variable, `CODER_AI_<PROVIDER>_API_KEY` with the provider id in upper case (for a provider `example`, `CODER_AI_EXAMPLE_API_KEY`). No implemented provider uses a key today, so no such variable has any effect yet; Ollama has none. The order is:
  1. A key stored in the OS credential store is always used first.
  2. Only if none is stored is the variable read. An empty variable counts as unset; any other value is used exactly as given and must contain no spaces or control characters (at most 4096 characters), or CODER AI stops with an error that names the variable, never its value.
  3. If the credential store is unavailable, locked or fails, CODER AI reports that and does **not** fall back to the variable.

  Keys from variables are never saved, and CODER AI removes these variables from the environment of programs it starts itself. `coder provider list` and `coder provider key status` say where a key comes from (`API key stored` or `API key from CODER_AI_..._API_KEY`), never what it is.
- **Keys are never shown:** interactive input is hidden; without a terminal a key is read only with `--stdin`. Keys are never printed, logged, written to the config file, included in error messages or shown by `coder doctor`. Status output only says whether a key is stored.
- **Limitations:**
  - Anyone who can use your unlocked OS account can usually read its credential store; CODER AI cannot protect a key from them.
  - Environment variables are less protected than the OS credential store: depending on your operating system and how CODER AI is started, other processes running as you (and administrators) may be able to read them, and shell history, profiles or service files may keep a copy. Prefer `coder provider key set` where a credential store is available.
  - Real credential-store use has been verified only for availability on macOS; see [Platform support](#platform-support).

An optional `[context]` table limits how much context CODER AI sends (see [Context window and budget](#context-window-and-budget)):

```toml
[context]
# max_tokens = 4096        # never use more than this many tokens per request
# response_tokens = 1024   # tokens kept free for the model's answer
```

## Audit journal

CODER AI records what it does and what you decide in a local, append-only journal: model requests (counts, token usage and the model build when known, not content), tool calls and the status of their results, approvals and denials, plan decisions, task states you set, deletions of saved context or plans, creation of the config file, configuration and API-key changes (never the key), refused remote models or unsafe Git repositories, and which `coder` command ran. It never records prompts, answers, file contents, code, tool input or output, command arguments, credentials or absolute paths, and it never leaves your computer.

- **Where:** `~/Library/Application Support/coder-ai/audit/journal.sqlite3` on macOS (the user data folder on other systems), readable only by you. `coder audit status` shows the path.
- **Always on:** there is no option to switch it off. Protected actions (approving a tool or plan, changing the configuration or an API key, deleting saved context or plans, downloading a model) are **not performed** if they cannot be recorded first. Other events that cannot be recorded produce a warning, and the terminal UI's status line shows `Audit: unavailable`.
- **Interrupted protected actions:** if a protected action ran but its result could not be recorded (or CODER AI was stopped in the middle of it), CODER AI cannot know whether it happened. Every CODER AI process then refuses protected actions, even after a restart. `coder audit status` lists the affected actions. Check each one yourself, then run `coder audit resolve`, which records their outcome as unknown and allows protected actions again; nothing is deleted. A protected action still running in another window (such as a model download) also holds others back until it finishes.
- **Integrity:** each event is linked to the previous one by a SHA-256 hash. `coder audit verify` finds edited, missing, reordered or duplicated events. It is tamper-evident, not tamper-proof: it cannot find the removal of the newest events, a complete rewrite or a deleted file. To guard against that, note the head shown by `status` or keep an export (`coder audit export FILE`; check it later with `coder audit verify --export FILE`).
- **Size:** nothing is deleted automatically. `coder audit archive` moves the current journal, unchanged, into the `archive` folder and starts a new one linked to it. Other CODER AI windows can stay open: they wait briefly and then write to the new journal; if one keeps the journal busy for more than 5 seconds, nothing is archived and you can try again. Delete old archives yourself if you no longer need them.
- **Platforms:** tested on macOS. Windows and Linux have not been verified yet.

## Hardware detection

`coder hardware` collects the facts CODER AI will use to recommend suitable local models. Example output from a 16 GB M2 Pro MacBook Pro:

```text
$ coder hardware
Operating system  macOS 27.2.1 (kernel 27.2.0)
Architecture      arm64
CPU               Apple M2 Pro
CPU cores         10 physical, 10 logical
Memory            16.0 GiB total, 5.8 GiB available (estimate)
GPU               Apple M2 Pro: integrated, 16 GPU cores, Metal 4
GPU memory        unified memory, shared with the CPU (16.0 GiB total)
Model storage     201.7 GiB free of 460.4 GiB at ~/.ollama/models
Python            3.12.16 (CPython) ~/coder-ai/.venv/bin/python
CODER AI          ~/coder-ai/src/coder_ai
```

`coder hardware --json` prints the same profile as JSON (`schema_version: 1`). Sizes are in bytes, and any value that could not be determined is `null` rather than a guess. `gpu_detection` is `detected`, `none_found` (detection worked and found no GPU) or `unavailable` (detection itself failed). A `notes` list explains anything that could not be read. `coder doctor` also shows a short hardware summary.

Detection is read-only. It runs only standard system tools with timeouts, needs no administrator rights, makes no network calls and sends nothing anywhere. Paths are shown relative to `~`, and no hostnames, usernames or serial numbers are collected.

| Platform | Sources |
|---|---|
| macOS | `sysctl`, `vm_stat`, `sw_vers`, `system_profiler SPDisplaysDataType` |
| Linux | `/etc/os-release`, `/proc/cpuinfo`, `/proc/meminfo`, `/sys/class/drm`, plus `nvidia-smi` and `lspci` if installed |
| Windows | Registry (CPU, architecture, display adapters), PowerShell `Win32_Processor` (core counts), `GlobalMemoryStatusEx` (memory) |

On Apple Silicon, the GPU uses **unified memory** shared with the CPU, so it is reported as unified memory, never as dedicated VRAM. Model storage is measured where Ollama keeps models: `OLLAMA_MODELS` if set, otherwise `~/.ollama/models` (or `/usr/share/ollama/.ollama/models` for the Linux service install).

## Ollama detection and installed models

`coder models` checks your existing Ollama setup and lists the models it already has. It never installs, starts, stops or updates Ollama, and never downloads, deletes or changes models.

```text
$ coder models
Ollama CLI      installed (/opt/homebrew/bin/ollama, version 0.40.18)
Ollama service  running (Ollama 0.40.18)
Endpoint        http://localhost:11434 (local, from default)
Models          1 installed

NAME              FAMILY  PARAMS  QUANT   SIZE    MAX CONTEXT  CAPABILITIES
qwen2.5-coder:7b  qwen2   7.6B    Q4_K_M  4.7 GB  32768        completion, tools, insert
```

**Installation and service are checked separately.** The CLI is looked for on `PATH` and in standard install locations, and its version comes from `ollama --version`. The service is checked by calling `/api/version` on the configured endpoint, using the same settings precedence as the rest of CODER AI. The configured host is never changed. A port that answers is not treated as an Ollama installation, and an unreachable API does not mean the CLI is missing.

| State | Meaning | `coder models` exit code |
|---|---|---|
| ready | The endpoint answered `/api/version` like Ollama | 0 |
| stopped | The CLI is installed, but nothing answers on the local endpoint | 1 |
| not_installed | No CLI found and nothing answers on the local endpoint | 1 |
| unreachable | Timeout, or a remote endpoint that cannot be reached | 1 |
| misconfigured | The endpoint answers but not like Ollama | 1 |
| invalid config | The configured host is not a valid URL | 2 |

**Model metadata** comes from Ollama's `/api/tags` (name, digest, size, modification time, format, family, parameter size, quantization) and `/api/show` (architecture, parameter count, maximum context length, embedding length, capabilities such as `completion`, `tools`, `insert` and `vision`). Each model's `sources` map in the JSON output records whether a value was reported by `tags`, by `show`, or `inferred` by CODER AI (for example, a missing tag treated as `latest`). Values Ollama does not report are `null` (shown as `-`). If one model cannot be inspected, the others are still listed, and the error is reported.

`coder models list --json` prints the full inventory (`schema_version: 1`) for scripts and future tools. `coder doctor` also reports the CLI version and the configured model's capabilities.

**Local-first:** `coder models` talks only to the configured Ollama endpoint (local by default) and only reads from it: `/api/version`, `/api/tags` and `/api/show`. It contacts no other service and sends no project files or code. (Chat and planning send your messages and project context to that same Ollama endpoint through `/api/chat`.) Models marked as Ollama Cloud models are flagged `(cloud)`.

## Model compatibility and recommendation

`coder models compatibility` rates every installed model against the detected hardware, and `coder models recommend` picks the most suitable one for CODER AI. Both are read-only: they never download, delete or switch models, and never change CODER AI's configured model.

```text
$ coder models compatibility
MODEL             CLASSIFICATION  TOOLS  MEMORY (NEED / BUDGET)  MAIN REASON
qwen2.5-coder:7b  compatible      yes    5.3 / 10.4 GiB (GPU)    Runs comfortably on this hardware and supports agentic coding.

$ coder models recommend
Recommended model  qwen2.5-coder:7b
Classification     compatible (confidence: high)
Memory             5.3 / 10.4 GiB (GPU)

Why:
  - Needs about 5.3 GiB of a 10.4 GiB budget (about 65% of 16.0 GiB unified memory usable by the GPU).
  - Ollama reports tool-calling support (structured calls are verified separately).
  - Coding-specialized model (inferred from its name).
```

### Classifications

| Classification | Meaning |
|---|---|
| `compatible` | Fits comfortably with GPU acceleration, reports tool calling, and all essential metadata is known |
| `compatible_with_limitations` | Usable, but with a disclosed drawback: CPU-only or partial GPU execution, tight memory, no or unknown tool calling, estimated size, unknown context, short context, a very small model, or aggressive (Q2/Q3) quantization |
| `not_recommended` | Exceeds the planning budget (expect swapping or very slow output), or its memory need cannot be estimated from the metadata |
| `unsupported` | Needs more memory than the computer has, cannot generate text (for example, an embedding model), or is an Ollama Cloud model |

Every assessment lists its reasons, limitations, unknown information, the hardware facts and model metadata it used, the memory estimate, and a confidence level (`high`, `medium` or `low`). Missing information never makes a result better: unknown capabilities, size or context keep a model out of `compatible`.

### How hardware affects the result

The memory a model needs is estimated as **weights + KV cache + runtime allowance**:

- **Weights:** the model size reported by Ollama, or, if that is missing, parameter count × approximate bits per weight for the quantization.
- **KV cache:** computed from the model's layers and attention heads for an 8,192-token planning context (capped at the model's maximum). This is a planning figure, not Ollama's actual runtime context, which is configurable and usually smaller than the trained maximum. If the architecture is not reported, a rough allowance is used and disclosed.
- **Runtime allowance:** the larger of 512 MiB or 10% of the weights.

The memory budget depends on the hardware:

- **Apple Silicon:** about 65% of unified memory, approximating how much macOS lets the GPU use. Unified memory is never treated as separate VRAM.
- **Dedicated GPU with known VRAM:** 90% of VRAM. Models that do not fit spill into system memory and are marked as partial GPU execution.
- **Integrated GPU without VRAM, no GPU, or unknown GPU:** CPU execution from system memory.
- **System memory** always keeps the larger of 4 GiB or 25% for the OS and other apps.

The current free-memory estimate is shown as advice only, because it changes from moment to moment. It never changes the classification.

### Ranking

Suitable models (`compatible` or `compatible_with_limitations`) are ranked by, in order: classification, tool support, GPU execution, coding specialization (inferred from the model name), confidence, memory headroom, then parameter count, then name. A larger model wins only when everything else is equal. Models are never recommended for being the largest or newest.

`coder models recommend` exits with 0 when it finds a suitable model, 3 when none is suitable, 1 when Ollama is unavailable and 2 for an invalid configuration. `coder doctor` shows the recommended model and the configured model's suitability as information or warnings; a missing or unsuitable optional model never makes doctor fail.

`coder models compatibility` and `coder models recommend` assess installed models only. The small catalog of downloadable models is used by `coder setup`.

## Project tools (structured tool calling)

When you start `coder` inside a project folder, the model can use a small set of **read-only** tools to inspect that project, but only if your model has been verified to make real structured tool calls.

### Built-in tools (all read-only)

| Tool | What it does |
|---|---|
| `list_files` | Lists one folder's entries (symlinks are not followed) |
| `read_file` | Reads a range of lines from a text file (up to 1 MiB; binary files refused) |
| `search_files` | Finds lines containing plain text (not a regex) |
| `get_project_structure` | Shows a depth-limited tree of the project |
| `get_file_metadata` | Size, type and modification time, without reading content |
| `get_project_info` | Project type, main project files and common file extensions |
| `get_git_status` | Branch and changed files, using `git status` read-only through the hardened Git runner (see [Git safety](#git-safety)) |
| `create_file` | Creates a new text file. Asks you first. Refuses if the file already exists |
| `write_file` | Replaces an existing text file. Asks you first and requires typing `approve`. Shows a diff |
| `edit_file` | Replaces one exact piece of text in an existing file. Asks you first and requires typing `approve`. Shows a diff |

`create_file`, `write_file`, `edit_file` and `run_project_command` go through the policy engine. Each approval covers that one call only. They cannot follow a symlink, leave the project folder, write a secret-looking path, create a folder, or delete a file. No tool can run a command of the model's choosing or use the network. (`get_git_status` runs only the fixed, read-only `git status` described in [Git safety](#git-safety).) `list_changesets` and `rollback_changeset` revert AI file changes without Git; rollback needs approval and refuses when a file no longer matches the AI result.

### How a tool call is handled

1. CODER AI sends the tool definitions to your local Ollama through `/api/chat`.
2. Only calls in the reply's structured `tool_calls` field are considered. **The reply's text is never parsed for tool calls.** JSON, code blocks, `<tool_call>` tags or instructions such as "run this command" in the text are only displayed. This is deliberate: text can't be reliably separated from code, quotes or examples, so treating it as a command would let any output trigger actions.
3. Each call goes through one central executor. Unknown tools and invalid or unexpected arguments are rejected before anything runs (the model cannot, for example, add a `permission` argument). The permission level is checked, the tool runs with a timeout, and its output is size-limited.
4. Results go back to the model as `tool` messages, and the conversation continues until the model answers in plain text or a limit is reached.

### Model capability gate

Tools are enabled only when the active model has **passed the structured tool-call test**. Hardware compatibility does not prove it, and neither does Ollama listing a `tools` capability.

| Status | Meaning | Tools |
|---|---|---|
| `verified` | A genuine, schema-valid structured call in **every** test prompt | Enabled |
| `text_only` | The model wrote a tool call as ordinary text (JSON, Markdown, `<tool_call>` tags) | Disabled |
| `not_observed` | No call, or calls in only some prompts, which is not reliable | Disabled |
| `failed` | A real error: Ollama unreachable, model missing, or an invalid structured call | Disabled |

A result applies only to the exact model build it was made for: same name, same Ollama digest and same test protocol. If a model is re-downloaded or changed, or the test protocol changes, it must be tested again. A setup record alone never enables tools. When the UI starts, it uses a current saved result, or runs the test if there is none. When tools are disabled, the UI says why, and ordinary chat works as before.

## Testing models for tool calling

Why it matters: autonomous coding needs the model to call tools through Ollama's structured interface, so CODER AI can validate each call before anything runs. A model that only *writes* tool calls as text cannot be used safely, because CODER AI never executes text.

```bash
coder models test-tools              # test the active model
coder models test-tools llama3.1:8b  # test one installed model
coder models test-tools --all        # test every installed, suitable local model
coder models test-tools --refresh    # test again even if a result is saved
coder models recommend --tools       # best installed model for project tools, or what to try
```

Each test sends three different harmless prompts to the local model through `/api/chat` with a test tool definition. Only a genuine `message.tool_calls` entry with the right tool name and valid arguments counts. Nothing the model returns is executed. Cloud models, embedding models and models the hardware cannot run are never tested. Models other than the active one are unloaded after testing to save memory. Results are saved in `tool-validation.json` next to the config file (model, digest, status, short reason, time, protocol and Ollama version) and reused until the model changes. Add `--json` for machine-readable output.

`coder models recommend --tools` ranks installed models with verified ones first, but never recommends a model the hardware cannot run. It exits with 0 when a verified model is installed and 3 when none is. If nothing is verified, it lists models that fit your hardware which you could download and test. Their tool calling is unknown until then; the list is not a promise that they will pass.

**Switching safely:** run `coder setup`, press `m` and pick a model. Setup shows its size and free storage, asks before downloading, verifies the model (including the tool-call test), and asks before activating it. It warns if the new model did not pass the tool-call test. Your current model stays installed, and CODER AI never deletes models.

*Live check (December 2026, Ollama 0.40.18, macOS Apple Silicon):* `qwen2.5-coder:7b` and `qwen2.5-coder:3b` both test `text_only` repeatably. Direct `POST /api/chat` with a `tools` array returns tool-call-shaped JSON only in `message.content`; **`message.tool_calls` is absent**, so CODER AI cannot enable project tools without parsing assistant text (which it refuses by design). The model template asks for `<tool_call>…</tool_call>` wrappers; these builds often emit bare JSON instead, and the local Ollama server does not promote that text to `tool_calls` for these models. Use `coder models test-tools` on your machine; models such as `llama3.1` are commonly verified when installed. See [MANUAL_VERIFICATION_PLAN.md](docs/MANUAL_VERIFICATION_PLAN.md) §17.

### Permission levels

| Level | Behaviour |
|---|---|
| `read_only` | Runs automatically, inside the project folder only |
| `write_requires_approval` | Needs your explicit approval (no such tools yet) |
| `command_requires_approval` | Needs your explicit approval (no such tools yet) |
| `external_requires_approval` | Needs your explicit approval (no such tools yet) |

The approval dialog shows the tool, permission level, action, target, arguments and expected impact. **Reject** is selected by default, so Enter or Esc rejects. Approving takes a deliberate Tab or click. Destructive actions also require typing `approve` before the Approve button is enabled. Where no person can answer, every protected action is rejected. Permission levels are set in code; the model cannot change them.

### Workspace boundary

- The project folder is the folder `coder` is started in. Your home folder and the filesystem root are refused as too broad.
- Paths must be relative to the project. Absolute paths, `~` and `..` escapes are rejected, and every path is fully resolved (including symlinks) before it is checked.
- Symlinks pointing outside the project are refused. Folder walks never follow symlinks.
- Dependency and tool folders (`.git`, `node_modules`, `.venv*`, `__pycache__`, `dist`, `build` and similar) are skipped.
- Likely secrets are never read or searched: `.env*`, private keys (`*.pem`, `*.key`, `id_rsa*`, ...), `.netrc`, `.npmrc`, `.pypirc`, `credentials*`, `secrets*`, Terraform state, and anything inside `.git`, `.ssh`, `.aws`, `.gnupg`, `.kube` or `.docker`.
- `get_git_status` runs git only through the hardened Git runner described below.

### Git safety

CODER AI runs exactly one Git operation: a read-only `git status`. It is used by the `get_git_status` tool and by the automatic project scan when CODER AI starts. A repository's own configuration is **untrusted**, because it can name programs for Git to run. Without precautions, simply starting CODER AI inside a malicious repository could run such a program. `src/coder_ai/tools/safe_git.py` therefore applies these rules:

- **The repository is found without running Git.** CODER AI looks for a `.git` folder or `.git` file in the project folder and its parents, stopping at a filesystem boundary. A folder that merely looks like a bare repository is not used. A `.git` symlink, a malformed `.git` file, or a repository owned by another user is refused.
- **Repository configuration is checked without running Git.** The files `config` and `config.worktree` are read by a strict parser. Repositories that use `[filter …]` (clean, smudge or process filter programs), `[include]` or `[includeIf …]` are **refused**. Any configuration the parser cannot read is refused as well.
- **Other known settings that could make `git status` run a program are switched off** on every call:
  - **Configuration overrides:** `core.fsmonitor=false`, `core.hooksPath` set to the null device (so no hook can be found), `core.pager=cat`, `submodule.recurse=false`, `protocol.allow=never`. (`color.ui=false` is also set, only to keep the output plain; it is not a security setting.)
  - **Command options:** `--no-optional-locks`, `--ignore-submodules=all`.
  - **Explicit work tree:** the repository is passed through `GIT_DIR` and `GIT_WORK_TREE`, so `core.worktree` cannot redirect Git elsewhere.
- **Minimal environment.** Git gets a fixed set of variables and nothing inherited, so no `GIT_CONFIG_*`, `GIT_DIR`, `GIT_EXTERNAL_DIFF`, `GIT_TRACE` and so on. It also gets a throwaway home folder, and system and global Git configuration are disabled (`GIT_CONFIG_NOSYSTEM`, `GIT_CONFIG_GLOBAL`).
- **Bounded process.** Git runs without a shell, in its own process group, with a 10-second deadline and a 4 MiB output limit. The whole process group is killed afterwards, and a call returns at most about 2 seconds after the deadline, even if a detached child keeps the output open.
- **What happens when a repository is refused or Git fails:** Git is not run (or is stopped). The tool returns an error that names the reason, never configuration values or paths outside the project. The project scan records "Git status unavailable: …" and everything else keeps working.

Consequences you may notice:
- Your personal and system Git settings (for example a global ignore file or `core.autocrlf`) are not applied, so the reported status can differ slightly from your own `git status`.
- Repositories that define filters locally (for example Git LFS installed with `--local`) show no Git status in CODER AI.
- Changes inside submodules are not reported.

The regression tests for these rules are in `tests/test_git_security.py` (see [Development](#development)).

### Limits per assistant turn

- At most 10 tool calls; every attempt counts, including rejected ones.
- The turn stops after 3 failed calls in a row.
- Repeating an identical call is refused and counts as a failure.
- Each tool has a timeout (10–20 seconds) and an output limit (20,000–60,000 characters).
- Press **Esc** to stop the turn after the current step.

## Project and conversation context

CODER AI gives the model useful knowledge of your project and of the conversation so far, without sending the whole project. This works with every model, including models whose project tools are disabled (such as `qwen2.5-coder:7b`): CODER AI gathers the context itself and the model only reads it. All of this happens on your machine.

### How a project is discovered

The project is the folder you start `coder` in, with the same boundary as the project tools: your home folder and the filesystem root are refused (chat still works, with memory that is not saved). CODER AI walks the folder read-only and records, for each file, its size, modification time, category (source, test, docs, config, manifest), language, a content hash, the names it defines (functions, classes, routes, hooks) and a one-line summary. It does not keep copies of your files.

From that index and the manifests it detects:

- Project type: Python, JavaScript/TypeScript, Node.js, React, Next.js, PHP, Laravel, WordPress sites, plugins and themes, Rust, Go, Java/Kotlin, Ruby/Rails, C/C++ and Docker. Anything else gets a generic description based on its files.
- Languages, declared dependencies and frameworks, entry points and scripts, route files, source, test, docs and config locations, the README description, and the git branch and number of changed files (only if git is available).

Every fact is labelled: **found** in a named file, or **inferred** from file names and counts. Anything that could not be determined is listed as unknown. Run `coder context` or type `/project` to see it.

### What is skipped

- Anything listed in `.gitignore` files (root and nested; the common pattern syntax including `!`, `**` and trailing `/`).
- Dependency, build and tool folders: `.git`, `node_modules`, `vendor`, `.venv*`, `dist`, `build`, `.next`, `coverage`, WordPress core (`wp-admin`, `wp-includes`), `wp-content/uploads` and similar.
- Likely secrets, which are never read or indexed: the workspace patterns above plus `wp-config.php`, `auth.json`, `.pgpass`, `.my.cnf` and `*.ppk`.
- Symlinks (never followed) and binary files (images, archives, databases, model weights, or any file containing NUL bytes).

Scans are bounded: at most 5,000 files, 12 folder levels, 256 KiB read per file, 16 MiB read in total and 20 seconds. If a limit is reached, the index is marked **partial** and the limit is named.

### Freshness and refresh

The index is saved and reused. A refresh re-reads only new or changed files (by size and modification time) and reports added, modified, deleted and renamed files (renames are detected by content hash). CODER AI refreshes automatically when the index is more than 5 minutes old, or when a file it quotes has changed since the last scan; at startup it rescans only if the saved index is missing or older than 5 minutes. File excerpts are always read from disk at request time, so quoted code is current. Use `/refresh` or `coder context refresh` to rescan now; `--full` re-reads everything.

### What each request contains

For every message, CODER AI builds the request in this order of priority:

1. Your message. It is never cut or dropped; if it alone does not fit, it is not sent and you are told why.
2. The active task, approved requirements, decisions and open items.
3. Recent messages of this conversation, newest first.
4. The project overview.
5. Excerpts of the most relevant files (about one per 1,300 tokens of context), centred on the lines that match your request, with line numbers and secret-looking values replaced by `[REDACTED]`.
6. Recent tool results, when tools are in use.

Relevant files are chosen deterministically, without embeddings: words from your message (and, for short follow-ups, the previous one) are matched against file names, folders, defined names and summaries, with rare words weighted more. Files named in your message and files used earlier in the conversation rank higher. `coder context find "..."` shows the ranking and the reasons. When something does not fit, the terminal says so; `/context` shows exactly what the last request contained.

### Context window and budget

CODER AI asks Ollama (`/api/ps`) for the context size it is actually running the model with. Until the model is loaded, that number is unknown, so a conservative 4,096 tokens is assumed and labelled as assumed. The model's trained maximum is never used as the budget, and CODER AI never changes Ollama's context setting. (Historical observation, November 2026: the development machine's Ollama ran `qwen2.5-coder:7b` with 4,096 tokens. Your Ollama version and settings decide your window; `/context` shows the value in use.) `[context] max_tokens` can only lower a reported window; if Ollama reports nothing, it is used as is, so set it no higher than Ollama's own setting. 1,024 tokens (at most a quarter of the window) are kept free for the answer, and tool turns also keep room for tool definitions and results. Token counts are estimated at three characters per token, which overestimates on purpose.

### Conversation memory

Conversations are saved per project as structured records: messages, the active task, requirements, decisions, open items, involved files and tool result summaries. When you open CODER AI in the same folder again, the last conversation continues. The first message becomes the active task unless you set one.

| Command | What it does |
|---|---|
| `/help` | List the commands |
| `/project` | Show the project context |
| `/refresh` | Rescan the project |
| `/session` | Show the conversation's task, notes, files and where it is saved |
| `/context` | Show what the last request included and what did not fit |
| `/new` | Start a new conversation; the old one stays saved |
| `/clear` | Erase the current conversation's messages and notes |
| `/task TEXT` | Set the active task |
| `/require TEXT`, `/decide TEXT`, `/todo TEXT` | Record a requirement, decision or open item |
| `/done N` | Remove open item N |

Only these commands are intercepted; other text starting with `/` is sent to the model. Each conversation keeps its latest 200 messages. A status line under the model status shows the project, whether its context is complete and fresh, how many messages the conversation has and whether it is saved, and how much of the window the last request used.

### Storage and privacy

Context is stored in the CODER AI data folder, never in your project:

| Platform | Folder |
|---|---|
| macOS | `~/Library/Application Support/coder-ai/context/` |
| Linux | `~/.local/share/coder-ai/context/` |
| Windows | `%LOCALAPPDATA%\coder-ai\context\` |

Each project has its own folder, named by a hash of its path, holding the index and its conversations; another project's data is never used. Folders are created owner-only (`0700`) and files are written atomically. Corrupted or unreadable files are reported and ignored, never fatal. Secret-looking values (API keys, tokens, private keys, passwords in assignments and URLs) are redacted before anything is saved. If saving fails, the status line says "not saved" and memory lasts only until you quit. `coder context clear` deletes a project's index; `--sessions` also deletes its conversations (with confirmation); `--all-projects` deletes everything. None of these touch your project files. Nothing is sent anywhere except to your Ollama server.

## Planning and task tracking

CODER AI can turn a development request into a structured plan, using the local Ollama model and the project context described above. This works with every model, including ones whose project tools are disabled. **Planning only plans:** it never creates, edits or deletes files, runs commands or tests, installs packages, touches Git or switches models. Planning requests are sent without tool definitions, even when the model's tool calling is verified.

### How a plan is made

1. **Request analysis.** Your request is sent with the project overview, the most relevant file excerpts, the active task, notes, decisions and recent messages, fitted to the model's context window. The model is asked for one JSON object (Ollama's structured output, temperature 0) describing the goal, expected outcome, scope, requirements, constraints, assumptions, risks, questions, verification strategy and 2 to 8 small tasks.
2. **Strict checking.** CODER AI parses the reply and rejects unknown fields (so the model cannot mark anything approved or done), invalid values, duplicate IDs, missing dependencies and cycles. Long text is shortened and secret-looking values redacted. A rejected reply is sent back once with the problems; if the second reply is also unusable, or Ollama cannot be reached, or the request does not fit the window, the plan keeps your request and records the failure (`plan retry` tries again). Esc in the terminal cancels planning and discards the reply.
3. **Files.** Paths the model names are checked against the project folder rules, without opening them: inside the project and in the index ("in the project"), existing but not indexed, or a proposed new file. Paths outside the project and secret-looking files are dropped and reported.
4. **Clarification.** Questions the model marks as blocking must be answered (`plan answer N TEXT`) before the plan can be approved. After the last blocking answer, the request is planned again with your answers.
5. **Validation.** Every task needs an ID (T1, T2, ...), a title, description, objective, acceptance criteria and a verification step. Dependencies must exist and must not loop; duplicate tasks and impossible states are errors. Unconfirmed model assumptions, large tasks and risks are warnings. `plan validate` shows the result; a plan with errors cannot be approved.
6. **Your review.** The plan stays a **draft** until you approve it (`plan approve`, which asks for confirmation; off a terminal it needs `--yes`). Showing a plan is never approval. You can reject it, request changes (`plan replan TEXT`), add requirements (`plan require TEXT`), remove draft tasks (`plan remove ID`) and change priorities (`plan priority ID LEVEL`).

Every fact in a plan is labelled by where it came from: **from you**, a **project fact** found by CODER AI's scan, a **model proposal, not confirmed**, or **unknown**.

### Tasks and progress

| Status | Meaning |
|---|---|
| `pending` | Waiting for its dependencies |
| `ready` | Every dependency is completed |
| `in_progress` | You started it (one task at a time) |
| `blocked` | You blocked it with a reason, or a dependency was cancelled |
| `completed` | You marked it done (final) |
| `failed` | You marked it failed with a reason; `reopen` makes it ready again |
| `cancelled` | Cancelled by you or by a revision (final, kept as history) |

Only you change most task states (`plan task start|done|fail|…`), and only after the plan is approved. After `plan run`, CODER AI runs allowlisted verification commands from the task's verification step; when they pass, the task is marked completed automatically (`verified_by_coder_ai` in JSON). `plan task done --override-verification` marks done without a pass (recorded in the audit journal). Starting or finishing a task whose dependencies are not completed is refused. The plan is completed once every task is completed or cancelled. `plan next` shows the next ready task in dependency order (then priority); `plan status` reports the request, task counts, order, tasks that do not depend on each other, assumptions, open questions, the verification strategy and the next task. In the terminal, a line under the context status shows the active plan, its state, progress and next task.

### Replanning

`plan replan TEXT` sends the current plan and your change to the model. Completed and in-progress tasks are kept exactly as they are (model changes to them are ignored and reported), open tasks the model leaves out are cancelled rather than deleted, and new tasks get IDs that were never used. Your requirements, answers and earlier changes are always kept and sent again. If the revision adds, removes or changes tasks of an approved plan, the plan returns to draft and needs your approval again; CODER AI lists what changed. A failed revision leaves the plan unchanged.

### Plan storage

Plans are saved in the project's private context folder (see [Storage and privacy](#storage-and-privacy)), under `plans/`, separately from conversations, with the same owner-only permissions, atomic writes and handling of corrupted files. Each plan keeps its history: creation, answers, approvals, revisions and task changes. The active plan is resumed when you restart. `coder plan list` lists saved plans, `coder plan use ID` switches, `coder plan export` prints JSON and `coder plan clear` deletes this project's plans (with confirmation). In a folder CODER AI refuses (such as your home folder), plans last only until you quit.

## Contributing and project continuity

Everything a contributor (human or AI coding agent) needs is in this repository. No private conversation history is required.

**Reading order for new contributors:**

1. This README: what exists today and how to run it.
2. [docs/PROJECT_VISION.md](docs/PROJECT_VISION.md): what CODER AI is for and the rules that never change.
3. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): implementation status (implemented, partial or planned), target architecture and known risks.
4. [docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md): accepted decisions and pending ones.
5. [docs/ROADMAP.md](docs/ROADMAP.md): the next phase and the order of work.

**Rules that cannot be bypassed** (details in the vision's [non-negotiable safety constraints](docs/PROJECT_VISION.md#non-negotiable-safety-constraints)):

- model text is never executed;
- no autonomous Git commits or pushes;
- no external data transfer or paid usage without consent;
- no credential extraction;
- no deletion of user-installed models;
- security tests are never weakened to make code pass.

**Working on the project:**

- **Implement only the current roadmap phase.** Planned features stay unbuilt until their phase. Never implement an option of a decision marked **PENDING USER APPROVAL**.
- **Propose changes through decision records.** To change the architecture, the roadmap order or an accepted decision, add a pending decision (`D-…`) or a new ADR to [docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md) and wait for the project owner's approval. Accepted ADRs are superseded by new records, never edited away.
- **Preserve existing work.** Never delete, overwrite, stash, reset or clean someone else's uncommitted or untracked work. Never rewrite Git history. Commits and pushes happen only when the owner asks for them.
- **Keep the suite green.** Every change keeps the full test suite passing (see [Development](#development)).

## Development

### Test environment

| Requirement | Needed? | Notes |
|---|---|---|
| Python | **Required:** 3.11 or newer (`requires-python` in `pyproject.toml`) | Verified with **3.12.16** on macOS (Apple Silicon). 3.11 and 3.13 are allowed but have not been verified. |
| Project and test dependencies | **Required** | Installed from `pyproject.toml` (the `dev` extra adds pytest). Needs network access to PyPI once, during installation. |
| git | Optional | Needed by the Git security tests and one real-repository test. Without git they are **skipped**, not failed. |
| POSIX system (macOS, Linux) | Optional | The process-group tests are skipped on Windows. Windows has not been tested. |
| Ollama, models, network, API keys, paid AI services | **Not needed** | The tests replace every Ollama call with fakes and keep their data in temporary folders. No environment variables are needed. |

Set up a fresh environment from the repository root:

```bash
python3.12 -m venv .venv                               # any Python 3.11 or newer; plain python3 may be older
source .venv/bin/activate                              # Windows: .venv\Scripts\activate
python --version                                       # must report 3.11 or newer
python -m pip install -e ".[dev]"                      # latest versions allowed by pyproject.toml
# or, to install the exact package versions the suite was verified with:
python -m pip install -e ".[dev]" -c constraints.txt
```

Then run the tests:

```bash
python -m pytest                          # or:
python -m unittest discover -s tests -v
```

`constraints.txt` pins the exact versions of the installed packages (the project's dependencies and their dependencies) with which the full suite was last verified, on macOS. It does not pin the build backend from `[build-system]` (setuptools) or packages that are installed only on other platforms (for example pytest's `colorama` on Windows). `pyproject.toml` remains the place where dependencies are declared. Use the constraints file when a newer release of a dependency might have changed behaviour.

**What was verified (2026-12-10):**
- These steps were followed in a fresh copy of the repository with a new virtual environment (Python 3.12.16, pip 26.2.2), both with and without `constraints.txt`.
- The tests ran with an empty home folder, only the system `PATH`, and Ollama pointed at an unreachable address.
- Result: 474 tests passed (979 subtests), with nothing written to the home folder.
- With git removed from `PATH`, the git-dependent tests were skipped and the rest passed.

The Git security regression tests run only in temporary folders, with harmless marker scripts. For each attack, a control step shows that plain git runs the marker, and the test then checks that CODER AI does not. They need git and a POSIX system and are skipped otherwise. To run only them:

```bash
PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider tests/test_git_security.py
```

## Project structure

```
coder.py                           Launcher for running from a source checkout
constraints.txt                    Exact dependency versions the test suite was verified with (optional)
src/coder_ai/
├── cli.py                         coder / coder-ai command-line entry point
├── ui/app.py                      Textual terminal application (CoderApp)
├── providers/                     Provider-neutral interface (Ollama is the first adapter)
│   ├── base.py                    ChatProvider contract, capabilities, normalized errors
│   ├── models.py                  Model identity, descriptors and capability profiles (ADR-020)
│   ├── ollama.py                  Ollama adapter: wire formats, tool calls, error mapping
│   ├── registry.py                Provider descriptions and selection from settings (no network access)
│   └── credentials.py             Provider API keys in the OS credential store only
├── model_registry.py              Model discovery, eligibility and the remote-model guard (Core)
├── core/ollama_client.py          Low-level client for the Ollama HTTP API
├── config/settings.py             Settings, config file (secrets rejected) and platform directories
├── config/editor.py               Validated, atomic config file changes (model, provider)
├── hardware/                      Read-only hardware detection
│   ├── detector.py                Builds the profile; storage and runtime info
│   ├── models.py                  Typed profile data structures
│   ├── probe.py                   Guarded command, file and registry access
│   ├── report.py                  Text formatting
│   └── platforms/                 macos.py, linux.py, windows.py
├── compatibility/                 Hardware-based model assessment and recommendation
│   ├── memory.py                  Memory need and budget estimates
│   ├── assess.py                  Classification rules
│   ├── recommend.py               Ranking and recommendation
│   ├── schema.py                  Typed assessment structures
│   └── report.py                  Text formatting
├── context/                       Project context and conversation memory
│   ├── scanner.py, ignore.py      Read-only incremental scan and .gitignore matching
│   ├── files.py, project.py       File summaries and excerpts; project detection
│   ├── index.py, schema.py        Saved index and typed records
│   ├── retrieval.py               Deterministic file ranking
│   ├── limits.py, builder.py      Context window, budget and prompt assembly
│   ├── memory.py, store.py        Sessions and private local storage
│   ├── privacy.py                 Secret redaction
│   ├── manager.py                 Ties it together for the UI and CLI
│   └── report.py                  Text formatting
├── agent/                         Planning and task tracking (nothing is executed)
│   ├── schema.py                  Typed, immutable plans and tasks
│   ├── planner.py, decomposer.py  Model request and strict reply checking
│   ├── dependencies.py            Dependency graph, cycles and execution order
│   ├── validator.py, progress.py  Plan validation and task state transitions
│   ├── replanner.py               Revisions that keep finished work
│   ├── persistence.py             Private plan storage
│   ├── orchestrator.py            Ties it together for the UI and CLI
│   └── report.py                  Text and JSON reports
├── tools/                         Structured tool calling
│   ├── schema.py, registry.py     Tool definitions, validation and registration
│   ├── executor.py                Central execution, approvals and limits
│   ├── permissions.py             Permission levels and approval requests
│   ├── session.py                 Tool-call loop through the provider (structured calls only)
│   ├── capability.py              Capability gate
│   ├── validation.py              Structured tool-call test (protocol 2)
│   ├── validation_store.py        Saved results per provider and model build (schema version 2)
│   ├── readiness.py               Hardware fit plus tool-test results per model
│   ├── workspace.py               Project boundary, ignored and sensitive files
│   ├── safe_git.py                Hardened, bounded read-only Git runner (untrusted repositories)
│   ├── commit.py                  Publish step that a timeout can close before a file is replaced
│   └── builtin/                   Read-only tools, plus create_file, write_file and edit_file
├── models/                        Ollama detection and read-only model inventory
│   ├── ollama.py                  CLI and service/API detection
│   ├── discovery.py               /api/tags and /api/show parsing
│   ├── inventory.py               Builds the inventory from settings
│   ├── catalog.py                 Small list of known downloadable coding models
│   ├── schema.py                  Typed status and model structures
│   └── report.py                  Text formatting
└── setup/                         doctor and guided setup
    ├── wizard.py                  Setup steps, prompts and activation
    ├── download.py                Consented download through Ollama
    ├── verify.py                  Discovery, metadata, inference and tool checks
    └── state.py                   Last successful setup record
tests/                             unittest/pytest test suite
```

## Platform support

| Platform | Status |
|---|---|
| macOS (Apple Silicon) | Tested |
| macOS (Intel) | Expected to work; not yet tested |
| Linux | Expected to work; not yet tested. Clipboard needs `wl-copy`, `xclip` or `xsel`, or falls back to the terminal |
| Windows | Expected to work; not yet tested. Clipboard uses `clip` |

Secure credential storage (`coder provider key`): the code paths are covered by automated tests that replace the OS store with an in-memory fake. It was also verified against the real macOS Keychain on macOS 27.2.1 with Python 3.12.16 and keyring 25.7.0. Because no implemented provider uses a key yet, the check used a temporary test-only provider and one temporary Keychain item, which was deleted afterwards. These passed:

- the store is found and reported as available;
- a missing key is reported as missing;
- saving, reading back, replacing and deleting a key;
- the environment variable is used only when no key is stored, and a stored key wins over it;
- `coder provider key status`, `key set --stdin`, `provider list` and `key remove --yes`;
- the key value never appeared in output, errors, logs or files.

That store errors (locked, access denied) block the environment-variable fallback, how macOS error numbers are classified, and how a failed key replacement restores the previous key were checked only with simulated errors, not real macOS failures. A locked Keychain and denying access in the macOS prompt were not tested. Windows Credential Manager and Linux Secret Service have not been tested on real systems.

## Known limitations

- Conversation history is kept per project and sent with each request, but only the newest messages that fit the context window are included (older ones are dropped, not summarized), and each conversation keeps at most 200 messages. In a refused folder (your home folder or the filesystem root) history is kept in memory only and lost when you quit. See [Conversation memory](#conversation-memory).
- Only plain chat answers in the terminal UI stream. Answers with project tools, planning (`/plan`, `coder plan`) and all CLI commands still arrive all at once.
- Streaming was checked against a real Ollama server only on macOS with Ollama 0.40.18 and `qwen2.5-coder:7b`, with the terminal UI driven by Textual's headless test driver rather than watched in a terminal window. There, stopping an answer closed the connection and Ollama stopped generating within about 0.1 seconds. Other operating systems, Ollama versions and models have not been tested.
- An error that Ollama reports in the middle of a streamed answer has not been triggered on a real server; its handling is covered by automated tests only.
- When an Ollama request fails over HTTP (for example, a model that is not installed), the message shows the generic HTTP error rather than Ollama's own wording. Non-streaming requests behave the same way.
- Replacing a stored API key is not atomic. On macOS the `keyring` package deletes the old entry before adding the new one. CODER AI reads every saved key back, and if saving or reading back fails it puts the previous key back (or removes an unverified new entry) and says which happened. If CODER AI is killed or crashes in the middle of saving, or putting the old key back also fails, the old key can still be lost and must be saved again; the error says so in the second case.
- On macOS, a locked Keychain that cannot show a prompt (error −25308) and a denied or cancelled prompt (−128) are reported as "locked", for reading, saving and deleting. An authentication failure (−25293) has several possible causes, so it stays a general credential-store error. Messages include the macOS error number, never the key. In every one of these cases the environment variable is not used. This classification is checked with simulated errors only; a real locked Keychain or denial has not been tested.
- External supervisors are not implemented yet; the status line always shows "External Supervisor: Not configured".
- When no native clipboard tool is found, copying relies on the terminal's OSC 52 support, which some terminals block.
- Tested only with Textual 8.2.8 and Python 3.12.

### Hardware detection limitations

- Only Apple Silicon macOS has been tested on real hardware. Intel macOS, Linux and Windows detection is tested only against simulated system output.
- macOS "available memory" is an estimate (free + inactive + speculative pages) and will not exactly match Activity Monitor.
- macOS GPU type for non-Apple GPUs is inferred from the bus (built-in vs PCIe); dedicated VRAM is reported only for PCIe GPUs.
- Linux: VRAM is reported for NVIDIA GPUs (via `nvidia-smi`) and AMD GPUs (via the `amdgpu` driver). Intel GPUs and others have unknown VRAM. GPU models other than NVIDIA need `lspci`. The physical core count is unknown on CPUs whose `/proc/cpuinfo` lacks core IDs (common on ARM). Whether Python runs under emulation is not detected.
- Windows: GPU type is marked unknown except for NVIDIA. Adapter memory comes from the driver's registry entry; for integrated GPUs it is a small reserved amount, not usable shared memory. Core counts need PowerShell.
- Ollama may be configured with a different `OLLAMA_MODELS` in its own service environment than in your shell; the profile reflects your shell.

### Ollama and model discovery limitations

- Tested against Ollama 0.40.18 on macOS. Older versions may omit fields such as capabilities, which are then shown as unknown.
- "Max context" is the model's trained maximum reported by Ollama, not the context size Ollama uses at runtime.
- Models are inspected one at a time (up to 10 seconds each), so very large inventories on slow servers can take a while.
- Cloud models are identified by Ollama's `remote_*` fields or, failing that, by a `-cloud`/`:cloud` name suffix. Refusing a remote model for chat (`coder`, `/model`, `coder models use`) relies on the `remote_*` fields only, never on the name.
- The model registry, `coder models list/show/use` and `/model` were checked against a real Ollama server (macOS, Ollama 0.40.18, `qwen2.5-coder:7b`), but not live-tested: actual multi-model switching (only one local model was installed), real cloud-model refusal (covered by tests with recorded metadata), and an interactive check in a real terminal window.
- Ollama running in a container or as another user is reported as running but with no CLI found.

### Compatibility estimation caveats

- Recommendations are conservative planning estimates. They do not guarantee that a model loads, how fast it runs or how well it codes.
- The 65% unified-memory share, the OS reserve, the 8,192-token planning context and the bits-per-weight table are approximations chosen to be cautious.
- Coding specialization is inferred from the model name, and tool support relies entirely on what Ollama reports.
- Whether Ollama can actually use a particular non-NVIDIA discrete GPU (for example, through ROCm) is not checked.
- The setup catalog lists only the Qwen2.5-Coder family. Its download sizes and architecture figures are approximate, so catalog models are never rated above `compatible_with_limitations` until they are installed and re-rated with Ollama's real metadata.

### Guided setup limitations

- Downloads are tested with simulated Ollama responses only; no real download was performed during development.
- The tool-calling check (three harmless prompts, shared with `coder models test-tools`) does not block activation, but a model that does not pass it keeps project tools disabled. For example, `qwen2.5-coder:7b` with Ollama 0.40.18 wrote its tool calls as plain text.
- Downloads are only offered for a local Ollama endpoint. For a remote Ollama server, pull the model on that server.
- Setup uses plain terminal prompts rather than the Textual interface.

### Tool-calling limitations

- File tools can create a text file or replace text in one. They cannot create a folder or delete a file except through `rollback_changeset` reverting an AI create. A command of the model's choosing is still not available.
- Tools are enabled only for models that pass the structured tool-call test. With the default model (`qwen2.5-coder:7b`) and Ollama 0.40.18 they were disabled when last tested (2026-11-27).
- The tool-call test uses three short prompts. Passing it shows the model can use Ollama's structured interface; it does not guarantee good tool use in longer tasks.
- Candidate download models in the catalog have not been tested by CODER AI; whether they pass depends on the model and your Ollama version.
- The tools themselves (`list_files`, `search_files`) skip a fixed list of folders and do not read `.gitignore`; the project context scan does.
- When a tool times out, CODER AI stops waiting, but the executor cannot forcibly stop the tool's handler. A file write publishes only if the time limit has not already closed that step, so a late publish does not replace the file. A publish that has already started is allowed to finish. `get_git_status` additionally has its own hard deadline: the Git process group is killed after 10 seconds (see [Git safety](#git-safety)).
- Sensitive-file detection uses name patterns. A secret stored under an ordinary file name can still be read if it is inside the project.

### Context limitations

- Retrieval is keyword-based: it matches names, defined symbols and summaries, not meaning. A question that uses none of the code's words may get no file excerpts, and the model then only sees the project overview.
- Symbols are found with simple per-language line patterns, not a parser, so some definitions are missed.
- Token counts are estimates (three characters per token), not the model's tokenizer.
- Until the model is loaded, the runtime context window is unknown and 4,096 tokens is assumed.
- Older messages are dropped when the window is full; they are not summarized.
- The active task, requirements and decisions are recorded only when you set them (or from your first message); CODER AI does not extract them from the conversation.
- Secret redaction uses patterns. A secret in an unusual format inside an ordinary file can still reach the local model, though never another service.
- Project identity is the folder path: moving a project starts a fresh context.
- Answers come from the local model, which can still misread the context it is given.

### Planning limitations

- Plans come from the local model. CODER AI checks their structure, not whether the approach is right; a 7B model can propose vague, redundant or mistaken tasks and may ask questions the project context already answers.
- Planning a request takes one model call (two if the first reply is rejected); as a historical observation (November 2026, `qwen2.5-coder:7b` on a 16 GB M2 Pro with Ollama 0.40.18), each call took 40 to 50 seconds. Timing depends on your hardware, model and Ollama version. Cancelling discards the reply, but Ollama finishes generating it in the background.
- With a 4,096-token window, the plan reply is limited to about 1,500 tokens, so plans are kept to a few short tasks.
- Contradictory requirements are not detected automatically; duplicate tasks are detected only by identical titles or objectives.
- Revisions compare tasks by ID and content, so a reworded task counts as changed and an approved plan returns to draft.
- Tasks are tracked, not carried out. Executing approved tasks is planned for a later phase.

## Privacy

By default, CODER AI talks only to the Ollama server on your own machine. If you point it at another host, `coder doctor` warns you that prompts will travel over the network, and that includes the project context and conversation memory added to each request. Project context and conversations are stored only in the local data folder described in [Storage and privacy](#storage-and-privacy).

Planned premium integrations (such as the official Claude Code CLI) will send project data only after your explicit consent, will use your own login, and will never start paid API usage automatically. See [ADR-012 to ADR-015](docs/ARCHITECTURE_DECISIONS.md#index).

Git status is read through a hardened runner designed not to run programs named in a repository's configuration (known limits are listed in [Architecture: Git trust boundary](docs/ARCHITECTURE.md#git-trust-boundary)), and it does not inherit your Git environment or configuration. Repositories it cannot trust get no Git status (see [Git safety](#git-safety) and [Architecture R-05](docs/ARCHITECTURE.md#known-architectural-risks-and-findings)).

File names, project files and model replies are untrusted, so CODER AI removes terminal control characters (such as ESC, BEL and C1 codes) before showing text in the CLI or the terminal UI. Escape sequences therefore cannot clear your screen, change the window title or write to your clipboard; their printable remainder stays visible, and line breaks and tabs are kept. JSON output keeps the exact values, with control characters escaped as `\u00XX`. Unicode direction and invisible characters are not removed. Streamed answers are cleaned piece by piece, which also removes sequences split across pieces. Regression tests: `tests/test_terminal_output.py` and, for streamed text, `tests/test_streaming.py` ([Architecture R-14](docs/ARCHITECTURE.md#known-architectural-risks-and-findings)).

## License

[MIT](LICENSE)
