# Hooty AI

[![CI](https://github.com/Iestin/hooty-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/Iestin/hooty-ai/actions/workflows/ci.yml)

Centralized AI model management service for local LLMs. Sits between your apps and [Ollama](https://ollama.com), adding tool execution, web search, persistent memory, smart routing, and system prompt injection — so every model becomes more capable regardless of its native features.

![Hooty AI dashboard showing installed models with their capabilities](docs/dashboard.png)

```
Your Apps (chat UIs, Code Conductor, etc.)
        |
        v
   Hooty AI                   <-- system prompts, tools, routing, memory
        |
        v
   Ollama (:11434)            <-- raw model inference
```

Any app that talks to Ollama can point to Hooty AI instead by setting the `OLLAMA_BASE` environment variable. Hooty AI is a transparent, Ollama-compatible proxy.

## Features

### Tool Execution (10 tools)

Hooty AI gives local models real capabilities through two strategies:

**Strategy 1 — Tool-calling loop** (for models with native tool support, e.g. `qwen3:8b`):
The model receives tool definitions and can call them directly. Hooty AI executes the tool, feeds results back, and loops until the model produces a final text response. Up to 5 rounds per request.

**Strategy 2 — Auto-enhance context injection** (for all other models, e.g. `gemma3:12b`, `cogito:8b`):
Hooty AI analyzes the user's message *before* sending it to the model. If it detects a question needing current info, a math expression, a URL, or a file path, it proactively runs the relevant tool and injects the results into the system prompt. The model sees the results as context and uses them naturally. No tool-calling capability required.

| Tool | Description | Auto-enhance trigger |
|------|-------------|---------------------|
| `web_search` | Brave Search API + DuckDuckGo fallback | Questions with "today", "latest", "news", "who is", etc. |
| `get_current_datetime` | Current date, time, timezone | Always injected |
| `calculate` | Safe math evaluation (AST-based, no eval) | Arithmetic expressions, "calculate", math functions |
| `read_webpage` | Fetch URL + extract text via trafilatura | URLs detected in message |
| `read_file` | Read local files (within allowed directories) | File paths like `~/Documents/notes.txt` |
| `list_files` | List directory contents with sizes | Directory paths detected in message |
| `memory_store` | Save a fact/preference to persistent memory | Model calls directly via tool loop |
| `memory_search` | Search stored memories by keyword | All memories auto-injected into context |
| `memory_delete` | Remove a memory entry | Model calls directly via tool loop |
| `python_execute` | Run Python in a restricted subprocess (**off by default**) | Model calls directly via tool loop |

### Smart Model Routing

Hooty AI can automatically pick the best model for a task based on the message content:

```
GET /api/route?message=fix this python bug
→ {"model": "qwen2.5-coder:14b", "task_type": "coding", "auto_detected": true}
```

Routing table (configurable in `data/rules.yaml`):

| Task type | Default model | Detection |
|-----------|---------------|-----------|
| `chat` | qwen3:8b | Default fallback |
| `coding` | qwen2.5-coder:14b | "code", "function", "debug", "refactor", etc. |
| `vision` | qwen2.5vl:7b | Images attached, or "image", "screenshot", etc. |
| `reasoning` | cogito:8b | "analyze", "think step", "pros and cons", etc. |

### Model Management

- Auto-discovers models from Ollama on startup
- Tracks capabilities, context lengths, memory usage, and parameters per model
- Dashboard UI for browsing, editing, pulling, and deleting models
- Model profiles stored in `data/models.yaml` and survive restarts

### System Prompt Injection

Every request gets a configurable system prompt prepended, with dynamic placeholders:

```yaml
system_instructions: |
  You are a helpful AI assistant running locally.
  Be concise and direct. Cite sources when using search results.
  Today is {date} ({day_of_week}).
```

The prompt is merged with any existing system message from the client, so downstream apps keep their own system prompts intact.

### Capability Validation

If a client sends images to a non-vision model, Hooty AI returns a helpful error suggesting vision-capable alternatives instead of letting the request fail silently at Ollama.

## Architecture

```
hooty-ai/
├── app.py              Flask app, API routes, dashboard
├── proxy.py            Ollama proxy with tool loop + auto-enhance
├── tools.py            10 tool implementations + auto-detect heuristics
├── config.py           Paths, constants, API keys
├── models.py           Model registry (sync with Ollama, YAML persistence)
├── rules.py            Rules engine (system prompt, routing, config)
├── router.py           Smart model routing by task type
├── install.sh          macOS LaunchAgent installer
├── templates/
│   └── index.html      Dashboard UI (vanilla JS, dark theme)
└── data/
    ├── models.yaml     Model profiles and metadata
    ├── rules.yaml      User config (prompts, routing, search, file access)
    ├── memory.json     Persistent memory store (created at runtime)
    └── brave_api_key.txt  (optional) Brave Search API key
```

### Request flow for `/api/chat`

```
1. Validate capabilities (reject images to non-vision models)
2. Check if model has tool_calling capability
   ├── YES: Tool-calling loop
   │   a. Inject system prompt + all 10 tool definitions
   │   b. Send to Ollama (stream: false)
   │   c. If response has tool_calls → execute tools, append results, loop
   │   d. Guard: max 5 rounds, duplicate call detection, hallucinated tool handling
   │   e. Return final text response
   │
   └── NO: Auto-enhance
       a. Inject current datetime (always)
       b. Inject stored memories (always, if any)
       c. If message needs search → run web_search, inject results
       d. If message has math → run calculate, inject result
       e. If message has URLs → run read_webpage, inject content
       f. If message has file paths → run read_file/list_files, inject content
       g. Cap total injected context at 25% of model's context window
       h. Forward to Ollama normally (streaming)
```

## Installation

### Prerequisites

- Python 3.10+
- [Ollama](https://ollama.com) installed and running
- At least one model pulled (`ollama pull qwen3:8b`)

### Quick start (macOS service)

```bash
git clone https://github.com/Iestin/hooty-ai.git
cd hooty-ai
./install.sh
```

This creates a Python venv, installs the package, and registers a macOS LaunchAgent that starts Hooty AI on login.

### Manual start (any OS)

```bash
git clone https://github.com/Iestin/hooty-ai.git
cd hooty-ai
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python app.py
```

The server starts on the port defined in `config.py` (default: `7840`).

### Dependencies

Declared in `pyproject.toml`:

| Package | Purpose |
|---------|---------|
| `flask` | Web framework |
| `pyyaml` | Config file parsing |
| `duckduckgo-search` | Fallback web search |
| `trafilatura` | Webpage text extraction |

## Configuration

### `config.py`

Key settings:

| Setting | Default | Description |
|---------|---------|-------------|
| `HOST` | `0.0.0.0` | Bind address (env: `HOOTY_HOST`) |
| `PORT` | `7840` | Server port (env: `HOOTY_PORT`) |
| `OLLAMA_BASE` | `http://localhost:11434` | Upstream Ollama URL (env: `OLLAMA_BASE`) |
| `OLLAMA_TIMEOUT` | `300` | Request timeout in seconds |
| `MAX_TOOL_ROUNDS` | `5` | Max tool-calling loop iterations |

### `data/rules.yaml`

```yaml
user:
  name: ""                    # Your name (included in system prompt if set)
  timezone: America/Toronto

system_instructions: |
  You are a helpful AI assistant running locally.
  Be concise and direct. Cite sources when using search results.
  Today is {date} ({day_of_week}).

routing:
  default: qwen3:8b
  coding: qwen2.5-coder:14b
  vision: qwen2.5vl:7b
  reasoning: cogito:8b

capability_defaults:
  tool_calling: [qwen3]       # Model families with native tool support
  thinking: [qwen3]
  vision: [qwen2.5vl]

search:
  enabled: true               # Master switch for all search/tool features
  auto_search: true           # Proactive search for non-tool-calling models

python:
  enabled: false              # Opt-in: lets models run Python (see Security)

files:
  allowed_paths:              # Directories models can read (path validation enforced)
    - ~/Documents
    - ~/Desktop
    - ~/Downloads
```

### Web search API key

Hooty AI uses Brave Search (free tier: 2000 queries/month) with DuckDuckGo as fallback.

Set your Brave API key via any of:
1. Environment variable: `BRAVE_API_KEY=your_key`
2. File: `data/brave_api_key.txt`

If no Brave key is set, DuckDuckGo is used automatically.

## API Reference

Hooty AI is a drop-in Ollama proxy. Any app that talks to Ollama can point to Hooty AI instead by setting `OLLAMA_BASE` to Hooty AI's address (e.g. `http://localhost:7840`).

### Ollama-compatible endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/chat` | POST | Chat with tool execution + system prompt injection |
| `/api/generate` | POST | Text generation with system prompt injection |
| `/api/tags` | GET | List models (proxied from Ollama) |
| `/api/show` | POST | Model info/existence check (proxied from Ollama) |

### Hooty AI management endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/health` | GET | Health check (Ollama connection status) |
| `/api/models` | GET | List all model profiles |
| `/api/models/<name>` | GET | Get single model profile |
| `/api/models/<name>` | PATCH | Update model profile |
| `/api/models/<name>` | DELETE | Delete model from Ollama |
| `/api/models/pull` | POST | Pull a model from Ollama registry |
| `/api/models/sync` | POST | Force re-sync with Ollama |
| `/api/models/status` | GET | Get currently loaded/running models |
| `/api/route` | GET | Smart routing (`?message=...&task=...&images=true`) |
| `/api/rules` | GET | Get current rules config |
| `/api/rules` | PUT | Update rules config |
| `/` | GET | Dashboard UI |

### Example: Chat with tools

```bash
# Tool-calling model — tools are called natively
curl -X POST localhost:7840/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3:8b","messages":[{"role":"user","content":"what is today'\''s date?"}],"stream":false}'

# Non-tool model — datetime is auto-injected into context
curl -X POST localhost:7840/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"model":"gemma3:12b","messages":[{"role":"user","content":"what is today'\''s date?"}],"stream":false}'
```

Both return the correct date. The first uses the `get_current_datetime` tool natively. The second has the datetime injected into its system prompt by Hooty AI.

## Connecting downstream apps

Any app that uses the Ollama API can be routed through Hooty AI by setting the `OLLAMA_BASE` environment variable to Hooty AI's address. The app doesn't need any code changes — Hooty AI is a transparent proxy that adds capabilities on top.

For example, if Hooty AI runs on port 7840:

```bash
# Set before running your app, or in its LaunchAgent/systemd config
export OLLAMA_BASE=http://localhost:7840
```

[Code Conductor](https://github.com/Iestin/code-conductor) supports this environment variable and defaults to standard Ollama (`localhost:11434`) when it's not set.

When routed through Hooty AI, downstream apps gain:
1. System prompt injection (date awareness, user preferences)
2. Web search and tool execution
3. Persistent memory across conversations
4. Model-specific parameter defaults
5. Capability validation

## Security

### Network exposure

Hooty AI listens on all network interfaces (`0.0.0.0`) so other devices on your LAN can use it. The API has no authentication (Ollama clients don't send credentials), and its tools can read files under `files.allowed_paths` and fetch URLs. On an untrusted network (e.g. public Wi-Fi), set `HOOTY_HOST=127.0.0.1` to accept only local connections.

### File access

All file operations (`read_file`, `list_files`) are gated by path validation:
- Paths are expanded (`~`) and resolved (symlinks followed)
- The resolved path must be under a directory in `files.allowed_paths`
- Paths outside allowed directories are rejected with an error
- Binary files (.zip, .png, .pdf, etc.) are detected and skipped

By default, only `~/Documents`, `~/Desktop`, and `~/Downloads` are accessible.

### Python execution (opt-in)

`python_execute` is **disabled by default**. Enable it with `python.enabled: true` in `rules.yaml`. When enabled, it runs code in a restricted subprocess:

| Protection | What it does |
|------------|-------------|
| Import blocking | `os`, `subprocess`, `socket`, `urllib`, `shutil`, `ctypes`, `pathlib`, `multiprocessing`, `signal`, and more are blocked |
| Resource limits | CPU time (10s), file size (1MB), child processes (0 — prevents fork bombs) |
| Environment | HOME set to /tmp, working directory is /tmp, minimal PATH |
| Timeout | Hard kill after 10 seconds |
| Output cap | stdout/stderr truncated to 5KB |

Safe modules like `math`, `json`, `collections`, `datetime`, `itertools`, `re`, `random`, `string`, `functools`, `decimal`, `fractions`, `statistics`, and `csv` remain available.

**Note:** This is application-level sandboxing, not OS-level isolation. It defends against accidental misuse by LLMs, not adversarial attacks. For hostile code execution, use Docker or nsjail.

### Tool-calling safety

- **Duplicate detection:** If the model calls the same tool with the same arguments twice in a row, the loop breaks to prevent infinite loops
- **Hallucinated tool names:** If the model calls a tool that doesn't exist, it receives an error listing valid tools
- **Max rounds:** Tool loop is capped at 5 iterations, then tools are stripped and the model must answer directly
- **Context budget:** Auto-injected content is capped at 25% of the model's context window to prevent overflow

## Dashboard

Access the web dashboard at the configured port (default `http://localhost:7840`):

- **Models tab:** View all models, their capabilities, memory usage, and parameters. Pull new models, edit profiles, delete models.
- **Rules tab:** Edit the system prompt, user name, and timezone.
- **Routing tab:** Configure which model handles which task type.

## Service Management (macOS)

```bash
# View logs (run from the repo folder)
tail -f hooty-ai.log

# Stop the service
launchctl bootout gui/$(id -u)/com.hooty.ai

# Start the service
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.hooty.ai.plist

# Manual run (foreground)
.venv/bin/python app.py
```

## Development

```bash
.venv/bin/pip install -e '.[dev]'   # adds pytest and ruff

.venv/bin/pytest                    # run the test suite (no Ollama needed)
.venv/bin/ruff check .              # lint
.venv/bin/ruff format .             # format
```

Tests use a fake Ollama and a temporary data directory (`HOOTY_DATA_DIR`), so they never touch your real models, rules, or memories. CI runs lint, format checks, and tests on Python 3.10 and 3.14 for every push.

## License

[MIT](LICENSE)
