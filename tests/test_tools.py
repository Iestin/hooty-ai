import pytest

from hooty_ai.tools.calc import evaluate

# ── Calculator ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("2 + 3 * 4", "2 + 3 * 4 = 14"),
        ("2**10 / 4", "2**10 / 4 = 256"),
        ("sqrt(144)", "sqrt(144) = 12"),
        ("round(pi, 2)", "round(pi, 2) = 3.14"),
    ],
)
def test_calculator_valid(expr, expected):
    assert evaluate(expr) == expected


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('echo hi')",
        "().__class__.__bases__",
        "open('/etc/passwd')",
        "2 ** 100000",
        "'a' * 10",
        "1 / 0",
        "",
    ],
)
def test_calculator_rejects_unsafe_or_invalid(expr):
    assert "Error" in evaluate(expr)


# ── File access ───────────────────────────────────────────────────────


def test_reads_file_inside_allowed_dir(toolbox, allowed_dir):
    (allowed_dir / "notes.txt").write_text("hello notes")
    assert "hello notes" in toolbox.run("read_file", {"path": str(allowed_dir / "notes.txt")})


def test_blocks_file_outside_allowed_dir(toolbox):
    assert "outside allowed" in toolbox.run("read_file", {"path": "/etc/passwd"})


def test_blocks_dotdot_traversal(toolbox, allowed_dir):
    (allowed_dir.parent / "secret.txt").write_text("top secret")
    result = toolbox.run("read_file", {"path": str(allowed_dir / ".." / "secret.txt")})
    assert "top secret" not in result


def test_blocks_symlink_escape(toolbox, allowed_dir):
    (allowed_dir.parent / "secret.txt").write_text("top secret")
    (allowed_dir / "link.txt").symlink_to(allowed_dir.parent / "secret.txt")
    assert "top secret" not in toolbox.run("read_file", {"path": str(allowed_dir / "link.txt")})


def test_skips_binary_files(toolbox, allowed_dir):
    (allowed_dir / "pic.png").write_bytes(b"\x89PNG")
    assert "Binary file" in toolbox.run("read_file", {"path": str(allowed_dir / "pic.png")})


def test_lists_directory(toolbox, allowed_dir):
    (allowed_dir / "notes.txt").write_text("x")
    assert "notes.txt" in toolbox.run("list_files", {"path": str(allowed_dir)})


# ── Memory ────────────────────────────────────────────────────────────


def test_memory_store_update_delete(toolbox):
    toolbox.run("memory_store", {"key": "units", "value": "metric"})
    toolbox.run("memory_store", {"key": "units", "value": "imperial"})
    assert [m["value"] for m in toolbox.ctx.memory.all()] == ["imperial"]
    assert "imperial" in toolbox.run("memory_search", {"query": "units"})
    toolbox.run("memory_delete", {"key": "units"})
    assert toolbox.ctx.memory.all() == []


def test_memory_rejects_empty_key(toolbox):
    assert "Error" in toolbox.run("memory_store", {"key": " ", "value": "x"})


# ── ToolBox: how model tool calls are handled ─────────────────────────


def test_unknown_tool(toolbox):
    assert "does not exist" in toolbox.run("launch_rocket", {})


def test_arguments_as_json_string(toolbox):
    assert toolbox.run("calculate", '{"expression": "6*7"}') == "6*7 = 42"


def test_missing_required_argument(toolbox):
    assert "missing required" in toolbox.run("calculate", {})


def test_casts_numeric_strings(toolbox, allowed_dir):
    (allowed_dir / "big.txt").write_text("x" * 2000)
    result = toolbox.run("read_file", {"path": str(allowed_dir / "big.txt"), "max_chars": "600"})
    assert "first 600 chars" in result


def test_python_is_off_by_default(toolbox):
    assert "python_execute" not in [t.name for t in toolbox.enabled()]
    assert "does not exist" in toolbox.run("python_execute", {"code": "print(1)"})


def test_python_runs_when_enabled(toolbox):
    toolbox.ctx.settings._values["python"]["enabled"] = True
    assert "Output:\n42" in toolbox.run("python_execute", {"code": "print(6 * 7)"})
