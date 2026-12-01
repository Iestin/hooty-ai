import pytest

import tools


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("what's the latest news on the election", True),
        ("who is the prime minister of Canada", True),
        ("write me a poem about the sea", False),
        ("refactor this code for me", False),
        ("hi", False),
    ],
)
def test_needs_search(message, expected):
    assert tools.needs_search(message) is expected


def test_needs_calculation_extracts_expression():
    assert tools.needs_calculation("what is 15 * 4?") == "15 * 4"


def test_needs_calculation_ignores_plain_text():
    assert tools.needs_calculation("tell me a story") is None


def test_extract_urls():
    assert tools.extract_urls("see https://example.com/a and http://x.org") == [
        "https://example.com/a",
        "http://x.org",
    ]


def test_extract_file_paths_needs_intent_for_absolute_paths():
    assert tools.extract_file_paths("read /Users/me/notes.txt") == ["/Users/me/notes.txt"]
    assert tools.extract_file_paths("I moved /Users/me/notes.txt") == []
    assert tools.extract_file_paths("~/todo.md is long") == ["~/todo.md"]
