"""The pipeline behind `hooty-ai conduct`: plan → branch → agents → review → commit + PR.

Claude Code is the senior engineer (planning, review, commit); local Ollama models draft
files in parallel. This module decides what happens when; the other modules do the work.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from . import agents, git_ops, paths, platforms, prompts
from .claude import run_claude
from .console import BLUE, BOLD, GREEN, RESET, YELLOW, ConductError, fail, log, log_phase
from .planning import (
    PLAN_KINDS,
    Plan,
    TaskSource,
    check_no_overlap,
    parse_issue_source,
    parse_json_list,
    parse_plan,
    resolve_task_source,
)

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "deepseek-coder:6.7b"
DEFAULT_ACCOUNT = "personal"
DEFAULT_AGENTS = 2
GENERATED_LABEL = "code-conductor-generated"

# Options remembered between runs (and shown pre-filled on the Code page).
REMEMBERED = ("model", "senior_model", "agents", "agent_timeout", "no_pr", "no_claude", "account")
# Built-in defaults for the remembered value options; the CLI leaves them None until resolved.
VALUE_DEFAULTS = {
    "model": DEFAULT_MODEL,
    "senior_model": "",
    "agents": DEFAULT_AGENTS,
    "agent_timeout": agents.AGENT_TIMEOUT,
    "account": DEFAULT_ACCOUNT,
}


@dataclass
class CodeConfig:
    """What a run needs from Hooty's settings."""

    data_dir: Path  # <hooty data dir>/code
    ollama_url: str

    @property
    def prompt_context(self) -> prompts.PromptContext:
        return prompts.PromptContext(self.data_dir / "prompt_context.json")

    @property
    def run_config_path(self) -> Path:
        return self.data_dir / "run_config.json"


# ── Command line ─────────────────────────────────────────────────────


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The same options as Code Conductor's orchestrator.py."""
    parser.add_argument(
        "--source",
        required=True,
        help='Task source: prompt:"...", file:path, github, github:<issue number>, '
        'github-plan:"...", tasks-plan:"...", or both-plan:"..."',
    )
    parser.add_argument("--project-dir", default=".", help="Project root (default: current dir)")
    parser.add_argument(
        "--repo", default=None, help="Repo to clone if --project-dir doesn't exist (owner/repo)"
    )
    parser.add_argument(
        "--agents", type=int, help=f"Max parallel agents (default: {DEFAULT_AGENTS})"
    )
    parser.add_argument(
        "--agent-timeout",
        type=int,
        help=f"Seconds to wait per agent (default: {agents.AGENT_TIMEOUT})",
    )
    parser.add_argument("--model", help=f"Ollama model for agents (default: {DEFAULT_MODEL})")
    parser.add_argument(
        "--senior-model", help="Ollama model to use as a fallback if Claude is unavailable"
    )
    parser.add_argument(
        "--no-claude",
        action="store_true",
        help="Skip Claude entirely; use --senior-model for planning, review, and commit",
    )
    parser.add_argument(
        "--account",
        help="Account name; its logins are in ~/.claude-<name> and ~/.config/gh-<name> "
        f"(default: {DEFAULT_ACCOUNT})",
    )
    parser.add_argument("--dry-run", action="store_true", help="Plan only: no agents, no commits")
    parser.add_argument("--no-pr", action="store_true", help="Commit and push, but skip the PR")


def load_run_config(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        logger.warning("Ignoring unreadable %s: %s", path, e)
        return {}
    return saved if isinstance(saved, dict) else {}


def apply_defaults(args: argparse.Namespace, saved: dict) -> argparse.Namespace:
    """Fill options not given on the command line: last run's value, else the built-in one.

    Only value options are remembered this way. On/off flags (--no-pr, --no-claude) are
    saved for the Code page to pre-fill but never switched on implicitly, because a flag
    can't be switched back off on the command line.
    """
    for name, default in VALUE_DEFAULTS.items():
        if getattr(args, name) is None:
            value = saved.get(name)
            setattr(args, name, value if isinstance(value, type(default)) else default)
    return args


def save_run_config(args: argparse.Namespace, path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({name: getattr(args, name) for name in REMEMBERED}, indent=2))
    except OSError as e:
        log(f"  ⚠ Could not save run config: {e}", YELLOW)


def main(args: argparse.Namespace, config: CodeConfig) -> int:
    """Run the pipeline for parsed `conduct` arguments. Returns the exit code."""
    apply_defaults(args, load_run_config(config.run_config_path))
    save_run_config(args, config.run_config_path)
    try:
        run(args, config)
    except ConductError:
        return 1
    return 0


# ── The pipeline ─────────────────────────────────────────────────────


def run(args: argparse.Namespace, config: CodeConfig) -> None:
    if not paths.is_valid_name(args.account):
        raise fail(f"Invalid account name: {args.account!r}")
    if args.no_claude and not args.senior_model:
        raise fail(
            "--no-claude requires --senior-model to be set.",
            "Example: --senior-model qwen3-coder:30b",
        )
    project_dir = Path(args.project_dir).expanduser().resolve()
    is_issue = args.source == "github" or args.source.startswith("github:")

    if is_issue or args.repo:
        log_phase("STEP 0 / 5 — Ensuring Repo is Cloned")
        platforms.ensure_repo_cloned(project_dir, args.repo, args.account)
    if not project_dir.exists():
        raise fail(f"Project directory not found: {project_dir}")

    start = time.time()
    log(f"\n{BOLD}Code Conductor{RESET}", BOLD)
    log(f"  Project:  {project_dir}")
    log(f"  Source:   {args.source}")
    if args.repo:
        log(f"  Repo:     {args.repo}")
    if is_plan_source(args.source):
        log(f"  Planner:  {planner_name(args)}")
    else:
        log(f"  Model:    {args.model}")
        log(f"  Agents:   {args.agents}")
    log(f"  Account:  {args.account}")
    if args.dry_run:
        log("  Mode:     DRY RUN (no execution, no commits)", YELLOW)

    # Step 1: what to do
    log_phase("STEP 1 / 5 — Resolving Task")
    if is_issue:
        task = resolve_issue_task(project_dir, args.account, parse_issue_source(args.source))
    else:
        task = resolve_task_source(args.source, project_dir)
        if task.kind in PLAN_KINDS:
            run_plan_mode(task, project_dir, args, config)
            return
    ellipsis = "..." if len(task.description) > 200 else ""
    log(f"Task: {task.description[:200]}{ellipsis}", BOLD)

    # Step 2: plan. Uncommitted changes carry over to the new branch, so agents see them.
    log_phase("STEP 2 / 5 — Planning (Claude)")
    wip = git_ops.wip_diff(project_dir)
    plan = make_plan(task, project_dir, args, config, wip)
    if args.dry_run:
        log("\nDry run complete. Exiting without execution.", YELLOW)
        return

    # Step 3: branch from an up-to-date main
    log_phase("STEP 3 / 5 — Creating Branch")
    git_ops.update_main(project_dir, paths.build_env(args.account))
    base_sha = git_ops.head_sha(project_dir)
    plan.branch_name = git_ops.create_branch(plan.branch_name, project_dir)

    # Step 4: local agents draft the files
    log_phase("STEP 4 / 5 — Running Local LLM Agents")
    context = config.prompt_context.load()
    subtasks = asyncio.run(
        agents.run_all_agents(
            plan,
            project_dir,
            task,
            args.model,
            args.agents,
            config.ollama_url,
            context["agent_quality_requirements"],
            args.agent_timeout,
            wip_diff=wip,
        )
    )
    done = sum(1 for s in subtasks if s.status == "done")
    failed = sum(1 for s in subtasks if s.status == "failed")
    log(f"\nAgent results: {done} succeeded, {failed} failed")
    if not subtasks:
        log("  ⚠ No agent subtasks were scheduled (planner put everything in self_tasks).", YELLOW)
    agent_added, agent_deleted = git_ops.count_diff_lines(project_dir)

    # Step 5: review, commit, PR
    log_phase("STEP 5 / 5 — Review, Self-Tasks & Commit")
    reviewer = review_and_commit(task, plan, subtasks, project_dir, args, config, context)

    if base_sha:
        total_added, total_deleted = git_ops.count_diff_lines(project_dir, from_ref=base_sha)
    else:
        total_added, total_deleted = agent_added, agent_deleted
    log_line_counts(
        reviewer,
        (agent_added, agent_deleted),
        (max(0, total_added - agent_added), max(0, total_deleted - agent_deleted)),
        (total_added, total_deleted),
    )

    if task.github_issue_number:
        log(f"\nClosing issue #{task.github_issue_number}...", BLUE)
        platforms.close_issue(args.account, project_dir, task.github_issue_number, plan.branch_name)
        log(f"  ✓ Issue #{task.github_issue_number} closed", GREEN)

    log(f"\n✓ Orchestration complete in {time.time() - start:.0f}s")
    if task.github_issue_url:
        log(f"  Issue: {task.github_issue_url}", BLUE)
    log(f"  Branch: {plan.branch_name}", BLUE)
    pr_label = "MR" if platforms.detect_platform(args.account) == "gitlab" else "PR"
    log(f"\nReview the {pr_label} when ready.\n", BOLD)


def resolve_issue_task(project_dir: Path, account: str, number: int | None) -> TaskSource:
    """Fetch an issue (or the next open one) and mark it in progress."""
    platform = platforms.detect_platform(account)
    if platform == "bitbucket":
        raise fail(
            "Bitbucket issue tracking is not supported via CLI.",
            'Use --source prompt:"..." or --source file:path instead.',
        )
    if number is not None:
        log(f"Fetching {platform.capitalize()} issue #{number}...", BLUE)
        issue = platforms.fetch_issue(account, project_dir, number)
    else:
        log(f"Fetching next {platform.capitalize()} issue...", BLUE)
        issue = platforms.fetch_next_issue(account, project_dir)
    log(f"Picked up issue #{issue['number']}: {issue['title']}", GREEN)
    log(f"  {issue['url']}", BLUE)
    platforms.mark_issue_in_progress(account, project_dir, issue["number"])
    return TaskSource(
        kind="github",
        description=f"# {issue['title']}\n\n{issue['body']}".strip(),
        github_issue_number=issue["number"],
        github_issue_url=issue["url"],
    )


def make_plan(
    task: TaskSource, project_dir: Path, args: argparse.Namespace, config: CodeConfig, wip: str
) -> Plan:
    """Ask Claude (or the senior model) for a plan, and once more if files overlap."""
    planning_prompt = prompts.planning_prompt(
        task,
        agents.project_standards(project_dir) or "(No CLAUDE.md found)",
        git_ops.file_tree(project_dir),
        args.agents,
        wip,
    )
    if args.no_claude:
        log("  Local-only mode — using senior model for planning...", YELLOW)
        output = agents.run_senior_model(
            planning_prompt, args.senior_model, config.ollama_url, timeout=args.agent_timeout
        )
    else:
        output = run_claude(planning_prompt, project_dir, args.account, label="Claude Planner")
        if not output and args.senior_model:
            log("  Claude unavailable — falling back to senior model for planning...", YELLOW)
            output = agents.run_senior_model(
                planning_prompt, args.senior_model, config.ollama_url, timeout=args.agent_timeout
            )
    if not output:
        raise fail("Claude returned no output during planning.")
    plan = parse_plan(output)
    if not plan:
        log("Raw output:", YELLOW)
        log(output[:1000], YELLOW)
        raise fail("Could not parse plan from Claude's response.")

    conflicts = check_no_overlap(plan)
    if conflicts:
        log("⚠ Overlap detected in plan. Re-requesting from Claude...", YELLOW)
        for conflict in conflicts:
            log(f"  {conflict}", YELLOW)
        retry_prompt = (
            planning_prompt
            + "\n\nYour previous plan had file assignment conflicts:\n"
            + "\n".join(conflicts)
            + "\nPlease fix the partitioning so no file is assigned to more than one subtask."
        )
        output = run_claude(retry_prompt, project_dir, args.account, label="Claude Re-Planner")
        if not output:
            raise fail("Claude Re-Planner failed (no output). Check authentication and try again.")
        plan = parse_plan(output)
        if not plan:
            raise fail("Could not parse corrected plan.")

    complex_count = len(plan.subtasks) - len(plan.agent_subtasks)
    log(f"\n{BOLD}Plan: {plan.branch_name}{RESET}")
    log(f"  Agent subtasks: {len(plan.agent_subtasks)}")
    log(f"  Claude tasks:   {len(plan.self_tasks) + complex_count}")
    for subtask in plan.subtasks:
        marker = "🧠" if subtask.complexity == "complex" else "🤖"
        log(f"  {marker} [{subtask.id}] {subtask.description[:70]}")
        log(f"       writes: {', '.join(subtask.files_to_write)}")
    return plan


def review_and_commit(
    task: TaskSource,
    plan: Plan,
    subtasks: list,
    project_dir: Path,
    args: argparse.Namespace,
    config: CodeConfig,
    context: dict,
) -> str:
    """Review, then commit/push/PR. Returns a label for who reviewed (for the summary)."""
    senior_short = args.senior_model.split(":")[0] if args.senior_model else "senior"
    reviewer = "Claude Code"

    def senior_review() -> str | None:
        return agents.senior_review(
            task,
            plan,
            subtasks,
            project_dir,
            args.senior_model,
            config.ollama_url,
            context["review_instructions"],
            args.agent_timeout,
        )

    def senior_commit(no_pr: bool) -> None:
        agents.senior_commit(
            task,
            plan,
            summary,
            project_dir,
            args.account,
            args.senior_model,
            config.ollama_url,
            no_pr,
        )

    if args.no_claude:
        log("  Local-only mode — using senior model for review...", YELLOW)
        summary = senior_review()
        reviewer = senior_short
    else:
        diff = git_ops.diff(project_dir)
        review = prompts.review_prompt(task, plan, subtasks, diff, context["review_instructions"])
        summary = run_claude(review, project_dir, args.account, label="Claude Reviewer")
        if summary is None and args.senior_model:
            log("\n  Claude unavailable — falling back to senior model for review...", YELLOW)
            summary = senior_review()
            reviewer = f"Claude→{senior_short}"
    if summary is None:
        raise fail(
            "Reviewer failed — aborting commit and PR.",
            "Fix any issues and re-run, or increase the Claude timeout.",
        )

    if args.no_claude:
        log("  Local-only mode — using senior model for commit...", YELLOW)
        senior_commit(args.no_pr)
        return reviewer

    platform = platforms.detect_platform(args.account)
    commit = prompts.commit_prompt(task, plan, summary, platform)
    if args.no_pr:
        commit += "\n\nNOTE: Skip PR/MR creation. Just commit and push the branch."
    committed = run_claude(commit, project_dir, args.account, label="Claude Committer")
    if committed is None and args.senior_model:
        log("\n  Claude unavailable — falling back to senior model for commit...", YELLOW)
        senior_commit(args.no_pr)
        reviewer = f"Claude→{senior_short}"
    return reviewer


def log_line_counts(
    reviewer: str, agent: tuple[int, int], review: tuple[int, int], total: tuple[int, int]
) -> None:
    log(f"\n{'─' * 48}", BOLD)
    log(f"  {'':20s} {'Added':>8}  {'Deleted':>8}  {'Total':>8}")
    for label, (added, deleted) in (("Local LLM agents", agent), (reviewer, review)):
        log(f"  {label:20s} {added:>8}  {deleted:>8}  {added + deleted:>8}")
    log(f"  {'─' * 44}")
    log(f"  {'TOTAL':20s} {total[0]:>8}  {total[1]:>8}  {total[0] + total[1]:>8}")
    log(f"{'─' * 48}", BOLD)


# ── Plan mode: break a feature into issues and/or tasks.md ───────────


def is_plan_source(source: str) -> bool:
    return source.split(":", 1)[0] in PLAN_KINDS


def planner_name(args: argparse.Namespace) -> str:
    if args.no_claude:
        return f"{args.senior_model} (local only)"
    return f"Claude (fallback: {args.senior_model})" if args.senior_model else "Claude"


def run_plan_mode(
    task: TaskSource, project_dir: Path, args: argparse.Namespace, config: CodeConfig
) -> None:
    account = args.account
    platform = platforms.detect_platform(account)
    planner = args.senior_model if args.no_claude else "Claude"

    def ask(prompt: str, noun: str) -> list[dict]:
        return _ask_for_list(prompt, project_dir, args, config, noun)

    if task.kind == "tasks-plan":
        log(f"Breaking prompt into tasks via {planner}...", BLUE)
        items = ask(
            prompts.list_prompt(task.description, "tasks", "description", "A detailed description"),
            "task",
        )
        write_tasks_md(project_dir, task.description, items, "description")
        log(f"\n✓ {len(items)} task(s) written to tasks.md.", GREEN)
        return

    with_criteria = "A detailed description with acceptance criteria"
    if task.kind == "github-plan":
        log(f"Breaking prompt into {platform.capitalize()} issues via {planner}...", BLUE)
        items = ask(prompts.list_prompt(task.description, "issues", "body", with_criteria), "issue")
        numbers = platforms.create_or_update_issues(items, account, project_dir, GENERATED_LABEL)
        if not numbers:
            raise fail("No issues were created.")
    else:  # both-plan
        log(f"Breaking prompt into tasks via {planner} ({platform})...", BLUE)
        items = ask(prompts.list_prompt(task.description, "tasks", "body", with_criteria), "task")
        write_tasks_md(project_dir, task.description, items, "body")
        numbers = platforms.create_or_update_issues(items, account, project_dir, GENERATED_LABEL)
    if numbers:
        log(f"\n✓ {len(numbers)} issue(s) created. Run individual issues to execute them.", GREEN)


def _ask_for_list(
    prompt: str, project_dir: Path, args: argparse.Namespace, config: CodeConfig, noun: str
) -> list[dict]:
    """Ask Claude (or the senior model) for a JSON list of tasks or issues."""

    def ask_senior() -> str | None:
        return agents.run_senior_model(
            prompt, args.senior_model, config.ollama_url, timeout=args.agent_timeout
        )

    if args.no_claude:
        log("  Local-only mode — using senior model for planning...", YELLOW)
        output, planner = ask_senior(), args.senior_model
    else:
        output, planner = run_claude(prompt, project_dir, args.account, label="Claude"), "Claude"
        if not output and args.senior_model:
            log("  Claude unavailable — falling back to senior model for planning...", YELLOW)
            output, planner = ask_senior(), args.senior_model
    if not output:
        raise fail(f"{planner} failed to generate {noun} plan.")
    items = parse_json_list(output)
    if items is None:
        log(f"Raw response: {output[:500]}", YELLOW)
        raise fail(f"Could not parse {noun} list from {planner}.")
    items = [item for item in items if isinstance(item, dict)]
    if not items:
        raise fail(f"{planner} returned an empty or invalid {noun} list.")
    log(f"  ✓ {planner} generated {len(items)} {noun}s", GREEN)
    return items


def write_tasks_md(project_dir: Path, feature: str, items: list[dict], detail_key: str) -> None:
    lines = [f"# Feature: {feature[:100]}...\n", "## Tasks\n"]
    for i, item in enumerate(items, 1):
        lines.append(f"### {i}. {item.get('title', f'Task {i}')}\n")
        lines.append(f"{item.get(detail_key, '')}\n")
        lines.append("Status: ⬜ Not started\n")
        lines.append("---\n")
    path = project_dir / "tasks.md"
    path.write_text("\n".join(lines) + "\n")
    log(f"  ✓ Wrote {path}", GREEN)
