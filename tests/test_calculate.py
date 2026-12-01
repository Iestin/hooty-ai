import pytest

import tools


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("2 + 3 * 4", "2 + 3 * 4 = 14"),
        ("2**10 / 4", "2**10 / 4 = 256"),
        ("sqrt(144)", "sqrt(144) = 12"),
        ("round(pi, 2)", "round(pi, 2) = 3.14"),
    ],
)
def test_valid_math(expr, expected):
    assert tools.calculate(expr) == expected


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('echo hi')",
        "().__class__.__bases__",
        "open('/etc/passwd')",
        "2 ** 100000",  # would hang / eat memory
        "'a' * 10",
        "1 / 0",
        "",
    ],
)
def test_rejects_unsafe_or_invalid(expr):
    assert "Error" in tools.calculate(expr)
