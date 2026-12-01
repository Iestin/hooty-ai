import pytest

from hooty_ai import enhance


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("what's the latest news on the election", True),
        ("who is the prime minister of Canada", True),
        ("what's the weather tomorrow", True),
        ("search for vegan lasagna recipes", True),
        ("what is a closure in python?", False),  # used to trigger a search
        ("how many legs does a spider have?", False),
        ("write me a poem about the latest trends", False),
        ("hi", False),
    ],
)
def test_needs_search(message, expected):
    assert enhance.needs_search(message) is expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("what is 15 * 4?", "15 * 4"),
        ("(2+3)^2 please", "(2+3)**2"),
        ("is 10 - 3 seven?", "10 - 3"),
        ("my birthday is 2026-12-01", None),
        ("it takes 3-5 days", None),
        ("tell me a story", None),
    ],
)
def test_find_expression(message, expected):
    assert enhance.find_expression(message) == expected


def test_find_urls():
    assert enhance.find_urls("see https://example.com/a and http://x.org") == [
        "https://example.com/a",
        "http://x.org",
    ]


def test_find_paths_requires_intent():
    assert enhance.find_paths("read ~/notes/todo.md") == ["~/notes/todo.md"]
    assert enhance.find_paths("I moved ~/notes/todo.md yesterday") == []


def test_find_paths_handles_any_absolute_path_but_not_urls():
    assert enhance.find_paths("show /private/tmp/a.txt") == ["/private/tmp/a.txt"]
    assert enhance.find_paths("open https://example.com/a/b") == []
