# CODER AI

**A universal, Ollama-powered AI coding terminal.**

CODER AI is an interactive terminal application, built with [Textual](https://textual.textualize.io/), that pairs you with a coding model running locally through [Ollama](https://ollama.com/). Your code and prompts stay on your machine.

> **Status: early development.** CODER AI is currently a working prototype. It is not yet published on PyPI or Homebrew. The commands below run it from source.

## Features (current)

- Interactive Textual terminal UI with a scrolling conversation view
- Chat with a local Ollama model (default: `qwen2.5-coder:7b`)
- Non-blocking requests, so the UI stays responsive while the model thinks
- Copy the last answer or the whole conversation to the clipboard (macOS)

## Requirements

- Python 3.12 (3.11+ expected to work)
- [Ollama](https://ollama.com/download) installed and running locally
- A coding model, for example:

  ```bash
  ollama pull qwen2.5-coder:7b
  ```

  The 7B model is about 4.7 GB and runs comfortably on machines with 16 GB of memory.

## Running from source

```bash
git clone https://github.com/mamunur105/coder-ai.git
cd coder-ai

python3.12 -m venv .venv
source .venv/bin/activate
pip install textual httpx

ollama serve        # if Ollama is not already running
python coder.py
```

Type a request and press **Enter** to send it. Press **Ctrl+C** to exit.

## Project structure

```
coder.py                 Textual terminal application (CoderApp)
core/ollama_client.py    Client for the local Ollama chat API
```

## Roadmap

CODER AI is evolving into an installable, cross-platform coding assistant:

- **Packaging:** `pyproject.toml` with a `coder` command, installable with `pipx`; later a Homebrew tap
- **Providers:** a provider-independent interface with Ollama as the default, model selection, and never a silent fallback to cloud models
- **Agents:** project inspection, planning, coding, testing and review, with a maximum of 5 verification/fix cycles
- **Safety:** file access restricted to the approved project, explicit approval before writes, deletions and risky commands, secret redaction, and no automatic Git commits or pushes
- **First-run setup:** detection of OS, Python and Ollama, plus guided model selection
- **Platforms:** macOS (Apple Silicon and Intel), Linux and Windows

## Privacy

CODER AI talks only to your local Ollama server (`http://localhost:11434` by default). It does not send your code to external services.

## License

A license has not been chosen yet.
