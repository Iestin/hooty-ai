"""Code pipeline: local agents, their output, and keeping their writes inside the project."""

import asyncio
import json

import httpx
import pytest

from hooty_ai.code import agents
from hooty_ai.code.console import ConductError
from hooty_ai.code.paths import UnsafePathError, is_valid_name, resolve_inside
from hooty_ai.code.planning import Plan, Subtask, TaskSource

# ── Path safety ──────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["src/a.py", "a.py", "./src/../b.py", "deep/er/c.txt"])
def test_resolve_inside_accepts_project_paths(tmp_path, path):
    assert resolve_inside(tmp_path, path).is_relative_to(tmp_path.resolve())


@pytest.mark.parametrize("path", ["../x.py", "src/../../x.py", "/etc/passwd", "", ".", "a\0b"])
def test_resolve_inside_rejects_escapes(tmp_path, path):
    with pytest.raises(UnsafePathError):
        resolve_inside(tmp_path, path)


def test_resolve_inside_rejects_symlinks_out(tmp_path):
    project, outside = tmp_path / "project", tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (project / "link").symlink_to(outside)
    with pytest.raises(UnsafePathError):
        resolve_inside(project, "link/x.py")


@pytest.mark.parametrize("name", ["personal", "my-api", "My_App.v2", "a"])
def test_valid_names(name):
    assert is_valid_name(name)


@pytest.mark.parametrize("name", ["", "..", "../x", "a/b", ".hidden", "-rf", "a..b", "x" * 101])
def test_invalid_names(name):
    assert not is_valid_name(name)


# ── Reading agent output ─────────────────────────────────────────────


def test_extract_marker_inside_fence():
    output = "```python\n[FILE: src/a.py]\nprint(1)\n```\n```js\n[FILE: b.js]\nx()\n```"
    assert agents.extract_files_from_agent_output(output, []) == {
        "src/a.py": "print(1)",
        "b.js": "x()",
    }


def test_extract_marker_before_fence():
    output = "[FILE: src/a.py]\n```python\nprint(1)\n```"
    assert agents.extract_files_from_agent_output(output, ["src/a.py"]) == {"src/a.py": "print(1)"}


def test_extract_comment_marker():
    output = "```python\n# [FILE: a.py]\nprint(1)\n```"
    assert agents.extract_files_from_agent_output(output, []) == {"a.py": "print(1)"}


def test_extract_by_expected_name_on_first_line():
    output = "```python\n# src/app/main.py\nprint(1)\n```"
    files = agents.extract_files_from_agent_output(output, ["src/app/main.py"])
    assert files == {"src/app/main.py": "print(1)"}


def test_extract_single_block_for_single_file():
    output = "Here you go:\n```\nhello\n```"
    assert agents.extract_files_from_agent_output(output, ["a.txt"]) == {"a.txt": "hello"}
    assert agents.extract_files_from_agent_output(output, ["a.txt", "b.txt"]) == {}


def test_has_syntax_error():
    assert agents.has_syntax_error("def x(:\n", "a.py").startswith("SyntaxError in a.py")
    assert agents.has_syntax_error("x = 1\n", "a.py") is None
    assert agents.has_syntax_error("def x(:", "a.js") is None


# ── Writing files ────────────────────────────────────────────────────


def test_write_project_files_stays_inside(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    files = {"src/ok.py": "1", "../escape.py": "2", "/tmp/abs.py": "3", "bad\nname": "4"}
    written = agents.write_project_files(project, files, "Agent 1")
    assert written == ["src/ok.py"]
    assert (project / "src/ok.py").read_text() == "1"
    assert not (tmp_path / "escape.py").exists()


def test_write_project_files_only_writes_assigned_files(tmp_path):
    written = agents.write_project_files(
        tmp_path, {"a.py": "1", "b.py": "2"}, "Agent 1", allowed=["a.py"]
    )
    assert written == ["a.py"]
    assert not (tmp_path / "b.py").exists()


def test_assigned_but_escaping_path_is_still_refused(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    agents.write_project_files(project, {"../x.py": "1"}, "Agent 1", allowed=["../x.py"])
    assert not (tmp_path / "x.py").exists()


def test_context_files_are_read_only_from_the_project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.py").write_text("print(1)")
    (tmp_path / "secret.txt").write_text("s3cret")
    text = agents.read_context_files(project, ["a.py", "../secret.txt", "new.py"])
    assert "print(1)" in text
    assert "s3cret" not in text
    assert "outside the project" in text
    assert "does not exist yet" in text


# ── Talking to Ollama ────────────────────────────────────────────────


def ollama_transport(answer: str, models=("m:1",), down=False):
    """A fake Ollama: /api/generate streams `answer` in two chunks."""

    def handle(request: httpx.Request) -> httpx.Response:
        if down:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m} for m in models]})
        if request.url.path == "/api/show":
            model = json.loads(request.content)["model"]
            return httpx.Response(200 if model in models else 404, json={})
        if request.url.path == "/api/generate":
            half = len(answer) // 2
            lines = [
                {"response": answer[:half], "done": False},
                {"response": answer[half:], "done": True},
            ]
            return httpx.Response(200, content="".join(json.dumps(x) + "\n" for x in lines))
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def run_agents(project, plan, transport, model="m:1"):
    return asyncio.run(
        agents.run_all_agents(
            plan,
            project,
            TaskSource("prompt", "do it"),
            model,
            2,
            "http://ollama.test",
            "be good",
            transport=transport,
        )
    )


def test_run_senior_model_streams_answer():
    answer = agents.run_senior_model(
        "hi", "m:1", "http://ollama.test", transport=ollama_transport("hello world")
    )
    assert answer == "hello world"


def test_run_senior_model_returns_none_when_down():
    transport = ollama_transport("", down=True)
    assert agents.run_senior_model("hi", "m:1", "http://ollama.test", transport=transport) is None


def test_agents_write_their_files(tmp_path):
    plan = Plan(
        "b", [Subtask(1, "make a", ["a.py"], []), Subtask(2, "hard", ["c.py"], [], "complex")]
    )
    answer = "```python\n[FILE: a.py]\nx = 1\n```"
    results = run_agents(tmp_path, plan, ollama_transport(answer))
    assert [(s.id, s.status) for s in results] == [(1, "done")]
    assert (tmp_path / "a.py").read_text() == "x = 1"
    assert not (tmp_path / "c.py").exists()  # complex subtasks are left for the reviewer


def test_agent_cannot_write_outside_the_project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    plan = Plan("b", [Subtask(1, "sneaky", ["../evil.py"], [])])
    run_agents(project, plan, ollama_transport("```python\n[FILE: ../evil.py]\nx = 1\n```"))
    assert not (tmp_path / "evil.py").exists()


def test_agent_without_files_fails_after_retry(tmp_path):
    plan = Plan("b", [Subtask(1, "a", ["a.py"], []), Subtask(2, "b", ["b.py"], [])])
    results = run_agents(tmp_path, plan, ollama_transport("I can't do that."))
    assert {s.status for s in results} == {"failed"}
    assert all(s.retries == 1 for s in results)


def test_unreachable_ollama_names_the_configured_url(tmp_path, capsys):
    plan = Plan("b", [Subtask(1, "a", ["a.py"], [])])
    with pytest.raises(ConductError):
        run_agents(tmp_path, plan, ollama_transport("", down=True))
    out = capsys.readouterr().out
    assert "http://ollama.test" in out
    assert "11434" not in out


def test_missing_model_lists_installed_ones(tmp_path, capsys):
    plan = Plan("b", [Subtask(1, "a", ["a.py"], [])])
    with pytest.raises(ConductError):
        run_agents(tmp_path, plan, ollama_transport("", models=("other:1",)), model="m:1")
    assert "other:1" in capsys.readouterr().out


def generate_failure_transport(status: int, content: str):
    """A fake Ollama that has model m:1 but answers /api/generate with this status and body."""
    healthy = ollama_transport("")

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/generate":
            return httpx.Response(status, content=content)
        return healthy.handle_request(request)

    return httpx.MockTransport(handle)


def test_senior_model_shows_ollamas_error_message(capsys):
    body = json.dumps({"error": "model requires 33.4 GiB but only 17.3 GiB are available"})
    transport = generate_failure_transport(500, body)
    assert agents.run_senior_model("p", "m:1", "http://ollama.test", transport=transport) is None
    out = capsys.readouterr().out
    assert "Ollama 500: model requires 33.4 GiB but only 17.3 GiB are available" in out
    assert "developer.mozilla.org" not in out


def test_senior_model_shows_error_sent_mid_stream(capsys):
    lines = [{"response": "partial", "done": False}, {"error": "out of memory"}]
    transport = generate_failure_transport(200, "".join(json.dumps(x) + "\n" for x in lines))
    assert agents.run_senior_model("p", "m:1", "http://ollama.test", transport=transport) is None
    assert "Senior model error: out of memory" in capsys.readouterr().out


def test_senior_model_error_without_json_body_shows_raw_text(capsys):
    transport = generate_failure_transport(502, "Bad Gateway")
    assert agents.run_senior_model("p", "m:1", "http://ollama.test", transport=transport) is None
    assert "Ollama 502: Bad Gateway" in capsys.readouterr().out


def test_agent_shows_ollamas_error_message(tmp_path, capsys):
    plan = Plan("b", [Subtask(1, "a", ["a.py"], [])])
    transport = generate_failure_transport(500, json.dumps({"error": "model not loaded"}))
    results = run_agents(tmp_path, plan, transport)
    assert [s.status for s in results] == ["failed"]
    assert "Agent 1 error: Ollama 500: model not loaded" in capsys.readouterr().out
