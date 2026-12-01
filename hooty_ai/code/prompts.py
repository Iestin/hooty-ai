"""Every prompt the pipeline sends, plus the editable parts (Manage → Prompts)."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from .planning import Plan, Subtask, TaskSource

log = logging.getLogger(__name__)

DEFAULT_AGENT_QUALITY_REQUIREMENTS = """\
1. CORRECTNESS — The code must work completely. No placeholders, no TODO stubs,
   no "implement later" comments. Every function must have a real implementation.

2. EFFICIENCY — Use appropriate data structures and algorithms. Avoid O(n²) when
   O(n) is straightforward. Don't make redundant calls or hold unnecessary state.

3. LANGUAGE STANDARDS — Write idiomatic code for the language. Use the standard
   library where it fits. Follow naming conventions (e.g. snake_case in Python,
   camelCase in JS). Use language features correctly (error handling, typing, etc).

4. READABILITY — Use clear variable and function names. Keep functions focused.
   Add a comment only where the intent is not obvious from the code itself.

5. CONSISTENCY — Match the patterns, naming, and style of the existing code shown
   in the context above exactly. A reviewer should not be able to tell which files
   you wrote vs which already existed.\
"""

DEFAULT_REVIEW_INSTRUCTIONS = """\
1. Implement any failed subtasks and all reserved tasks listed above.
2. Run the test suite if one exists. Fix any failures.
3. Review the diff and make ONLY the following categories of fix:
   - Actual bugs (wrong logic, off-by-one errors, null/undefined handling, etc.)
   - Syntax errors or code that will not run
   - Security vulnerabilities (injection, unvalidated input, exposed secrets, etc.)
   - Broken integration points (wrong function signature, missing import, etc.)
   - Genuine inefficiency that will cause real performance problems at scale
   - Code that does not satisfy the original task requirements
4. Do NOT touch code that is merely different from how you would write it.
   If the agent's code is correct and readable, leave it alone.
5. Do NOT refactor, rename, restructure, or add abstractions unless they are
   required to fix one of the problems listed above.
6. Do NOT add comments, docstrings, or type hints to agent-written code.
7. Do NOT commit yet. Just make the code correct and complete.

When done, output a brief summary of only what you actually changed and why.\
"""

DEFAULTS = {
    "agent_quality_requirements": DEFAULT_AGENT_QUALITY_REQUIREMENTS,
    "review_instructions": DEFAULT_REVIEW_INSTRUCTIONS,
}


class PromptContext:
    """The editable prompt sections, saved as JSON; missing keys fall back to defaults."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> dict[str, str]:
        values = dict(DEFAULTS)
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text())
            except (OSError, ValueError) as e:
                log.warning("Ignoring unreadable %s: %s", self.path, e)
                return values
            if isinstance(saved, dict):
                values.update({k: saved[k] for k in DEFAULTS if isinstance(saved.get(k), str)})
        return values

    def save(self, changes: dict) -> dict[str, str]:
        """Update the given sections (unknown keys and non-strings are ignored)."""
        with self._lock:
            values = self.load()
            values.update({k: changes[k] for k in DEFAULTS if isinstance(changes.get(k), str)})
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(values, indent=2))
            return values

    def reset(self, section: str | None = None) -> dict[str, str]:
        """Restore one section (or all of them) to the default."""
        sections = [section] if section in DEFAULTS else list(DEFAULTS)
        return self.save({k: DEFAULTS[k] for k in sections})


def _section(title: str, body: str) -> str:
    return f"## {title}\n{body}" if body else ""


def _join(*parts: str) -> str:
    return "\n\n".join(part.strip("\n") for part in parts if part.strip())


# ── Planning ─────────────────────────────────────────────────────────

PLAN_FORMAT = """\
Respond with exactly this JSON structure:
```json
{
  "branch_name": "feature/short-description",
  "subtasks": [
    {
      "id": 1,
      "description": "Implement the user authentication middleware",
      "files_to_write": ["src/middleware/auth.py"],
      "files_to_read": ["src/models/user.py", "src/config.py"],
      "complexity": "standard"
    }
  ],
  "self_tasks": [
    "Integrate authentication middleware into the main app router",
    "Ensure test coverage for edge cases in auth flow"
  ]
}
```"""


def planning_prompt(
    task: TaskSource, project_context: str, file_tree: str, max_agents: int, wip_diff: str = ""
) -> str:
    wip = ""
    if wip_diff:
        wip = _section(
            "Work Already in Progress",
            "The following changes were already in the working tree before this run started.\n"
            "When planning subtasks, account for this existing work — do not redo it.\n"
            f"```diff\n{wip_diff}\n```",
        )
    rules = f"""\
Break the task into subtasks. Each subtask will be executed by a separate
local LLM agent that can only read and write the files assigned to it.

Rules:
- No two subtasks may write to the same file. Partition carefully.
- Assign complexity: "simple" (boilerplate, types, configs),
  "standard" (typical implementation), "complex" (extremely tricky cross-cutting logic only)
- Use "complex" very sparingly — most tasks are "simple" or "standard".
  "complex" items go in self_tasks and are handled by the reviewer after agents finish.
- The vast majority of subtasks should be "simple" or "standard", not "complex".
- Max {max_agents} parallel agent subtasks
- branch_name must be a valid git branch name (kebab-case, no spaces)
- files_to_write must use full relative paths from project root (e.g. "src/middleware/auth.py", not "auth.py")"""  # noqa: E501
    return _join(
        "You are a senior software architect. Analyse the task below and produce a\n"
        "structured execution plan. You must respond with ONLY a JSON object — no\n"
        "prose before or after, no markdown outside the JSON block.",
        _section("Project Context (CLAUDE.md)", project_context),
        _section("Project Files", file_tree),
        wip,
        _section("Task", task.description),
        _section("Instructions", rules),
        PLAN_FORMAT,
    )


def list_prompt(prompt: str, noun: str, detail_key: str, detail_hint: str) -> str:
    """Ask Claude to break a feature into a JSON list of {title, <detail_key>}."""
    return f"""Break this feature request into a list of {noun}.

Feature request:
{prompt}

Respond with ONLY a JSON array. Each item should have:
- "title": A concise title
- "{detail_key}": {detail_hint}

Example format:
[
  {{"title": "Set up project scaffolding", "{detail_key}": "Create the basic React app with Vite..."}},
  {{"title": "Build tank management UI", "{detail_key}": "Create forms for adding/editing tanks..."}}
]

Respond with ONLY the JSON array, no other text."""  # noqa: E501


# ── Agents ───────────────────────────────────────────────────────────


def agent_prompt(
    subtask: Subtask,
    task_description: str,
    project_standards: str,
    context_files: str,
    quality_requirements: str,
    wip_diff: str = "",
) -> str:
    files_to_create = "\n".join(f"  - {f}" for f in subtask.files_to_write)
    wip = ""
    if wip_diff:
        wip = _section(
            "Work Already in Progress",
            "These changes existed in the working tree before this run. Build on them — do not\n"
            "undo or duplicate this work. Your output must be compatible with these changes.\n"
            f"```diff\n{wip_diff[:4000]}\n```",
        )
    output_rules = """\
- For EACH file you must produce, output it in a fenced code block.
  The FIRST LINE of each code block MUST be a special file marker
  in this exact format (including the square brackets):
```python
[FILE: src/middleware/auth.py]
<full file content here>
```

- The [FILE: path] marker must exactly match one of the paths listed
  in "Files You Must Produce" above.
- Output ONLY the code files. No explanations, no prose."""
    return _join(
        "You are an expert software developer. Complete the subtask below precisely.\n"
        "Your code will be reviewed by a senior engineer. Write it as if it is going\n"
        "straight to production — no cleanup pass is expected.",
        _section("Project Standards", project_standards),
        _section("Overall Task Context", task_description),
        _section("Your Specific Subtask", subtask.description),
        _section("Files You Must Produce", files_to_create),
        _section("Existing Code Context", context_files),
        wip,
        _section(
            "Code Quality Requirements",
            "You MUST meet all of these — code that fails any of them will be rejected:\n\n"
            + quality_requirements,
        ),
        _section("Output Rules", output_rules),
    )


def agent_retry_note(subtask: Subtask) -> str:
    """Appended when an agent's first answer had no usable [FILE: path] blocks."""
    example = subtask.files_to_write[0] if subtask.files_to_write else "src/example.ts"
    files = "\n".join(f"  - {f}" for f in subtask.files_to_write)
    return f"""

## RETRY — Output Format Error

Your previous response was rejected because it did not contain the required
[FILE: path] markers. This is the ONLY accepted format:

```typescript
[FILE: {example}]
<full file content here>
```

Files you MUST produce (one code block each):
{files}

Rules:
- The [FILE: path] line must be the FIRST line inside the code fence.
- Output ONLY code blocks. No prose, no explanation.
- Do not skip any file."""


# ── Review and commit ────────────────────────────────────────────────


def _failed_and_reserved(plan: Plan, subtasks: list[Subtask]) -> tuple[str, str]:
    failed = "\n".join(
        f"- Subtask {s.id}: {s.description}" for s in subtasks if s.status == "failed"
    )
    reserved = "\n".join(f"- {t}" for t in plan.self_tasks)
    return failed or "None", reserved or "None"


def review_prompt(
    task: TaskSource, plan: Plan, subtasks: list[Subtask], diff: str, review_instructions: str
) -> str:
    failed, reserved = _failed_and_reserved(plan, subtasks)
    implemented = "\n".join(f"- Subtask {s.id}: {s.description} [{s.status}]" for s in subtasks)
    return _join(
        "You are a senior engineer doing a minimal corrective review of an AI-assisted\n"
        "implementation. Your role is to fix real problems only — not to rewrite working code.",
        _section("Original Task", task.description),
        _section("What Local LLM Agents Implemented", implemented or "None"),
        _section("Failed Subtasks (you must implement these yourself)", failed),
        _section("Tasks Reserved for You", reserved),
        _section("Current Git Diff (agent output)", f"```diff\n{diff or '(no changes yet)'}\n```"),
        _section("Your Instructions", review_instructions),
    )


def senior_review_prompt(
    task: TaskSource, plan: Plan, subtasks: list[Subtask], diff: str, review_instructions: str
) -> str:
    """Review prompt for a local senior model, which answers with [FILE: path] blocks."""
    failed, reserved = _failed_and_reserved(plan, subtasks)
    output_format = """\
For every file you create or modify, output it as a fenced code block with a
[FILE: path] marker as the first line inside the fence. Example:

```typescript
[FILE: src/components/Foo.tsx]
<full file content>
```

After all file blocks, write a short summary of what you changed and why."""
    return _join(
        "You are a senior software engineer doing a corrective review.",
        _section("Original Task", task.description),
        _section("Failed Subtasks (you must implement these)", failed),
        _section("Tasks Reserved for You", reserved),
        _section("Current Git Diff", f"```diff\n{diff or '(no changes yet)'}\n```"),
        _section("Review Instructions", review_instructions),
        _section("Output Format", output_format),
    )


def commit_prompt(task: TaskSource, plan: Plan, review_summary: str, platform: str) -> str:
    branch = plan.branch_name
    if platform == "gitlab":
        pr_step = (
            f"5. Create a merge request using `glab mr create --source-branch {branch} "
            "--target-branch main` with:\n"
            "   - A descriptive title\n"
            "   - A description listing what was implemented and how"
        )
    elif platform == "bitbucket":
        pr_step = "5. PR creation on Bitbucket must be done manually in the web UI."
    else:
        pr_step = (
            f"5. Create a PR using `gh pr create --base main --head {branch}` with:\n"
            "   - A descriptive title\n"
            "   - A body listing what was implemented and how"
        )
    if task.github_issue_number:
        pr_step += f"\nCloses #{task.github_issue_number}"
    instructions = f"""\
1. Stage all changes: `git add -A`
2. Check whether anything was staged: `git diff --cached --stat`
   - If the output is empty (nothing staged), stop immediately. Do NOT commit,
     push, or create a PR — there is nothing to ship.
3. Commit with a clear, descriptive message summarising what changed.
   Format: `<type>: <short description>`
   Types: feat, fix, refactor, test, docs, chore
4. Push the branch: `git push -u origin {branch}`
{pr_step}"""
    return _join(
        "The implementation is complete and reviewed. Now commit and ship.",
        _section("Task", task.description),
        _section("Branch", branch),
        _section("Review Summary", review_summary),
        _section("Instructions", instructions),
        _section(
            "Important",
            "- Do NOT include any co-authored-by, generated-by, or AI attribution in the\n"
            "  commit message or PR/MR description. Write everything as a normal human commit.",
        ),
        "Do all of this now.",
    )


def commit_message_prompt(task: TaskSource, review_summary: str) -> str:
    return f"""Write a git commit message for the following change.
Format: <type>: <short description>
Types: feat, fix, refactor, test, docs, chore
One line only. No explanation. No co-authored-by lines.

Task: {task.description[:300]}
Summary: {review_summary[:300]}"""
