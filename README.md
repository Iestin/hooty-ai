# Cove Chat

A local chat UI for [Ollama](https://ollama.com) models. Runs on your machine, accessible from any device on your network.

## Features

- **Model selection** — switch between any Ollama model per chat
- **Persistent chats** — conversations saved locally, resume anytime
- **Streaming** — tokens stream in real time with a stop button
- **Markdown rendering** — code blocks, tables, lists, inline formatting
- **Image support** — works with vision models (gemma3, qwen2.5vl)
- **Mobile-friendly** — responsive layout, collapsible sidebar
- **Auto-start** — runs as a macOS LaunchAgent on port 7843

## Requirements

- macOS (LaunchAgent auto-start; runs manually on Linux too)
- Python 3.9+
- [Ollama](https://ollama.com) running locally

## Install

```bash
git clone https://github.com/Iestin/cove-chat.git ~/cove-chat
bash ~/cove-chat/install.sh
```

Then open [http://localhost:7843](http://localhost:7843).

## Recommended models

| Model | Size | Best for |
|---|---|---|
| `gemma3:12b` | 8 GB | General chat, images, multilingual |
| `qwen3:8b` | 5 GB | Language learning, thinking mode |
| `qwen2.5vl:7b` | 5 GB | Image reading |
| `cogito:8b` | 5 GB | Deep discussion, reasoning |
| `phi4-mini` | 2.5 GB | Fast, lightweight tasks |

```bash
ollama pull gemma3:12b
ollama pull qwen3:8b
ollama pull qwen2.5vl:7b
ollama pull cogito:8b
ollama pull phi4-mini
```

See the in-app **Model Guide** (`/help`) for a full breakdown.

## Auto-start

```bash
# Toggle on/off
bash ~/cove-chat/startup.sh
```

Logs: `tail -f /tmp/cove-chat.log`

## Access from other devices

Find your machine's local IP and open `http://<ip>:7843` from any browser on the same network.
