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
- Configurable Ollama host and model, stored outside the repository

### Planned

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

## Privacy

By default, CODER AI talks only to the Ollama server on your own machine. If you point it at another host, `coder doctor` warns you that prompts will travel over the network.

## License

[MIT](LICENSE)
