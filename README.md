# CODER AI

**A local-first AI coding terminal powered by Ollama.**

CODER AI is an interactive terminal application, built with [Textual](https://textual.textualize.io/), that pairs you with a coding model running on your own machine through [Ollama](https://ollama.com/). [Qwen2.5-Coder](https://ollama.com/library/qwen2.5-coder) is the recommended default model. By default your code and prompts never leave your computer.

> **Status: early development (0.1.0.dev0).** CODER AI is not yet published on PyPI or Homebrew. Install it from source as described below.

## Features

### Implemented

- Interactive Textual terminal UI with a scrolling conversation view
- Chat with a local Ollama model (default `qwen2.5-coder:7b`)
- Non-blocking requests, so the UI stays responsive while the model thinks
- Copy the last answer or the whole conversation to the clipboard
- `coder` and `coder-ai` commands, plus `--version` and `--help`
- `coder doctor`: checks Python, configuration, Ollama connectivity and installed models
- `coder setup`: creates the config and log directories and checks your environment
- `coder hardware`: read-only profile of OS, CPU, memory, GPU and model storage, with `--json` output
- Configurable Ollama host and model, stored outside the repository

### Planned

- Model recommendations based on the detected hardware
- Model selector and live provider status in the UI
- Conversation context across turns and streaming responses
- Guided first-run setup, including model installation with your permission
- Project-aware agents: inspection, planning, coding, testing and review
- Safety layer: project-only file access, approval before writes, deletions and risky commands
- Optional external providers through explicit configuration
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

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

This installs the `coder` and `coder-ai` commands into the virtual environment.

## Usage

```bash
coder setup      # create config and log directories, then check the environment
coder doctor     # diagnose Python, config, Ollama connectivity and models
coder hardware   # show this computer's hardware profile (add --json for JSON)
coder            # open the interactive terminal (coder-ai does the same)
coder --version
coder --help
```

In the terminal, type a request and press **Enter**. Press **Ctrl+Q** to exit.

Without installing, you can also run `python coder.py` or `PYTHONPATH=src python -m coder_ai` from the repository root, as long as the dependencies are installed.

## Ollama setup

1. Install Ollama from <https://ollama.com/download> (on macOS, `brew install ollama` also works).
2. Start it: open the Ollama app, or run `ollama serve`.
3. Pull a model: `ollama pull qwen2.5-coder:7b`.
4. Run `coder doctor` to confirm that CODER AI can reach Ollama and find the model.

CODER AI never downloads models by itself.

## Configuration

`coder setup` creates a commented configuration file in your platform's standard location:

| Platform | Config file | Logs directory |
|---|---|---|
| macOS | `~/Library/Application Support/coder-ai/config.toml` | `~/Library/Logs/coder-ai/` |
| Linux | `~/.config/coder-ai/config.toml` | `~/.local/state/coder-ai/log/` |
| Windows | `%LOCALAPPDATA%\coder-ai\config.toml` | `%LOCALAPPDATA%\coder-ai\Logs\` |

```toml
[ollama]
# host = "http://localhost:11434"
# model = "qwen2.5-coder:7b"
```

Settings are applied in this order, later ones winning:

1. Built-in defaults (`http://localhost:11434`, `qwen2.5-coder:7b`)
2. The `OLLAMA_HOST` environment variable
3. The config file
4. The `CODER_AI_OLLAMA_HOST` and `CODER_AI_MODEL` environment variables

Hosts can be written as `host`, `host:port` or a full URL. `coder setup` never overwrites an existing config file. Do not store API keys or other secrets in the config file.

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

## Development

```bash
python -m pytest                          # or:
python -m unittest discover -s tests -v
```

The tests mock Ollama and do not need network access or any external account.

## Project structure

```
coder.py                           Launcher for running from a source checkout
src/coder_ai/
├── cli.py                         coder / coder-ai command-line entry point
├── ui/app.py                      Textual terminal application (CoderApp)
├── core/ollama_client.py          Client for the Ollama HTTP API
├── config/settings.py             Settings, config file and platform directories
├── hardware/                      Read-only hardware detection
│   ├── detector.py                Builds the profile; storage and runtime info
│   ├── models.py                  Typed profile data structures
│   ├── probe.py                   Guarded command, file and registry access
│   ├── report.py                  Text formatting
│   └── platforms/                 macos.py, linux.py, windows.py
└── setup/                         doctor and setup commands
tests/                             unittest/pytest test suite
```

## Platform support

| Platform | Status |
|---|---|
| macOS (Apple Silicon) | Tested |
| macOS (Intel) | Expected to work; not yet tested |
| Linux | Expected to work; not yet tested. Clipboard needs `wl-copy`, `xclip` or `xsel`, or falls back to the terminal |
| Windows | Expected to work; not yet tested. Clipboard uses `clip` |

## Known limitations

- Each prompt is sent on its own; the model does not yet see earlier turns.
- Responses arrive all at once rather than streaming.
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

## Privacy

By default, CODER AI talks only to the Ollama server on your own machine. If you point it at another host, `coder doctor` warns you that prompts will travel over the network.

## License

[MIT](LICENSE)
