"""Code pipeline: reading Claude's JSON, plans, and task sources."""

import pytest

from hooty_ai.code.console import ConductError
from hooty_ai.code.planning import (
    Plan,
    Subtask,
    check_no_overlap,
    extract_json,
    fix_invalid_json_escapes,
    parse_issue_source,
    parse_json_list,
    parse_plan,
    resolve_task_source,
)

PLAN = """Here's the plan:
```json
{"branch_name": "feature/x", "subtasks": [
  {"id": 1, "description": "A", "files_to_write": ["a.py"], "files_to_read": ["b.py"]},
  {"id": 2, "description": "B", "files_to_write": ["c.py"], "complexity": "complex"}
], "self_tasks": ["wire it up"]}
```"""


def test_extract_json_prefers_fenced_block():
    assert extract_json('noise {"a": 1} ```json\n{"b": 2}\n```') == {"b": 2}


def test_extract_json_finds_bare_object_and_array():
    assert extract_json('The answer is {"a": {"b": 1}} ok') == {"a": {"b": 1}}
    assert extract_json("Items: [1, 2, 3]") == [1, 2, 3]


def test_extract_json_repairs_invalid_escapes():
    # Models often copy regexes like \d into JSON strings, which isn't valid JSON.
    assert extract_json(r'{"pattern": "\d+\.\w"}') == {"pattern": r"d+.w"}


def test_fixing_escapes_keeps_valid_ones():
    text = r'{"path": "C:\\dir\\file", "line": "a\nb", "quote": "\"", "u": "\u00e9"}'
    assert fix_invalid_json_escapes(text) == text
    # An escaped backslash followed by a letter is valid and must survive as a pair.
    assert extract_json(r'{"re": "\\d"}') == {"re": "\\d"}


def test_extract_json_gives_none_for_no_json():
    assert extract_json("no json here") is None
    assert extract_json(None) is None


def test_parse_plan():
    plan = parse_plan(PLAN)
    assert plan.branch_name == "feature/x"
    assert [s.id for s in plan.subtasks] == [1, 2]
    assert plan.subtasks[0].files_to_read == ["b.py"]
    assert plan.subtasks[0].complexity == "standard"
    assert [s.id for s in plan.agent_subtasks] == [1]
    assert plan.self_tasks == ["wire it up"]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        '["a list", "not a plan"]',
        '{"subtasks": []}',  # no branch
        '{"branch_name": "x", "subtasks": [{"id": 1}]}',  # subtask without description
        '{"branch_name": 5, "subtasks": []}',
    ],
)
def test_parse_plan_rejects_bad_plans(text):
    assert parse_plan(text) is None


def test_parse_plan_accepts_a_lone_file_name():
    plan = parse_plan(
        '{"branch_name": "b", '
        '"subtasks": [{"id": 1, "description": "d", "files_to_write": "a.py"}]}'
    )
    assert plan.subtasks[0].files_to_write == ["a.py"]


def test_check_no_overlap():
    plan = Plan(
        "b",
        [
            Subtask(1, "one", ["a.py", "b.py"], []),
            Subtask(2, "two", ["b.py"], []),
            Subtask(3, "three", ["c.py"], []),
        ],
    )
    assert check_no_overlap(plan) == ["File 'b.py' assigned to both subtask 1 and subtask 2"]
    assert check_no_overlap(Plan("b", [Subtask(1, "x", ["a.py"], [])])) == []


def test_parse_json_list():
    assert parse_json_list('```json\n[{"title": "a"}]\n```') == [{"title": "a"}]
    assert parse_json_list('{"title": "a"}') is None
    assert parse_json_list("nope") is None


def test_resolve_prompt_and_plan_sources(tmp_path):
    assert resolve_task_source("prompt: fix it ", tmp_path).description == "fix it"
    task = resolve_task_source("both-plan:build auth", tmp_path)
    assert (task.kind, task.description) == ("both-plan", "build auth")


def test_resolve_file_source_relative_to_project(tmp_path):
    (tmp_path / "tasks.md").write_text("  Do the thing \n")
    assert resolve_task_source("file:tasks.md", tmp_path).description == "Do the thing"


@pytest.mark.parametrize("source", ["prompt:  ", "file:", "file:missing.md", "nonsense", "file:."])
def test_bad_sources_stop_the_run(tmp_path, source):
    with pytest.raises(ConductError):
        resolve_task_source(source, tmp_path)


def test_parse_issue_source():
    assert parse_issue_source("github") is None
    assert parse_issue_source("github:42") == 42
    for bad in ("github:x", "github:0", "github:-3"):
        with pytest.raises(ConductError):
            parse_issue_source(bad)
