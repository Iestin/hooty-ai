import pytest

import rules
import tools


@pytest.fixture
def allowed(tmp_path):
    """An allowed directory with one text file, and a secret file outside it."""
    root = tmp_path / "allowed"
    root.mkdir()
    (root / "notes.txt").write_text("hello notes")
    (tmp_path / "secret.txt").write_text("top secret")
    rules._rules["files"] = {"allowed_paths": [str(root)]}
    return root


def test_reads_file_inside_allowed_dir(allowed):
    assert "hello notes" in tools.read_file(str(allowed / "notes.txt"))


def test_blocks_file_outside_allowed_dir(allowed):
    assert "outside allowed directories" in tools.read_file("/etc/passwd")


def test_blocks_dotdot_traversal(allowed):
    result = tools.read_file(str(allowed / ".." / "secret.txt"))
    assert "top secret" not in result
    assert "outside allowed directories" in result


def test_blocks_symlink_escape(allowed):
    (allowed / "link.txt").symlink_to(allowed.parent / "secret.txt")
    assert "top secret" not in tools.read_file(str(allowed / "link.txt"))


def test_skips_binary_files(allowed):
    (allowed / "pic.png").write_bytes(b"\x89PNG")
    assert "Binary file" in tools.read_file(str(allowed / "pic.png"))


def test_lists_directory(allowed):
    assert "notes.txt" in tools.list_files(str(allowed))
