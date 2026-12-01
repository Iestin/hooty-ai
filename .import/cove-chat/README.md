# Cove Chat

A local chat UI for [Ollama](https://ollama.com) models. Runs on your machine, accessible from any device on your network. Features persistent conversations, tool-calling, cross-conversation memory, a personal knowledge base, and image support.

```
Browser (any device on network)
    |
    v
Cove Chat (:7843)           <-- chat UI, memory, knowledge base
    |
    v
Ollama (:11434)              <-- model inference
```

## Features

- **Model selection** — switch between any Ollama model per chat
- **Persistent chats** — conversations saved as JSON files, resume anytime
- **Streaming** — tokens stream in real time via SSE, with a stop button
- **Markdown rendering** — code blocks with syntax highlighting, tables, lists, inline formatting
- **Image support** — upload images for vision models (gemma3, qwen2.5vl)
- **Tool calling** — models with native tool support can call web search, calculator, datetime, and Python execution (up to 5 rounds per message)
- **Cross-conversation memory** — facts are automatically extracted from conversations and recalled in future chats via SQLite FTS5
- **Personal knowledge base** — upload documents (PDF, text, code) that get chunked, indexed, and searchable by the model
- **Mobile-friendly** — responsive layout, collapsible sidebar, works on phones and tablets
- **Auto-start** — runs as a macOS LaunchAgent on port 7843
- **Model guide** — built-in `/help` page with recommended models and their strengths

## Architecture

```
ollama-chat/
├── ui/
│   ├── app.py              Flask app — chat API, memory API, knowledge API
│   ├── ollama_client.py    Ollama HTTP client with tool-calling loop
│   ├── config.py           Configuration (Ollama URL, paths, system prompt)
│   ├── memory.py           Cross-conversation memory (SQLite FTS5)
│   ├── knowledge.py        Document ingestion + BM25 retrieval (SQLite FTS5)
│   ├── tools/
│   │   ├── __init__.py     Tool registry and dispatcher
│   │   ├── web_search.py   Brave Search API + DuckDuckGo fallback
│   │   ├── calculator.py   Math expression evaluator
│   │   ├── datetime_tool.py  Current date/time
│   │   └── python_exec.py  Sandboxed Python execution
│   └── templates/
│       ├── index.html      Main chat UI
│       ├── help.html       Model guide
│       └── knowledge.html  Knowledge base management
├── install.sh              macOS installer (venv + LaunchAgent)
└── startup.sh              Toggle auto-start on/off
```

### Data storage

All user data lives under `~/cove-chat/`:

| Path | Description |
|------|-------------|
| `~/cove-chat/chats/*.json` | Saved conversations (title, model, messages, timestamps) |
| `~/cove-chat/memory.db` | SQLite database with FTS5 for cross-conversation memory |
| `~/cove-chat/knowledge/` | Uploaded documents (source files) |
| `~/cove-chat/knowledge.db` | SQLite database with chunked + indexed document content |
| `~/cove-chat/brave_api_key.txt` | (optional) Brave Search API key |

## Requirements

- macOS (LaunchAgent auto-start) or Linux (run manually or with systemd)
- Python 3.9+
- [Ollama](https://ollama.com) running locally (or via [Hooty AI](#using-with-hooty-ai))

## Install

```bash
git clone https://github.com/Iestin/cove-chat.git ~/ollama-chat
bash ~/ollama-chat/install.sh
```

Then open [http://localhost:7843](http://localhost:7843).

### Manual start

```bash
cd ~/ollama-chat/ui
../venv/bin/python -m gunicorn --bind 0.0.0.0:7843 --workers 1 --worker-class gthread --threads 20 app:app
```

Or for development:

```bash
cd ~/ollama-chat/ui
../.venv/bin/python -c "from app import app; app.run(host='0.0.0.0', port=7843, debug=True)"
```

### Dependencies

Installed automatically by `install.sh`:

| Package | Purpose |
|---------|---------|
| `flask` | Web framework |
| `gunicorn` | Production WSGI server |
| `trafilatura` | Webpage text extraction (for web search tool) |
| `httpx` | HTTP client |
| `ddgs` | DuckDuckGo search fallback |

Optional:
| Package | Purpose |
|---------|---------|
| `pdfplumber` | PDF document ingestion for knowledge base |

## Configuration

### `ui/config.py`

| Setting | Default | Description |
|---------|---------|-------------|
| `OLLAMA_BASE` | `http://localhost:11434` | Ollama API URL (env: `OLLAMA_BASE`) |
| `CHATS_DIR` | `~/cove-chat/chats` | Chat storage directory |
| `MEMORY_DB` | `~/cove-chat/memory.db` | Memory database path |
| `KNOWLEDGE_DIR` | `~/cove-chat/knowledge` | Document upload directory |
| `KNOWLEDGE_DB` | `~/cove-chat/knowledge.db` | Knowledge base database path |
| `MAX_TOOL_ROUNDS` | `5` | Max tool-calling loop iterations |
| `PYTHON_TIMEOUT` | `10` | Sandboxed Python execution timeout (seconds) |
| `PYTHON_OUTPUT_CAP` | `5120` | Max output from Python execution (bytes) |

### Ollama endpoint

By default, Cove Chat connects directly to Ollama at `localhost:11434`. To change this (e.g. to use [Hooty AI](#using-with-hooty-ai) or a remote Ollama instance), set the `OLLAMA_BASE` environment variable:

```bash
export OLLAMA_BASE=http://localhost:7840
```

If using the LaunchAgent, add the environment variable to the plist (the installer does this automatically if `OLLAMA_BASE` is set when you run `install.sh`).

### Web search API key

Cove Chat uses Brave Search with DuckDuckGo as fallback. Set your Brave API key via:

1. Environment variable: `BRAVE_API_KEY=your_key`
2. File: `~/cove-chat/brave_api_key.txt`

If no key is set, DuckDuckGo is used automatically.

## Tools

Models with native tool-calling support (e.g. `qwen3:8b`) can use these tools during conversation:

| Tool | Description |
|------|-------------|
| `web_search` | Search the web via Brave Search API (DuckDuckGo fallback) |
| `calculate` | Evaluate mathematical expressions |
| `get_current_datetime` | Get current date, time, and timezone |
| `python_execute` | Run Python code in a sandboxed subprocess (10s timeout, restricted imports) |

The tool-calling loop runs up to 5 rounds per message. The model receives tool results and can make follow-up calls before producing a final response.

## Memory

Cove Chat automatically extracts facts and preferences from conversations and stores them in a SQLite FTS5 database. Memories persist across conversations — when you start a new chat, relevant memories are injected into the system prompt so the model remembers things about you.

Manage memories from the API:

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/memory` | GET | List all stored memories |
| `/api/memory` | DELETE | Clear all memories |

## Knowledge Base

Upload documents to build a personal knowledge base that models can search during conversation.

- Supports PDF (requires `pdfplumber`), plain text, and code files
- Documents are chunked and indexed with SQLite FTS5 for BM25 retrieval
- Access the upload/management UI at `/knowledge`

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/knowledge` | GET | Knowledge base management UI |
| `/api/knowledge/upload` | POST | Upload a document |
| `/api/knowledge/documents` | GET | List uploaded documents |
| `/api/knowledge/<id>` | DELETE | Remove a document |

## API Reference

### Chat endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Main chat UI |
| `/help` | GET | Model guide |
| `/api/models` | GET | List available Ollama models |
| `/api/chats` | GET | List all saved chats |
| `/api/chats` | POST | Create a new chat |
| `/api/chats/<id>` | GET | Load a specific chat |
| `/api/chats/<id>` | DELETE | Delete a chat |
| `/api/chats/<id>/message` | POST | Send a message (streams response via SSE) |
| `/api/chats/<id>/retry` | POST | Regenerate the last assistant response |
| `/api/chats/<id>/title` | PATCH | Rename a chat |
| `/api/chats/<id>/settings` | PATCH | Update chat settings (e.g. toggle tools) |

## Recommended Models

| Model | Size | Best for |
|---|---|---|
| `gemma3:12b` | 8 GB | General chat, images, multilingual |
| `qwen3:8b` | 5 GB | Language learning, thinking mode, tool calling |
| `qwen2.5vl:7b` | 5 GB | Image reading and analysis |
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

## Using with Hooty AI

[Hooty AI](https://github.com/Iestin/hooty-ai) is an optional middleware layer that sits between Cove Chat and Ollama, adding system prompt injection, smart routing, persistent memory, and auto-enhanced tool execution for all models (even those without native tool support).

To route Cove Chat through Hooty AI:

```bash
export OLLAMA_BASE=http://localhost:7840
```

Or add it to your LaunchAgent plist:

```xml
<key>EnvironmentVariables</key>
<dict>
    <key>OLLAMA_BASE</key>
    <string>http://localhost:7840</string>
</dict>
```

When connected through Hooty AI, Cove Chat gains additional capabilities without any code changes — Hooty AI is a transparent Ollama-compatible proxy.

## Auto-start

```bash
# Toggle on/off
bash ~/ollama-chat/startup.sh
```

Logs: `tail -f /tmp/cove-chat.log`

## Access from Other Devices

The server binds to `0.0.0.0`, making it accessible from any device on the same network.

Find your machine's local IP:

```bash
# macOS
ipconfig getifaddr en0

# Linux
hostname -I | awk '{print $1}'
```

Then open `http://<ip>:7843` from any browser.

## Troubleshooting

**Chat won't send messages / model dropdown is empty**
Ollama isn't reachable. Check that Ollama is running (`ollama list`) and that `OLLAMA_BASE` points to the right address.

**Web search returns no results**
Set a Brave API key in `~/cove-chat/brave_api_key.txt` for reliable results. Without it, DuckDuckGo is used as a fallback, which may be less consistent.

**Port 7843 already in use**
```bash
lsof -ti :7843 | xargs kill
```

**Memory not working**
Check that `~/cove-chat/memory.db` exists and is writable. Memory extraction runs in background threads after each conversation turn.
