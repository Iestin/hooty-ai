"""Code's coding chat: project chats, project tools, and keeping both away from other chats."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hooty_ai.code import chat_tools
from hooty_ai.tools import MemoryStore, ToolContext

PROJECT_TOOL_NAMES = {
    "list_directory",
    "search_code",
    "write_file",
    "edit_file",
    "git_status",
    "git_diff",
    "git_commit",
    "run_command",
}


@pytest.fixture(autouse=True)
def no_titles(monkeypatch):
    """No background title requests, so the scripted replies go to the messages we send."""
    from hooty_ai import chat_app

    monkeypatch.setattr(chat_app, "_title_in_background", lambda *args: None)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def project(home) -> Path:
    """~/projects/personal/demo: a git repo with a README and a src/ folder."""
    folder = home / "projects" / "personal" / "demo"
    (folder / "src").mkdir(parents=True)
    (folder / "README.md").write_text("# Demo\nHello project\n")
    (folder / "src" / "app.py").write_text("def greet():\n    return 'hi'\n")
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "user.email", "t@example.com")
    git(folder, "config", "user.name", "Test")
    git(folder, "add", ".")
    git(folder, "commit", "-q", "-m", "init")
    return folder


@pytest.fixture
def outside(tmp_path) -> Path:
    secret = tmp_path / "outside" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text("TOP SECRET needle\n")
    return secret


@pytest.fixture
def toolbox(settings, tmp_path, project):
    def build(allow_commands: bool = False):
        from hooty_ai.knowledge import KnowledgeBase

        base = ToolContext(
            settings, MemoryStore(tmp_path / "m.json"), KnowledgeBase(tmp_path / "k.db")
        )
        return chat_tools.project_toolbox(base, project, allow_commands)

    return build


def events(response) -> list[dict]:
    lines = response.get_data(as_text=True).split("\n\n")
    return [json.loads(line[6:]) for line in lines if line.startswith("data: ")]


def offered(ollama, index: int = 0) -> set[str]:
    return {t["function"]["name"] for t in ollama.chat_requests()[index].get("tools", [])}


def new_project_chat(client, model="qwen3:8b", project="demo") -> str:
    body = {"model": model, "project": {"account": "personal", "project": project}}
    response = client.post("/chat/api/chats", json=body)
    assert response.status_code == 200, response.get_json()
    return response.get_json()["id"]


def send(client, chat_id, text, **form):
    data = {"content": text, "model": form.pop("model", "qwen3:8b"), **form}
    response = client.post(f"/chat/api/chats/{chat_id}/message", data=data)
    response.get_data()
    return response


# ── Confinement ──────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["../outside/secret.txt", "/etc/passwd", "../../..", "a\0b"])
def test_read_file_stays_in_the_project(toolbox, path):
    result = toolbox().run("read_file", {"path": path})
    assert result.startswith("Error") and "SECRET" not in result


def test_symlinks_out_of_the_project_are_refused(toolbox, project, outside):
    (project / "link.txt").symlink_to(outside)
    (project / "linkdir").symlink_to(outside.parent, target_is_directory=True)
    box = toolbox()
    assert "outside the project" in box.run("read_file", {"path": "link.txt"})
    assert "outside the project" in box.run("read_file", {"path": "linkdir/secret.txt"})
    assert "outside the project" in box.run("list_directory", {"path": "linkdir"})
    assert "outside the project" in box.run(
        "write_file", {"path": "linkdir/new.txt", "content": "x"}
    )
    assert not (outside.parent / "new.txt").exists()
    assert "No matches" in box.run("search_code", {"pattern": "needle"})


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("list_directory", {"path": ".."}),
        ("search_code", {"pattern": "x", "path": "/"}),  # "/" means the project root: allowed
        ("write_file", {"path": "../escape.txt", "content": "x"}),
        ("write_file", {"path": "/tmp/escape.txt", "content": "x"}),
        ("edit_file", {"path": "../outside/secret.txt", "old_string": "T", "new_string": "X"}),
        ("git_diff", {"path": "../outside"}),
        ("git_commit", {"message": "m", "files": ["../outside/secret.txt"]}),
    ],
)
def test_paths_outside_are_refused(toolbox, outside, tool, args):
    result = toolbox().run(tool, args)
    if tool == "search_code":
        assert "SECRET" not in result
    else:
        assert "outside the project" in result
    assert outside.read_text() == "TOP SECRET needle\n"


def test_git_folder_is_read_only(toolbox, project):
    result = toolbox().run("write_file", {"path": ".git/hooks/pre-commit", "content": "x"})
    assert result.startswith("Error")
    assert not (project / ".git" / "hooks" / "pre-commit").exists()


# ── File tools ───────────────────────────────────────────────────────


def test_read_list_search(toolbox):
    box = toolbox()
    assert "    2  Hello project" in box.run("read_file", {"path": "README.md"})
    listing = box.run("list_directory", {})
    assert "src/" in listing and "README.md" in listing and ".git" not in listing
    assert "src/app.py:2:" in box.run("search_code", {"pattern": "return 'hi'"})
    assert "src/app.py:1:" in box.run("search_code", {"pattern": r"def \w+", "regex": "true"})
    assert box.run("search_code", {"pattern": "greet", "glob": "*.md"}).startswith("No matches")


def test_write_and_edit(toolbox, project):
    box = toolbox()
    assert box.run("write_file", {"path": "docs/notes.md", "content": "a\nb\n"}).startswith(
        "Wrote docs/notes.md"
    )
    assert (project / "docs" / "notes.md").read_text() == "a\nb\n"
    result = box.run(
        "edit_file", {"path": "src/app.py", "old_string": "'hi'", "new_string": "'hello'"}
    )
    assert result.startswith("Edited")
    assert "'hello'" in (project / "src" / "app.py").read_text()
    (project / "dup.txt").write_text("x x x")
    assert "3 times" in box.run(
        "edit_file", {"path": "dup.txt", "old_string": "x", "new_string": "y"}
    )
    box.run(
        "edit_file",
        {"path": "dup.txt", "old_string": "x", "new_string": "y", "replace_all": True},
    )
    assert (project / "dup.txt").read_text() == "y y y"


# ── Git tools (real git in a temp repo) ──────────────────────────────


def test_git_status_diff_commit(toolbox, project):
    box = toolbox()
    assert "main" in box.run("git_status", {})
    (project / "README.md").write_text("# Demo\nChanged\n")
    (project / "new.txt").write_text("new\n")
    status = box.run("git_status", {})
    assert "README.md" in status and "new.txt" in status
    assert "+Changed" in box.run("git_diff", {})
    assert "+Changed" in box.run("git_diff", {"path": "README.md"})
    assert box.run("git_diff", {"staged": True}) == "No changes."
    result = box.run("git_commit", {"message": "Update readme", "files": ["README.md"]})
    assert "Update readme" in result
    assert git(project, "log", "-1", "--format=%s") == "Update readme"
    assert "new.txt" in git(project, "status", "--porcelain")  # only README was committed
    box.run("git_commit", {"message": "Add the rest"})
    assert git(project, "status", "--porcelain") == ""


def test_git_commit_skips_hooks(toolbox, project):
    hook = project / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\ntouch hook-ran\nexit 1\n")
    hook.chmod(0o755)
    (project / "x.txt").write_text("x")
    assert "Error" not in toolbox().run("git_commit", {"message": "x"})
    assert not (project / "hook-ran").exists()


def test_git_diff_path_cannot_be_an_option(toolbox, project, tmp_path):
    target = tmp_path / "written.txt"
    toolbox().run("git_diff", {"path": f"--output={target}"})
    assert not target.exists()


# ── run_command ──────────────────────────────────────────────────────


def test_run_command_is_off_by_default(toolbox, project):
    box = toolbox()
    assert "run_command" not in {d["function"]["name"] for d in box.definitions()}
    assert "does not exist" in box.run("run_command", {"command": "touch made.txt"})
    assert not (project / "made.txt").exists()


def test_run_command_runs_without_a_shell(toolbox, project):
    result = toolbox(allow_commands=True).run("run_command", {"command": "echo hi; touch x"})
    assert result == "[exit 0]\nhi; touch x\n"
    assert not (project / "x").exists()
    assert (
        toolbox(True).run("run_command", {"command": "pwd"}).endswith(str(project.resolve()) + "\n")
    )


def test_run_command_times_out(toolbox, monkeypatch):
    monkeypatch.setattr(chat_tools, "COMMAND_TIMEOUT", 1)
    result = toolbox(True).run("run_command", {"command": "sleep 20"})
    assert result.startswith("[timed out after 1s]")


def test_run_command_caps_output_and_hides_secrets(toolbox, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    monkeypatch.setenv("HOOTY_DATA_DIR", "/secret/place")
    env = toolbox(True).run("run_command", {"command": "env"})
    assert "ghp_secret" not in env and "HOOTY_DATA_DIR" not in env and "PATH=" in env
    long = toolbox(True).run("run_command", {"command": "seq 1 100000"})
    assert len(long) < chat_tools.MAX_OUTPUT + 200 and "cut at" in long


def test_run_command_reports_bad_commands(toolbox):
    assert "could not run" in toolbox(True).run("run_command", {"command": "no-such-program-x"})
    assert "could not parse" in toolbox(True).run("run_command", {"command": "echo 'open"})


# ── Where the project tools are offered ──────────────────────────────


def test_not_offered_on_the_ollama_api(client, ollama):
    ollama.reply_text("ok")
    client.post(
        "/api/chat", json={"model": "qwen3:8b", "messages": [{"role": "user", "content": "hi"}]}
    )
    names = offered(ollama)
    assert names and not names & PROJECT_TOOL_NAMES


def test_not_offered_in_normal_chats(client, ollama):
    chat_id = client.post("/chat/api/chats", json={"model": "qwen3:8b"}).get_json()["id"]
    ollama.reply_text("ok")
    send(client, chat_id, "hi")
    assert not offered(ollama) & PROJECT_TOOL_NAMES
    response = client.patch(f"/chat/api/chats/{chat_id}", json={"allow_commands": True})
    assert response.status_code == 400


def test_project_chat_offers_project_tools(client, ollama, project):
    chat_id = new_project_chat(client)
    ollama.reply_text("ok")
    send(client, chat_id, "hi")
    names = offered(ollama)
    assert PROJECT_TOOL_NAMES - {"run_command"} <= names
    assert "run_command" not in names
    assert "calculate" in names  # the normal tools too
    system = ollama.chat_requests()[0]["messages"][0]["content"]
    assert "personal/demo" in system

    assert (
        client.patch(f"/chat/api/chats/{chat_id}", json={"allow_commands": True}).status_code == 200
    )
    ollama.reply_text("ok")
    send(client, chat_id, "again")
    assert "run_command" in offered(ollama, 1)


def test_project_chat_runs_tools_end_to_end(client, ollama, project):
    chat_id = new_project_chat(client)
    ollama.reply_tool_call("read_file", {"path": "README.md"})
    ollama.reply_text("It says hello.")
    evts = events(send(client, chat_id, "read the readme"))
    assert evts[0] == {"tool_call": {"name": "read_file", "args": {"path": "README.md"}}}
    assert "Hello project" in evts[1]["tool_result"]["result"]
    saved = client.get(f"/chat/api/chats/{chat_id}").get_json()
    assert saved["project"] == {"account": "personal", "project": "demo"}
    assert saved["messages"][-1]["tools"][0]["name"] == "read_file"


def test_commands_form_flag_only_for_project_chats(client, ollama, project):
    chat_id = client.post("/chat/api/chats", json={"model": "qwen3:8b"}).get_json()["id"]
    ollama.reply_text("ok")
    send(client, chat_id, "hi", allow_commands="true")
    assert "run_command" not in offered(ollama)
    assert client.get(f"/chat/api/chats/{chat_id}").get_json()["allow_commands"] is False


# ── Creating and listing project chats ───────────────────────────────


@pytest.mark.parametrize(
    "project",
    [
        {"account": "personal", "project": "missing"},
        {"account": "nobody", "project": "demo"},
        {"account": "personal", "project": ".."},
        {"account": "..", "project": "demo"},
        "personal/demo",
    ],
)
def test_project_must_exist(client, project, home):
    response = client.post("/chat/api/chats", json={"model": "m", "project": project})
    assert response.status_code in (400, 404)


def test_lists_are_filtered_by_project(client, project):
    (project.parent / "other").mkdir()
    normal = client.post("/chat/api/chats", json={"model": "m"}).get_json()["id"]
    demo = new_project_chat(client, "m")
    other = new_project_chat(client, "m", project="other")

    def ids(query=""):
        return {c["id"] for c in client.get("/chat/api/chats" + query).get_json()}

    assert ids() == {normal}
    assert ids("?scope=code") == {demo, other}
    assert ids("?scope=code&account=personal&project=demo") == {demo}
    assert client.get("/chat/api/chats?scope=code&account=..&project=x").status_code == 400


def test_search_is_filtered_by_project(client, ollama, project):
    normal = client.post("/chat/api/chats", json={"model": "gemma3:12b"}).get_json()["id"]
    demo = new_project_chat(client, "gemma3:12b")
    for chat_id in (normal, demo):
        ollama.reply_text("ok")
        send(client, chat_id, "zebra facts", model="gemma3:12b")
    assert [r["chat_id"] for r in client.get("/chat/api/chats/search?q=zebra").get_json()] == [
        normal
    ]
    found = client.get("/chat/api/chats/search?q=zebra&scope=code").get_json()
    assert [r["chat_id"] for r in found] == [demo]


def test_project_chat_fails_cleanly_when_folder_is_gone(client, ollama, project):
    chat_id = new_project_chat(client)
    project.rename(project.parent / "moved")
    response = send(client, chat_id, "hi")
    assert response.status_code == 404
    assert ollama.chat_requests() == []


# ── Pages ────────────────────────────────────────────────────────────


def test_code_chat_page(client, project, monkeypatch):
    from hooty_ai.code import paths

    monkeypatch.setattr(paths, "find_bin", lambda name: f"/bin/{name}")
    page = client.get("/code/chat").get_data(as_text=True)
    assert "code-chat" in page and 'id="project-account"' in page
    assert (
        'id="commands-toggle"' in page
        and "checked" not in page.split('id="commands-toggle"')[1][:40]
    )
    assert "static/chat.js" in page
    code_page = client.get("/code/").get_data(as_text=True)
    assert 'data-tab="chat"' in code_page and "/code/chat" in code_page


def test_normal_chat_page_has_no_project_controls(client):
    page = client.get("/chat/").get_data(as_text=True)
    assert "project-account" not in page and "commands-toggle" not in page
    assert "chat-page" in page and "code-chat" not in page


def test_code_chat_page_needs_login(anonymous):
    assert anonymous.get("/code/chat").status_code in (302, 401)
