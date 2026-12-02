"""The Code app's pages and APIs (no real claude, gh, docker, or tmux is run)."""

import json
from pathlib import Path

import pytest

from hooty_ai.code import paths, web


@pytest.fixture
def installed(monkeypatch):
    """Pretend every external program is installed, except the ones a test removes."""
    missing: set[str] = set()
    monkeypatch.setattr(paths, "find_bin", lambda name: None if name in missing else f"/bin/{name}")
    return missing


@pytest.fixture
def projects(home) -> Path:
    """~/projects with account "personal" holding project "api" (with a tasks.md)."""
    root = home / "projects"
    (root / "personal" / "api").mkdir(parents=True)
    (root / "personal" / "api" / "tasks.md").write_text("Do it")
    (root / "work").mkdir()
    return root


@pytest.fixture
def started(app, monkeypatch):
    """Record jobs instead of running them."""
    calls = []

    def fake_start(cmd, **details):
        calls.append((cmd, details))
        return {"id": "20260101-120000-abcd", "status": "running", "cmd": cmd, **details}

    monkeypatch.setattr(app.extensions["hooty_code"].runner, "start", fake_start)
    return calls


def test_nav_has_chat_code_manage(client, installed, projects):
    page = client.get("/code/").data.decode()
    nav = page[page.index('class="topnav"') : page.index("</nav>")]
    assert nav.index(">Chat<") < nav.index(">Code<") < nav.index(">Manage<")
    assert "static/code.js" in page


def test_code_page_shows_setup_when_claude_is_missing(client, installed, projects):
    installed.add("claude")
    page = client.get("/code/").data.decode()
    assert response_ok(client.get("/code/"))
    assert "Set up Code" in page
    assert "npm install -g @anthropic-ai/claude-code" in page
    assert "static/code.js" not in page


def test_code_page_mentions_missing_optional_tools(client, installed, projects):
    installed.add("tmux")
    page = client.get("/code/").data.decode()
    assert "job-form" in page
    assert "Not installed (optional)" in page and "tmux" in page


def response_ok(response):
    return response.status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/code/api/jobs"),
        ("post", "/code/api/jobs"),
        ("get", "/code/api/accounts/details"),
        ("post", "/code/api/accounts/create"),
        ("delete", "/code/api/accounts/work"),
        ("get", "/code/api/context"),
        ("post", "/code/api/context"),
    ],
)
def test_code_apis_need_login(anonymous, method, path):
    response = getattr(anonymous, method)(path)
    assert response.status_code == 401


def test_code_page_needs_login(anonymous):
    response = anonymous.get("/code/")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


# ── Accounts and projects ────────────────────────────────────────────


def test_accounts_and_projects(client, projects):
    accounts = client.get("/code/api/accounts").get_json()
    assert [a["name"] for a in accounts] == ["personal", "work"]
    assert accounts[0]["platform"] == "bitbucket"  # no gh/glab login yet
    assert client.get("/code/api/projects/personal").get_json() == ["api"]
    assert client.get("/code/api/projects/work").get_json() == []


def test_projects_reject_unsafe_account(client, projects):
    assert client.get("/code/api/projects/..").status_code in (400, 404)
    assert client.get("/code/api/projects/.hidden").status_code == 400


def test_account_details(client, projects, home):
    (home / ".claude-personal").mkdir()
    (home / ".claude-personal" / ".credentials.json").write_text("{}")
    details = {a["name"]: a for a in client.get("/code/api/accounts/details").get_json()}
    assert details["personal"]["claude_ok"] is True
    assert details["personal"]["project_count"] == 1
    assert details["work"]["claude_ok"] is False


def test_create_account(client, projects, home):
    response = client.post(
        "/code/api/accounts/create", json={"name": "Client-1", "platform": "gitlab"}
    )
    assert response.get_json()["name"] == "client-1"
    assert (projects / "client-1").is_dir()
    assert (home / ".config" / "glab-client-1").is_dir()
    assert response.get_json()["platform"] == "gitlab"


def test_remove_account(client, projects, home):
    for folder in (".claude-work", ".config/gh-work", ".config/glab-work"):
        (home / folder).mkdir(parents=True)
    (projects / "work" / ".DS_Store").write_text("")
    response = client.delete("/code/api/accounts/work")
    assert response.status_code == 200
    assert not (projects / "work").exists()
    assert not any(
        (home / p).exists() for p in (".claude-work", ".config/gh-work", ".config/glab-work")
    )


def test_remove_account_keeps_projects(client, projects, home):
    (home / ".claude-personal").mkdir()
    response = client.delete("/code/api/accounts/personal")
    assert response.status_code == 409
    assert (projects / "personal" / "api" / "tasks.md").exists()
    assert (home / ".claude-personal").is_dir()


@pytest.mark.parametrize("name", ["..", "nobody"])
def test_remove_unknown_account(client, projects, name):
    assert client.delete(f"/code/api/accounts/{name}").status_code == 404


@pytest.mark.parametrize("name", ["", "../evil", "a/b", "-x", "a b"])
def test_create_account_rejects_bad_names(client, projects, home, name):
    response = client.post("/code/api/accounts/create", json={"name": name})
    assert response.status_code == 400
    assert not any((home / ".config").glob("*evil*"))


def test_source_control_login_needs_a_known_account(client, projects):
    response = client.post(
        "/code/api/accounts/../auth/sc", json={"token": "t", "platform": "github"}
    )
    assert response.status_code == 404
    response = client.post(
        "/code/api/accounts/nobody/auth/sc", json={"token": "t", "platform": "github"}
    )
    assert response.status_code == 404
    response = client.post(
        "/code/api/accounts/work/auth/sc", json={"token": "", "platform": "github"}
    )
    assert response.status_code == 400


def test_source_control_login_saves_checked_token(client, projects, home, monkeypatch):
    saved = []
    monkeypatch.setattr(
        web.platforms, "save_source_control_login", lambda *args: saved.append(args)
    )
    response = client.post(
        "/code/api/accounts/work/auth/sc", json={"token": "abc", "platform": "github"}
    )
    assert response.status_code == 200
    assert saved == [("work", "github", "abc", "")]


def test_repos_errors_are_reported(client, projects, monkeypatch):
    def fail(account):
        raise web.platforms.RepoListError("no login")

    monkeypatch.setattr(web.platforms, "list_repos", fail)
    response = client.get("/code/api/repos/personal")
    assert response.status_code == 502
    assert response.get_json()["error"] == "no login"


# ── Prompts and remembered options ───────────────────────────────────


def test_prompt_context_save_and_reset(client, settings):
    defaults = client.get("/code/api/context").get_json()
    assert "CORRECTNESS" in defaults["agent_quality_requirements"]
    client.post(
        "/code/api/context",
        json={"agent_quality_requirements": "be tidy", "review_instructions": "be kind"},
    )
    assert client.get("/code/api/context").get_json()["agent_quality_requirements"] == "be tidy"
    saved = json.loads((settings.data_dir / "code" / "prompt_context.json").read_text())
    assert saved["review_instructions"] == "be kind"

    # Resetting one section leaves the other alone.
    reset = client.post("/code/api/context/reset", json={"section": "agent_quality_requirements"})
    assert reset.get_json()["agent_quality_requirements"] == defaults["agent_quality_requirements"]
    assert reset.get_json()["review_instructions"] == "be kind"


def test_run_config(client, settings):
    assert client.get("/code/api/run-config").get_json() == {}
    path = settings.data_dir / "code" / "run_config.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"model": "m:1"}')
    assert client.get("/code/api/run-config").get_json() == {"model": "m:1"}


# ── Starting jobs ────────────────────────────────────────────────────

JOB = {"account": "personal", "project": "api", "model": "qwen3:8b", "prompt": "add a test"}


def test_start_job_builds_the_conduct_command(client, installed, projects, started, settings):
    response = client.post("/code/api/jobs", json={**JOB, "no_pr": True, "agents": 3})
    assert response.status_code == 200
    cmd, details = started[0]
    assert cmd[0] == "env"
    assert f"HOOTY_DATA_DIR={settings.data_dir.resolve()}" in cmd
    assert "OLLAMA_BASE=http://localhost:11434" in cmd
    conduct = cmd[cmd.index("conduct") + 1 :]
    assert conduct[:2] == ["--source", "prompt:add a test"]
    assert conduct[conduct.index("--project-dir") + 1] == str(projects / "personal" / "api")
    assert conduct[conduct.index("--agents") + 1] == "3"
    assert conduct[conduct.index("--model") + 1] == "qwen3:8b"
    assert "--no-pr" in conduct and "--dry-run" not in conduct
    assert details == {
        "project": "api",
        "account": "personal",
        "mode": "task",
        "source_summary": "prompt: add a test",
    }


def test_start_job_from_file_and_issue(client, installed, projects, started):
    client.post("/code/api/jobs", json={**JOB, "source_type": "file", "task_file": "tasks.md"})
    client.post("/code/api/jobs", json={**JOB, "source_type": "github", "issue_number": "7"})
    client.post("/code/api/jobs", json={**JOB, "source_type": "github"})
    sources = [cmd[cmd.index("--source") + 1] for cmd, _ in started]
    assert sources == [
        f"file:{(projects / 'personal/api/tasks.md').resolve()}",
        "github:7",
        "github",
    ]


def test_start_plan_job(client, installed, projects, started):
    body = {**JOB, "mode": "plan", "plan_output": "both", "plan_prompt": "auth", "no_pr": True}
    client.post("/code/api/jobs", json=body)
    cmd, _ = started[0]
    assert cmd[cmd.index("--source") + 1] == "both-plan:auth"
    assert cmd[cmd.index("--agents") + 1] == "1"
    assert "--model" not in cmd and "--no-pr" not in cmd


@pytest.mark.parametrize(
    "changes",
    [
        {"account": "../personal"},
        {"account": "nobody"},
        {"project": "../work"},
        {"project": "../../etc"},
        {"project": "missing"},
        {"project": ""},
        {"source_type": "file", "task_file": "../../secret.md"},
        {"source_type": "file", "task_file": "/etc/hosts"},
        {"source_type": "file", "task_file": "nope.md"},
        {"source_type": "github", "issue_number": "1; rm -rf ~"},
        {"source_type": "bogus"},
        {"prompt": "  "},
        {"model": "--dangerous"},
        {"agents": 99},
        {"agents": "many"},
        {"no_claude": True},  # needs a senior model
        {"mode": "plan", "plan_prompt": ""},
    ],
)
def test_start_job_rejects_bad_requests(client, installed, projects, started, changes):
    response = client.post("/code/api/jobs", json={**JOB, **changes})
    assert response.status_code == 400
    assert started == []


def test_start_job_needs_claude_unless_local_only(client, installed, projects, started):
    installed.add("claude")
    assert client.post("/code/api/jobs", json=JOB).status_code == 400
    local = {**JOB, "no_claude": True, "senior_model": "qwen3:8b"}
    assert client.post("/code/api/jobs", json=local).status_code == 200


# ── Job routes ───────────────────────────────────────────────────────


@pytest.fixture
def finished_job(app, tmp_path):
    runner = app.extensions["hooty_code"].runner
    runner.tmux = None
    job = runner.start(["bash", "-c", "echo hello"], project="api", account="personal")
    list(runner.follow(job["id"], poll=0.05))
    return job


def test_job_list_log_and_delete(client, finished_job):
    job_id = finished_job["id"]
    assert [j["id"] for j in client.get("/code/api/jobs").get_json()] == [job_id]
    assert client.get(f"/code/api/jobs/{job_id}").get_json()["status"] == "done"
    assert client.get(f"/code/api/jobs/{job_id}/log").data.decode() == "hello"
    assert client.delete(f"/code/api/jobs/{job_id}").status_code == 200
    assert client.get(f"/code/api/jobs/{job_id}").status_code == 404


def test_job_stream(client, finished_job):
    body = client.get(f"/code/api/jobs/{finished_job['id']}/stream").data.decode()
    events = [json.loads(line[6:]) for line in body.split("\n\n") if line.startswith("data: ")]
    assert events == [{"line": "hello"}, {"done": True, "exit_code": 0}]


def test_stop_and_retry(client, finished_job, app):
    job_id = finished_job["id"]
    assert client.post(f"/code/api/jobs/{job_id}/stop").status_code == 400  # not running
    retried = client.post(f"/code/api/jobs/{job_id}/retry").get_json()
    assert retried["retried_from"] == job_id
    runner = app.extensions["hooty_code"].runner
    list(runner.follow(retried["id"], poll=0.05))


@pytest.mark.parametrize("job_id", ["..", "..%2F..%2Fhooty", "not-a-job", "20260101-120000-zzzz"])
def test_unknown_or_unsafe_job_ids(client, job_id):
    assert client.get(f"/code/api/jobs/{job_id}").status_code == 404
    assert client.delete(f"/code/api/jobs/{job_id}").status_code == 404


# ── New projects ─────────────────────────────────────────────────────


def test_create_project_without_remote(client, projects):
    response = client.post("/code/api/projects/create", json={"name": "new-app", "account": "work"})
    body = response.data.decode()
    assert '"ok": true' in body
    project = projects / "work" / "new-app"
    assert (project / "README.md").read_text() == "# new-app\n"
    assert (project / ".git").is_dir()


@pytest.mark.parametrize("name", ["../escape", "", "a/b"])
def test_create_project_rejects_bad_names(client, projects, name):
    response = client.post("/code/api/projects/create", json={"name": name, "account": "work"})
    assert response.status_code == 400


@pytest.mark.parametrize("repo", ["", "noslash", "a/../b", "a/b/c", "owner/..", "-x/y"])
def test_clone_rejects_bad_repos(client, projects, repo):
    response = client.post("/code/api/projects/clone", json={"account": "work", "repo": repo})
    assert response.status_code == 400
