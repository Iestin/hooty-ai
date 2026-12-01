import rules
import tools


def test_system_prompt_fills_date_and_keeps_other_braces():
    rules._rules["system_instructions"] = 'Today is {date}. Reply as {"ok": true}.'
    prompt = rules.build_system_prompt()
    assert "{date}" not in prompt
    assert '{"ok": true}' in prompt


def test_system_prompt_includes_user_name():
    rules._rules["user"]["name"] = "Sam"
    assert "The user's name is Sam." in rules.build_system_prompt()


def test_python_execute_is_off_by_default():
    names = [t["function"]["name"] for t in tools.get_tool_defs()]
    assert "python_execute" not in names
    assert "disabled" in tools.execute_tool("python_execute", {"code": "print(1)"})


def test_python_execute_runs_when_enabled():
    rules._rules["python"] = {"enabled": True}
    assert "python_execute" in [t["function"]["name"] for t in tools.get_tool_defs()]
    assert "Output:\n42" in tools.execute_tool("python_execute", {"code": "print(6 * 7)"})
