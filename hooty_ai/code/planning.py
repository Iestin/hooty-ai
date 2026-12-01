"""Tasks and plans: where a task comes from, and turning Claude's JSON into a Plan."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .console import GREEN, RED, fail, log


@dataclass
class Subtask:
    id: int
    description: str
    files_to_write: list[str]
    files_to_read: list[str]
    complexity: str = "standard"  # simple | standard | complex
    status: str = "pending"  # pending | running | done | failed
    output: str = ""
    retries: int = 0


@dataclass
class Plan:
    branch_name: str
    subtasks: list[Subtask]
    self_tasks: list[str] = field(default_factory=list)

    @property
    def agent_subtasks(self) -> list[Subtask]:
        """Subtasks for local agents; "complex" ones are left to the reviewer."""
        return [s for s in self.subtasks if s.complexity != "complex"]


@dataclass
class TaskSource:
    kind: str  # prompt | file | github | github-plan | tasks-plan | both-plan
    description: str
    github_issue_number: int | None = None
    github_issue_url: str | None = None


PLAN_KINDS = ("github-plan", "tasks-plan", "both-plan")


def resolve_task_source(source: str, project_dir: Path) -> TaskSource:
    """Parse --source (except `github`, which needs the platform) into a TaskSource."""
    if source.startswith("file:"):
        path_text = source[len("file:") :].strip()
        if not path_text:
            raise fail("--source file: requires a file path (e.g. file:tasks.md)")
        task_file = Path(path_text).expanduser()
        if not task_file.is_absolute():
            task_file = project_dir / task_file
        if task_file.is_dir():
            raise fail(
                f"{task_file} is a directory, not a file. Provide a path to a .md or .txt file."
            )
        if not task_file.exists():
            raise fail(f"Task file not found: {task_file}")
        log(f"Loaded task from {task_file}", GREEN)
        return TaskSource(kind="file", description=task_file.read_text().strip())

    for kind in ("prompt", *PLAN_KINDS):
        if source.startswith(f"{kind}:"):
            description = source[len(kind) + 1 :].strip()
            if not description:
                raise fail(f"--source {kind}: requires a non-empty description.")
            return TaskSource(kind=kind, description=description)

    raise fail(
        f"Unknown --source format: {source!r}",
        'Expected: prompt:"...", file:path, github, github:<number>, github-plan:"...", '
        'tasks-plan:"...", or both-plan:"..."',
    )


def parse_issue_source(source: str) -> int | None:
    """`github` -> None (next open issue); `github:42` -> 42."""
    if source == "github":
        return None
    try:
        number = int(source[len("github:") :])
    except ValueError:
        number = 0
    if number < 1:
        raise fail(f"Invalid issue number in source: {source}")
    return number


# ── JSON from model output ───────────────────────────────────────────

_VALID_ESCAPES = set('"\\/bfnrtu')


def fix_invalid_json_escapes(text: str) -> str:
    """Drop backslashes that don't start a valid JSON escape (e.g. a regex's `\\d`)."""
    result = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            if text[i + 1] not in _VALID_ESCAPES:
                i += 1  # drop the backslash, keep the next character
                continue
            result.append(text[i : i + 2])  # keep a valid escape (including `\\`) whole
            i += 2
            continue
        result.append(text[i])
        i += 1
    return "".join(result)


def _try_parse(text: str) -> dict | list | None:
    for candidate in (text, fix_invalid_json_escapes(text)):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.DOTALL)
# An object or array with at most one level of nesting of the same bracket type.
_BARE_JSON = re.compile(
    r"(\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|\[[^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*\])", re.DOTALL
)


def extract_json(text: str) -> dict | list | None:
    """The first JSON object or array in a model's reply (fenced block preferred)."""
    if not isinstance(text, str):
        return None
    fenced = _FENCED_JSON.search(text)
    if fenced:
        result = _try_parse(fenced.group(1))
        if result is not None:
            return result
    for match in _BARE_JSON.finditer(text):
        result = _try_parse(match.group(1))
        if result is not None:
            return result
    return None


def parse_json_list(text: str) -> list | None:
    """A JSON array reply, optionally wrapped in ``` fences."""
    reply = text.strip()
    if reply.startswith("```"):
        reply = "\n".join(line for line in reply.split("\n") if not line.startswith("```"))
    try:
        data = json.loads(reply)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, list) else None


def _string_list(value) -> list[str]:
    """A list of strings from a model's JSON, which may give a lone string instead."""
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list):
        raise TypeError(f"expected a list, got {type(value).__name__}")
    return [str(item) for item in value]


def parse_plan(output: str) -> Plan | None:
    """Claude's planning reply -> Plan, or None if it isn't a usable plan."""
    data = extract_json(output)
    if not isinstance(data, dict):
        return None
    try:
        subtasks = [
            Subtask(
                id=item["id"],
                description=item["description"],
                files_to_write=_string_list(item.get("files_to_write", [])),
                files_to_read=_string_list(item.get("files_to_read", [])),
                complexity=item.get("complexity", "standard"),
            )
            for item in data.get("subtasks", [])
        ]
        branch_name = data["branch_name"]
        if not isinstance(branch_name, str) or not branch_name.strip():
            raise TypeError("branch_name must be a non-empty string")
        return Plan(
            branch_name=branch_name.strip(),
            subtasks=subtasks,
            self_tasks=_string_list(data.get("self_tasks", [])),
        )
    except (KeyError, TypeError) as e:
        log(f"  ✗ Failed to parse plan: {e}", RED)
        return None


def check_no_overlap(plan: Plan) -> list[str]:
    """Describe every file that more than one subtask would write."""
    owner: dict[str, int] = {}
    conflicts = []
    for subtask in plan.subtasks:
        for path in subtask.files_to_write:
            if path in owner:
                conflicts.append(
                    f"File '{path}' assigned to both subtask {owner[path]} and subtask {subtask.id}"
                )
            else:
                owner[path] = subtask.id
    return conflicts
