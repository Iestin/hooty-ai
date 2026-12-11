"""Local Ollama models: parallel draft agents and the optional "senior" fallback model."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterable
from pathlib import Path

import httpx

from . import git_ops, paths, platforms, prompts
from .console import BLUE, BOLD, GREEN, RED, YELLOW, fail, log
from .planning import Plan, Subtask, TaskSource

AGENT_TIMEOUT = 180  # seconds per agent
MAX_RETRIES = 1  # extra attempts when an agent's answer has no usable files
MAX_PATH_LENGTH = 255
CONTEXT_FILE_CHARS = 4000


# ── Reading model output ─────────────────────────────────────────────

_MARKER_INSIDE = re.compile(r"```(?:\w+)?\n\[FILE:\s*([^\n]+?)\]\n(.*?)```", re.DOTALL)
_MARKER_BEFORE = re.compile(r"\[FILE:\s*([^\n]+?)\]\s*\n```(?:\w+)?\n(.*?)```", re.DOTALL)
_MARKER_COMMENT = re.compile(r"```(?:\w+)?\n(?://|#)\s*\[FILE:\s*([^\n]+?)\]\n(.*?)```", re.DOTALL)
_CODE_BLOCK = re.compile(r"```(?:\w+)?\n(.*?)```", re.DOTALL)


def extract_files_from_agent_output(output: str, expected_files: list[str]) -> dict[str, str]:
    """{path: content} from a model's reply, trying looser formats until one matches.

    1. `[FILE: path]` as the first line inside a code fence (the format we ask for)
    2. `[FILE: path]` on the line before the fence
    3. `// [FILE: path]` or `# [FILE: path]` inside the fence
    4. a block whose first line names an expected file
    5. one expected file and exactly one code block
    """
    for pattern in (_MARKER_INSIDE, _MARKER_BEFORE, _MARKER_COMMENT):
        files = {m.group(1).strip(): m.group(2).strip() for m in pattern.finditer(output)}
        if files:
            return files

    blocks = list(_CODE_BLOCK.finditer(output))
    files = {}
    for block in blocks:
        lines = block.group(1).splitlines()
        if not lines:
            continue
        first_line = lines[0].strip()
        for expected in expected_files:
            if expected in first_line or Path(expected).name in first_line:
                files[expected] = "\n".join(lines[1:]).strip()
                break
    if files:
        return files

    if len(expected_files) == 1 and len(blocks) == 1:
        content = blocks[0].group(1).strip()
        if content:
            return {expected_files[0]: content}
    return {}


def has_syntax_error(content: str, filename: str) -> str | None:
    """A message if a Python file doesn't compile (other languages aren't checked)."""
    if not filename.endswith(".py"):
        return None
    try:
        compile(content, filename, "exec")
    except SyntaxError as e:
        return f"SyntaxError in {filename}: {e}"
    return None


def write_project_files(
    project_dir: Path, files: dict[str, str], who: str, allowed: Iterable[str] | None = None
) -> list[str]:
    """Write model-produced files, but only inside the project. Returns the paths written.

    `allowed` limits writes to the files a subtask was assigned.
    """
    allowed_set = set(allowed) if allowed is not None else None
    written = []
    for rel_path, content in files.items():
        if "\n" in rel_path or len(rel_path) > MAX_PATH_LENGTH:
            log(f"  ✗ {who} returned invalid path (skipped): {rel_path[:80]}...", YELLOW)
            continue
        if allowed_set is not None and rel_path not in allowed_set:
            log(f"  ⚠ {who} wrote undeclared file: {rel_path} — skipped", YELLOW)
            continue
        try:
            target = paths.resolve_inside(project_dir, rel_path)
        except paths.UnsafePathError:
            log(f"  ✗ {who} tried to write outside the project (skipped): {rel_path}", RED)
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        except OSError as e:
            log(f"  ✗ {who} could not write {rel_path}: {e}", YELLOW)
            continue
        log(f"  ✓ {who} wrote {rel_path}", GREEN)
        written.append(rel_path)
    return written


def read_context_files(project_dir: Path, rel_paths: list[str]) -> str:
    """The files an agent may read, as Markdown sections (only from inside the project)."""
    blocks = []
    for rel_path in rel_paths:
        try:
            full_path = paths.resolve_inside(project_dir, rel_path)
        except paths.UnsafePathError:
            blocks.append(f"### {rel_path}\n(outside the project, not shown)")
            continue
        if full_path.is_file():
            content = full_path.read_text(errors="replace")[:CONTEXT_FILE_CHARS]
            blocks.append(f"### {rel_path}\n```\n{content}\n```")
        elif full_path.is_dir():
            blocks.append(f"### {rel_path}\n(this is a directory, not a file)")
        else:
            blocks.append(f"### {rel_path}\n(file does not exist yet — you may need to create it)")
    return "\n\n".join(blocks) if blocks else "(no context files)"


def project_standards(project_dir: Path, limit: int | None = None) -> str | None:
    claude_md = project_dir / "CLAUDE.md"
    if not claude_md.exists():
        return None
    text = claude_md.read_text(errors="replace")
    return text[:limit] if limit else text


# ── Talking to Ollama ────────────────────────────────────────────────


def _generate_body(model: str, prompt: str) -> dict:
    # Streaming keeps the connection alive token by token; long non-streamed answers
    # from large models tend to get cut off.
    return {"model": model, "prompt": prompt, "stream": True}


def _http_timeout(read_seconds: float) -> httpx.Timeout:
    # The read timeout applies per streamed chunk, not to the whole answer.
    return httpx.Timeout(connect=15.0, read=read_seconds, write=30.0, pool=5.0)


class OllamaError(Exception):
    """An error message Ollama itself sent back, such as running out of memory."""


def _ollama_error_text(status_code: int, body: bytes) -> str:
    """Ollama's own error message from a failed response, or the status code without one."""
    try:
        message = json.loads(body).get("error")
    except (json.JSONDecodeError, AttributeError, UnicodeDecodeError):
        message = None
    if not message:
        message = body.decode(errors="replace").strip()[:500]
    return f"Ollama {status_code}: {message}" if message else f"Ollama {status_code}"


def _collect(lines: Iterable[str], chunks: list[str]) -> bool:
    """Add each streamed /api/generate line's text to chunks. True once Ollama says done.

    Raises:
        OllamaError: Ollama reported an error partway through the stream.
    """
    for raw_line in lines:
        if not raw_line:
            continue
        try:
            data = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if data.get("error"):
            raise OllamaError(data["error"])
        chunks.append(data.get("response", ""))
        if data.get("done"):
            return True
    return False


def run_senior_model(
    prompt: str, model: str, ollama_url: str, timeout: int = 300, transport=None
) -> str | None:
    """One answer from an Ollama model, or None if it fails or times out."""
    log(f"  → Calling senior model ({model})...", BLUE)
    chunks: list[str] = []
    try:
        with (
            httpx.Client(timeout=_http_timeout(timeout), transport=transport) as client,
            client.stream(
                "POST", f"{ollama_url}/api/generate", json=_generate_body(model, prompt)
            ) as response,
        ):
            if response.is_error:
                raise OllamaError(_ollama_error_text(response.status_code, response.read()))
            _collect(response.iter_lines(), chunks)
    except httpx.TimeoutException:
        log(f"  ✗ Senior model timed out after {timeout}s", RED)
        return None
    except (httpx.HTTPError, OllamaError) as e:
        log(f"  ✗ Senior model error: {e}", RED)
        return None
    output = "".join(chunks).strip()
    log(f"  ✓ Senior model responded ({len(output)} chars)", GREEN)
    return output


async def run_agent(
    subtask: Subtask,
    project_dir: Path,
    task_description: str,
    model: str,
    client: httpx.AsyncClient,
    ollama_url: str,
    quality_requirements: str,
    agent_timeout: int = AGENT_TIMEOUT,
    wip_diff: str = "",
) -> Subtask:
    """Ask a local model for the subtask's files and write them. Retries a bad format once."""
    base_prompt = prompts.agent_prompt(
        subtask,
        task_description,
        project_standards(project_dir, 3000) or "(No project standards found)",
        read_context_files(project_dir, subtask.files_to_read),
        quality_requirements,
        wip_diff,
    )
    for attempt in range(MAX_RETRIES + 1):
        prompt = base_prompt
        if attempt > 0:
            log(f"  ↺ Retrying subtask {subtask.id} (attempt {attempt + 1})...", YELLOW)
            subtask.retries += 1
            prompt += prompts.agent_retry_note(subtask)

        log(f"  → Agent {subtask.id}: {subtask.description[:60]}...", BLUE)
        subtask.status = "running"
        chunks: list[str] = []
        try:
            async with client.stream(
                "POST",
                f"{ollama_url}/api/generate",
                json=_generate_body(model, prompt),
                timeout=agent_timeout,
            ) as response:
                if response.is_error:
                    body = await response.aread()
                    raise OllamaError(_ollama_error_text(response.status_code, body))
                async for raw_line in response.aiter_lines():
                    if _collect([raw_line], chunks):
                        break
            subtask.output = "".join(chunks)
        except httpx.TimeoutException:
            log(f"  ✗ Agent {subtask.id} timed out after {agent_timeout}s", RED)
            subtask.status, subtask.output = "failed", ""
            break
        except (httpx.HTTPError, OllamaError) as e:
            log(f"  ✗ Agent {subtask.id} error: {e}", RED)
            subtask.status = "failed"
            break

        files = extract_files_from_agent_output(subtask.output, subtask.files_to_write)
        errors = [err for name, text in files.items() if (err := has_syntax_error(text, name))]
        if not files:
            errors.append("No code blocks with [FILE: path] markers found in output")
        if errors and attempt < MAX_RETRIES:
            log(f"  ✗ Agent {subtask.id} output has issues: {'; '.join(errors)}", YELLOW)
            continue

        if files:
            write_project_files(
                project_dir, files, f"Agent {subtask.id}", allowed=subtask.files_to_write
            )
            subtask.status = "done"
        else:
            log(
                f"  ✗ Agent {subtask.id} produced no usable files (passing to Claude review)",
                YELLOW,
            )
            subtask.status = "failed"
        break
    return subtask


async def run_all_agents(
    plan: Plan,
    project_dir: Path,
    task: TaskSource,
    model: str,
    max_agents: int,
    ollama_url: str,
    quality_requirements: str,
    agent_timeout: int = AGENT_TIMEOUT,
    wip_diff: str = "",
    transport=None,
) -> list[Subtask]:
    """Run every agent subtask, at most `max_agents` at a time."""
    subtasks = plan.agent_subtasks
    log(
        f"Running {len(subtasks)} agent(s) "
        f"(max parallel: {max_agents}, timeout: {agent_timeout}s)...",
        BOLD,
    )
    semaphore = asyncio.Semaphore(max_agents)

    async with httpx.AsyncClient(
        timeout=_http_timeout(agent_timeout), transport=transport
    ) as client:
        await _check_ollama(client, ollama_url, model)

        async def bounded(subtask: Subtask) -> Subtask:
            async with semaphore:
                return await run_agent(
                    subtask,
                    project_dir,
                    task.description,
                    model,
                    client,
                    ollama_url,
                    quality_requirements,
                    agent_timeout,
                    wip_diff,
                )

        return list(await asyncio.gather(*(bounded(s) for s in subtasks)))


async def _check_ollama(client: httpx.AsyncClient, ollama_url: str, model: str) -> None:
    """Stop early if Ollama is down or the model isn't installed."""
    try:
        tags = await client.get(f"{ollama_url}/api/tags", timeout=5)
        tags.raise_for_status()
    except httpx.HTTPError as e:
        raise fail(f"Cannot reach Ollama at {ollama_url}. Is it running?") from e
    try:
        show = await client.post(f"{ollama_url}/api/show", json={"model": model}, timeout=10)
    except httpx.HTTPError as e:
        log(f"WARNING: Could not verify model '{model}': {e}", YELLOW)
        return
    if show.status_code != 200:
        try:
            installed = [m["name"] for m in tags.json().get("models", [])]
        except (ValueError, KeyError, TypeError, AttributeError):
            installed = []
        raise fail(
            f"Model '{model}' not found in Ollama.",
            "Available models:",
            *(f"  - {name}" for name in installed),
            f"To install: ollama pull {model}",
        )


# ── Senior model fallback (when Claude is unavailable or --no-claude) ──


def senior_review(
    task: TaskSource,
    plan: Plan,
    subtasks: list[Subtask],
    project_dir: Path,
    model: str,
    ollama_url: str,
    review_instructions: str,
    timeout: int = 300,
) -> str | None:
    """Review with a local model: write the files it returns, and return its summary."""
    prompt = prompts.senior_review_prompt(
        task, plan, subtasks, git_ops.diff(project_dir), review_instructions
    )
    output = run_senior_model(prompt, model, ollama_url, timeout=timeout)
    if not output:
        return None
    write_project_files(project_dir, extract_files_from_agent_output(output, []), "Senior model")
    summary = re.sub(r"```.*?```", "", output, flags=re.DOTALL).strip()
    return summary or "Senior model review complete."


def senior_commit(
    task: TaskSource,
    plan: Plan,
    review_summary: str,
    project_dir: Path,
    account: str,
    model: str,
    ollama_url: str,
    no_pr: bool,
) -> None:
    """Commit and push with git directly, using a commit message from the local model."""
    message = run_senior_model(
        prompts.commit_message_prompt(task, review_summary), model, ollama_url, timeout=60
    )
    if not message or "\n" in message.strip():
        first_line = task.description.splitlines()[0][:60] if task.description else "update"
        message = f"feat: {first_line}"
    message = message.strip().splitlines()[0]

    env = paths.build_env(account)  # so git's credential helper uses the account's login
    if not git_ops.commit_and_push(project_dir, message, plan.branch_name, env) or no_pr:
        return
    if not git_ops.has_commits_ahead_of_main(project_dir, plan.branch_name, env):
        log("  ⚠ No commits between main and branch — skipping PR creation.", YELLOW)
        return
    closes = f"\n\nCloses #{task.github_issue_number}" if task.github_issue_number else ""
    platforms.create_pull_request(
        account, project_dir, plan.branch_name, message, review_summary[:1000] + closes, env
    )
