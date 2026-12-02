"""`hooty-ai conduct`: arguments, remembered options, and a dry run with Claude faked."""

import json
import subprocess

import pytest

from hooty_ai.__main__ import build_parser
from hooty_ai.code import pipeline, platforms


def parse(*argv):
    return build_parser().parse_args(["conduct", *argv])


@pytest.fixture
def config(tmp_path):
    return pipeline.CodeConfig(tmp_path / "code", "http://ollama.test")


def test_conduct_arguments():
    args = parse(
        *("--source", "prompt:add a test", "--project-dir", "/p", "--repo", "o/r"),
        *("--agents", "4", "--agent-timeout", "60", "--model", "m:1", "--senior-model", "s:1"),
        *("--account", "work", "--no-claude", "--dry-run", "--no-pr"),
    )
    assert args.command == "conduct"
    assert (args.source, args.project_dir, args.repo) == ("prompt:add a test", "/p", "o/r")
    assert (args.agents, args.agent_timeout, args.model, args.senior_model) == (4, 60, "m:1", "s:1")
    assert (args.account, args.no_claude, args.dry_run, args.no_pr) == ("work", True, True, True)


def test_source_is_required(capsys):
    with pytest.raises(SystemExit):
        parse("--project-dir", "/p")


def test_defaults_come_from_the_last_run_then_built_ins():
    saved = {"model": "m:2", "agents": 5, "no_pr": True, "no_claude": True, "account": 7}
    args = pipeline.apply_defaults(parse("--source", "prompt:x", "--agents", "1"), saved)
    assert args.model == "m:2"  # remembered
    assert args.agents == 1  # given on the command line
    assert args.account == "personal"  # remembered value had the wrong type
    assert args.agent_timeout == 180 and args.senior_model == ""
    assert args.no_pr is False and args.no_claude is False  # flags are never switched on implicitly


def test_main_remembers_options(config, tmp_path):
    args = parse("--source", "prompt:   ", "--project-dir", str(tmp_path), "--model", "m:9")
    assert pipeline.main(args, config) == 1  # empty prompt
    saved = json.loads(config.run_config_path.read_text())
    assert saved["model"] == "m:9"


def test_unsafe_account_is_refused(config, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "run_claude", lambda *a, **k: pytest.fail("ran claude"))
    args = parse("--source", "prompt:x", "--project-dir", str(tmp_path), "--account", "../x")
    assert pipeline.main(args, config) == 1


def test_no_claude_needs_a_senior_model(config, tmp_path):
    args = parse("--source", "prompt:x", "--project-dir", str(tmp_path), "--no-claude")
    assert pipeline.main(args, config) == 1


PLAN = {
    "branch_name": "feature/hello",
    "subtasks": [
        {"id": 1, "description": "Say hello", "files_to_write": ["hello.py"], "files_to_read": []}
    ],
    "self_tasks": [],
}


def test_dry_run_plans_without_touching_the_repo(config, tmp_path, home, monkeypatch, capsys):
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    (project / "CLAUDE.md").write_text("Use Python.")
    prompts_seen = []

    def fake_claude(prompt, project_dir, account, **kwargs):
        prompts_seen.append(prompt)
        return "```json\n" + json.dumps(PLAN) + "\n```"

    monkeypatch.setattr(pipeline, "run_claude", fake_claude)
    args = parse("--source", "prompt:say hello", "--project-dir", str(project), "--dry-run")
    assert pipeline.main(args, config) == 0
    out = capsys.readouterr().out
    assert "Plan: feature/hello" in out
    assert "Dry run complete" in out
    assert "Use Python." in prompts_seen[0] and "say hello" in prompts_seen[0]
    assert not (project / "hello.py").exists()
    branch = subprocess.run(
        ["git", "branch", "--show-current"], cwd=project, capture_output=True, text=True
    )
    assert branch.stdout.strip() == "main"


def test_overlapping_plan_is_requested_again(config, tmp_path, home, monkeypatch, capsys):
    overlapping = {
        **PLAN,
        "subtasks": [
            {"id": 1, "description": "a", "files_to_write": ["x.py"]},
            {"id": 2, "description": "b", "files_to_write": ["x.py"]},
        ],
    }
    replies = [json.dumps(overlapping), json.dumps(PLAN)]
    monkeypatch.setattr(pipeline, "run_claude", lambda *a, **k: replies.pop(0))
    args = parse("--source", "prompt:x", "--project-dir", str(tmp_path), "--dry-run")
    assert pipeline.main(args, config) == 0
    assert "Overlap detected" in capsys.readouterr().out
    assert replies == []


def test_tasks_plan_writes_tasks_md(config, tmp_path, home, monkeypatch):
    items = [{"title": "First", "description": "Do one"}, {"title": "Second", "description": "Two"}]
    monkeypatch.setattr(pipeline, "run_claude", lambda *a, **k: json.dumps(items))
    args = parse("--source", "tasks-plan:build it", "--project-dir", str(tmp_path))
    assert pipeline.main(args, config) == 0
    text = (tmp_path / "tasks.md").read_text()
    assert "### 1. First" in text and "Do one" in text and "### 2. Second" in text


def test_tasks_plan_local_only_uses_the_senior_model(config, tmp_path, home, monkeypatch, capsys):
    items = [{"title": "First", "description": "Do one"}]
    monkeypatch.setattr(pipeline, "run_claude", lambda *a, **k: pytest.fail("ran claude"))
    monkeypatch.setattr(pipeline.agents, "run_senior_model", lambda *a, **k: json.dumps(items))
    args = parse(
        *("--source", "tasks-plan:build it", "--project-dir", str(tmp_path)),
        *("--no-claude", "--senior-model", "s:1"),
    )
    assert pipeline.main(args, config) == 0
    out = capsys.readouterr().out
    assert "Planner:  s:1 (local only)" in out and "Model:" not in out
    assert "### 1. First" in (tmp_path / "tasks.md").read_text()


def test_tasks_plan_falls_back_to_the_senior_model(config, tmp_path, home, monkeypatch):
    items = [{"title": "First", "description": "Do one"}]
    monkeypatch.setattr(pipeline, "run_claude", lambda *a, **k: None)
    monkeypatch.setattr(pipeline.agents, "run_senior_model", lambda *a, **k: json.dumps(items))
    args = parse(
        *("--source", "tasks-plan:build it", "--project-dir", str(tmp_path)),
        *("--senior-model", "s:1"),
    )
    assert pipeline.main(args, config) == 0
    assert "### 1. First" in (tmp_path / "tasks.md").read_text()


def test_platform_detection(home):
    assert platforms.detect_platform("x") == "bitbucket"
    (home / ".config" / "glab-x").mkdir(parents=True)
    (home / ".config" / "glab-x" / "config.yml").write_text("hosts: {}")
    assert platforms.detect_platform("x") == "gitlab"
    (home / ".config" / "gh-x").mkdir(parents=True)
    (home / ".config" / "gh-x" / "hosts.yml").write_text("github.com: {}")
    assert platforms.detect_platform("x") == "github"
    (home / ".config" / "gh-x" / ".platform").write_text("bitbucket")
    assert platforms.detect_platform("x") == "bitbucket"  # the account's chosen platform wins
