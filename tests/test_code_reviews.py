"""PR reviews: routes, platform commands, saved drafts, and the fix flow (all mocked)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hooty_ai.code import claude, paths, platforms, reviews


@pytest.fixture
def installed(monkeypatch):
    monkeypatch.setattr(paths, "find_bin", lambda name: f"/bin/{name}")


@pytest.fixture
def projects(home) -> Path:
    root = home / "projects"
    (root / "personal" / "api").mkdir(parents=True)
    return root


@pytest.fixture
def github(home):
    (paths.gh_dir("personal")).mkdir(parents=True, exist_ok=True)
    (paths.gh_dir("personal") / ".platform").write_text("github")


@pytest.fixture
def gitlab(home):
    (paths.gh_dir("personal")).mkdir(parents=True, exist_ok=True)
    (paths.gh_dir("personal") / ".platform").write_text("gitlab")


class FakeCli:
    """Records run_cli calls and answers them from a list of (prefix, result) rules."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.rules: list[tuple[list[str], subprocess.CompletedProcess]] = []

    def answer(self, prefix: list[str], stdout: str = "", code: int = 0, stderr: str = ""):
        self.rules.append((prefix, subprocess.CompletedProcess(prefix, code, stdout, stderr)))

    def __call__(self, account, project_dir, args, timeout=30):
        self.calls.append(list(args))
        for prefix, result in self.rules:
            if args[: len(prefix)] == prefix:
                return result
        return subprocess.CompletedProcess(args, 0, "", "")


@pytest.fixture
def cli(monkeypatch) -> FakeCli:
    fake = FakeCli()
    monkeypatch.setattr(platforms, "run_cli", fake)
    return fake


GH_PR = {
    "number": 7,
    "title": "Add login",
    "body": "Adds a login form",
    "author": {"login": "octo"},
    "headRefName": "feature/login",
    "baseRefName": "main",
    "additions": 10,
    "deletions": 2,
    "changedFiles": 3,
    "url": "https://github.com/o/r/pull/7",
}
DIFF = "diff --git a/app.py b/app.py\n+print('hi')\n"


def sse_events(response) -> list[dict]:
    text = response.get_data(as_text=True)
    return [json.loads(line[6:]) for line in text.split("\n") if line.startswith("data: ")]


# ── Access ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/code/api/prs/personal/api"),
        ("get", "/code/api/prs/personal/api/7"),
        ("post", "/code/api/prs/personal/api/7/review"),
        ("post", "/code/api/prs/personal/api/7/fix"),
        ("post", "/code/api/prs/personal/api/7/submit"),
        ("post", "/code/api/prs/personal/api/7/merge"),
        ("get", "/code/api/prs/personal/api/7/review-data"),
        ("put", "/code/api/prs/personal/api/7/review-data"),
    ],
)
def test_review_apis_need_login(anonymous, projects, cli, method, path):
    response = getattr(anonymous, method)(path, json={})
    assert response.status_code == 401
    assert response.get_json()["error"]
    assert cli.calls == []


# ── Listing and viewing ──────────────────────────────────────────────


def test_list_github_prs(client, projects, github, cli):
    cli.answer(["gh", "pr", "list"], json.dumps([GH_PR]))
    response = client.get("/code/api/prs/personal/api")
    assert response.status_code == 200
    [pr] = response.get_json()
    assert pr["number"] == 7 and pr["author"] == "octo" and pr["branch"] == "feature/login"
    assert cli.calls[0][:3] == ["gh", "pr", "list"]


def test_list_gitlab_mrs(client, projects, gitlab, cli):
    mr = {"iid": 3, "title": "Fix", "author": {"username": "gl"}, "source_branch": "fix"}
    cli.answer(["glab", "mr", "list"], json.dumps([mr]))
    [pr] = client.get("/code/api/prs/personal/api").get_json()
    assert pr == {**pr, "number": 3, "author": "gl", "branch": "fix"}


def test_list_reports_cli_errors(client, projects, github, cli):
    cli.answer(["gh", "pr", "list"], code=1, stderr="not a git repository")
    response = client.get("/code/api/prs/personal/api")
    assert response.status_code == 502
    assert "not a git repository" in response.get_json()["error"]


@pytest.mark.parametrize(
    "path",
    [
        "/code/api/prs/nobody/api",
        "/code/api/prs/personal/missing",
        "/code/api/prs/personal/..",
        "/code/api/prs/personal/api/0",
        "/code/api/prs/personal/api/-1",
        "/code/api/prs/personal/api/abc",
    ],
)
def test_bad_accounts_projects_and_numbers_are_rejected(client, projects, github, cli, path):
    assert client.get(path).status_code in (400, 404)
    assert cli.calls == []


def test_view_pr_includes_diff(client, projects, github, cli):
    cli.answer(["gh", "pr", "view"], json.dumps(GH_PR))
    cli.answer(["gh", "pr", "diff"], DIFF)
    pr = client.get("/code/api/prs/personal/api/7").get_json()
    assert pr["title"] == "Add login" and pr["diff"] == DIFF
    assert cli.calls[0][:4] == ["gh", "pr", "view", "7"]


def test_bitbucket_uses_the_rest_api(client, projects, home, monkeypatch):
    calls = []

    def fake(account, project_dir, method, path, params=None, body=None, text=False):
        calls.append((method, path, body))
        if text:
            return DIFF
        if path == "pullrequests":
            return {"values": [{"id": 4, "title": "BB", "source": {"branch": {"name": "x"}}}]}
        return {"id": 4, "title": "BB"}

    monkeypatch.setattr(platforms, "_bitbucket", fake)
    [pr] = client.get("/code/api/prs/personal/api").get_json()
    assert pr["number"] == 4 and pr["branch"] == "x"
    assert client.get("/code/api/prs/personal/api/4").get_json()["diff"] == DIFF
    response = client.post("/code/api/prs/personal/api/4/merge", json={"method": "squash"})
    assert response.status_code == 200
    assert calls[-1] == (
        "POST",
        "pullrequests/4/merge",
        {"merge_strategy": "squash", "close_source_branch": True},
    )
    response = client.post("/code/api/prs/personal/api/4/merge", json={"method": "rebase"})
    assert response.status_code == 400


def test_bitbucket_repo_from_remote(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://bitbucket.org/team/my-repo.git"],
        cwd=tmp_path,
        check=True,
    )
    assert platforms.bitbucket_repo(tmp_path) == ("team", "my-repo")


# ── Submitting and merging ───────────────────────────────────────────


def test_submit_comment(client, projects, github, cli):
    response = client.post(
        "/code/api/prs/personal/api/7/submit", json={"comment": "Looks good", "event": "COMMENT"}
    )
    assert response.get_json()["ok"] is True
    assert cli.calls == [["gh", "pr", "comment", "7", "--body", "Looks good"]]


def test_submit_falls_back_to_comment_on_own_pr(client, projects, github, cli):
    cli.answer(["gh", "pr", "review"], code=1, stderr="Can not approve your own pull request")
    response = client.post(
        "/code/api/prs/personal/api/7/submit", json={"comment": "ok", "event": "APPROVE"}
    )
    assert response.get_json()["note"]
    assert cli.calls[-1][:3] == ["gh", "pr", "comment"]


@pytest.mark.parametrize(
    "body",
    [{"comment": "", "event": "COMMENT"}, {"comment": "x", "event": "DELETE"}, {"comment": 5}],
)
def test_submit_validates(client, projects, github, cli, body):
    assert client.post("/code/api/prs/personal/api/7/submit", json=body).status_code == 400
    assert cli.calls == []


def test_comment_text_is_one_argument(client, projects, github, cli):
    comment = "; rm -rf / $(whoami) --delete-branch"
    client.post("/code/api/prs/personal/api/7/submit", json={"comment": comment})
    assert cli.calls[-1][-1] == comment


def test_merge_defaults_to_merge_commit(client, projects, github, cli):
    assert client.post("/code/api/prs/personal/api/7/merge", json={}).status_code == 200
    assert cli.calls[-1] == ["gh", "pr", "merge", "7", "--merge", "--delete-branch"]


@pytest.mark.parametrize("method", ["squash", "rebase"])
def test_merge_methods(client, projects, github, cli, method):
    client.post(
        "/code/api/prs/personal/api/7/merge", json={"method": method, "delete_branch": False}
    )
    assert cli.calls[-1] == ["gh", "pr", "merge", "7", f"--{method}"]


def test_gitlab_merge(client, projects, gitlab, cli):
    client.post("/code/api/prs/personal/api/3/merge", json={"method": "rebase"})
    assert cli.calls[-1] == [
        "glab",
        "mr",
        "merge",
        "3",
        "--yes",
        "--rebase",
        "--remove-source-branch",
    ]


@pytest.mark.parametrize(
    "body", [{"method": "--admin"}, {"method": "octopus"}, {"delete_branch": "yes"}]
)
def test_merge_validates(client, projects, github, cli, body):
    assert client.post("/code/api/prs/personal/api/7/merge", json=body).status_code == 400
    assert cli.calls == []


def test_merge_error_is_reported(client, projects, github, cli):
    cli.answer(["gh", "pr", "merge"], code=1, stderr="Pull request is not mergeable")
    response = client.post("/code/api/prs/personal/api/7/merge", json={})
    assert response.status_code == 502
    assert "not mergeable" in response.get_json()["error"]


# ── Review drafts ────────────────────────────────────────────────────


def test_review_data_round_trip(client, app, projects, github, settings):
    url = "/code/api/prs/personal/api/7/review-data"
    assert client.get(url).get_json() is None
    body = {"review_text": "Bug on line 3", "file_comments": {"app.py": "Check None"}}
    assert client.put(url, json=body).status_code == 200
    saved = client.get(url).get_json()
    assert saved["review_text"] == "Bug on line 3"
    assert saved["file_comments"] == {"app.py": "Check None"}
    path = settings.data_dir.resolve() / "code" / "reviews" / "personal" / "api" / "7.json"
    assert path.is_file()


@pytest.mark.parametrize(
    "body",
    [
        {"review_text": 5},
        {"file_comments": "nope"},
        {"file_comments": [{"file": "a", "comment": ["x"]}]},
        {"review_text": "x" * (reviews.MAX_REVIEW_TEXT + 1)},
    ],
)
def test_review_data_validates(client, projects, github, body):
    response = client.put("/code/api/prs/personal/api/7/review-data", json=body)
    assert response.status_code == 400


def test_review_store_rejects_path_tricks(tmp_path):
    store = reviews.ReviewStore(tmp_path)
    with pytest.raises(reviews.ReviewRequestError):
        store.save("..", "api", 1, {})


# ── Claude review and fix (streamed) ─────────────────────────────────


@pytest.fixture
def fake_claude(monkeypatch):
    prompts = []

    def fake(prompt, project_dir, account, **kwargs):
        prompts.append(prompt)
        yield "Line one\n"
        yield None  # a heartbeat
        yield "Line two\n"
        yield 0

    monkeypatch.setattr(reviews, "stream_claude", fake)
    return prompts


def test_review_streams_claude(client, projects, github, cli, installed, fake_claude):
    cli.answer(["gh", "pr", "view"], json.dumps(GH_PR))
    cli.answer(["gh", "pr", "diff"], DIFF)
    (projects / "personal" / "api" / "CLAUDE.md").write_text("Use tabs")
    response = client.post(
        "/code/api/prs/personal/api/7/review", json={"instructions": "Check security"}
    )
    text = response.get_data(as_text=True)
    assert ": keep-alive" in text
    events = sse_events(response)
    assert "".join(e.get("token", "") for e in events) == "Line one\nLine two\n"
    assert events[-1] == {"done": True, "ok": True}
    [prompt] = fake_claude
    assert "Check security" in prompt and "Use tabs" in prompt and DIFF in prompt


def test_review_needs_claude(client, projects, github, cli, monkeypatch):
    monkeypatch.setattr(paths, "find_bin", lambda name: None)
    response = client.post("/code/api/prs/personal/api/7/review", json={})
    assert response.status_code == 400
    assert "Claude Code" in response.get_json()["error"]


def test_fix_needs_feedback(client, projects, github, cli, installed):
    response = client.post("/code/api/prs/personal/api/7/fix", json={})
    assert response.status_code == 400


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(projects) -> Path:
    project = projects / "personal" / "api"
    git(project, "init", "-q", "-b", "main")
    git(project, "config", "user.email", "t@example.com")
    git(project, "config", "user.name", "Test")
    (project / "app.py").write_text("print('hi')\n")
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "init")
    git(project, "branch", "feature/login")
    return project


def test_fix_checks_out_runs_claude_pushes_and_returns(
    client, repo, github, cli, installed, fake_claude, monkeypatch
):
    cli.answer(["gh", "pr", "view"], json.dumps(GH_PR))
    monkeypatch.setattr(
        platforms,
        "checkout_pull_request",
        lambda account, project_dir, pr: git(project_dir, "checkout", "-q", pr["branch"]),
    )
    response = client.post(
        "/code/api/prs/personal/api/7/fix",
        json={"review_text": "Fix it", "comments": [{"file": "app.py", "comment": "typo"}]},
    )
    events = sse_events(response)
    assert events[-1] == {"done": True, "ok": True}
    assert ["git", "push"] in cli.calls
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    [prompt] = fake_claude
    assert "Fix it" in prompt and "**app.py**: typo" in prompt and "Do not push" in prompt


def test_fix_refuses_dirty_project(client, repo, github, cli, installed, fake_claude):
    cli.answer(["gh", "pr", "view"], json.dumps(GH_PR))
    (repo / "app.py").write_text("changed\n")
    events = sse_events(client.post("/code/api/prs/personal/api/7/fix", json={"review_text": "x"}))
    assert events[-1] == {"done": True, "ok": False}
    assert "uncommitted" in events[0]["token"]
    assert fake_claude == []
    assert not any(c[:3] == ["gh", "pr", "checkout"] for c in cli.calls)


# ── Claude streaming ─────────────────────────────────────────────────


def test_stream_claude_yields_lines_heartbeats_and_exit_code(tmp_path, monkeypatch):
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\necho one\nsleep 0.3\necho two\nexit 3\n")
    script.chmod(0o755)
    monkeypatch.setattr(paths, "find_bin", lambda name: str(script))
    items = list(claude.stream_claude("hi", tmp_path, "personal", heartbeat=0.1))
    assert [i for i in items if isinstance(i, str)] == ["one\n", "two\n"]
    assert None in items
    assert items[-1] == 3


def test_stream_claude_times_out_and_kills(tmp_path, monkeypatch):
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\nsleep 30\n")
    script.chmod(0o755)
    monkeypatch.setattr(paths, "find_bin", lambda name: str(script))
    items = list(claude.stream_claude("hi", tmp_path, "personal", timeout=1, heartbeat=0.2))
    assert items[-1] == 124


def test_code_page_has_jobs_and_reviews_tabs(client, projects, installed):
    page = client.get("/code/").get_data(as_text=True)
    assert 'data-tab="jobs"' in page and 'data-tab="reviews"' in page
    assert 'data-tab="chat"' not in page
    assert "static/reviews.js" in page
    assert '<option value="merge" selected>Merge commit</option>' in page
