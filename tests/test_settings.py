import pytest
import yaml

from hooty_ai.prompts import build_system_prompt
from hooty_ai.settings import Settings, SettingsError


def test_defaults_when_no_file(tmp_path):
    settings = Settings.load(tmp_path, env={})
    assert settings.get("server", "port") == 7840
    assert settings.get("python", "enabled") is False


def test_file_values_override_defaults(tmp_path):
    (tmp_path / "hooty.yaml").write_text("server:\n  port: 9000\n")
    settings = Settings.load(tmp_path, env={})
    assert settings.get("server", "port") == 9000
    assert settings.get("server", "host") == "0.0.0.0"  # untouched default


def test_env_overrides_file(tmp_path):
    (tmp_path / "hooty.yaml").write_text("server:\n  port: 9000\n")
    settings = Settings.load(tmp_path, env={"HOOTY_PORT": "9100", "OLLAMA_BASE": "http://x:1"})
    assert settings.get("server", "port") == 9100
    assert settings.get("ollama", "url") == "http://x:1"


def test_env_secrets_are_never_saved(tmp_path):
    settings = Settings.load(tmp_path, env={"BRAVE_API_KEY": "secret"})
    settings.update_from_api({"user": {"name": "Sam"}})
    assert "secret" not in (tmp_path / "hooty.yaml").read_text()


def test_api_can_edit_prompt_and_routing(settings):
    settings.update_from_api({"system_instructions": "Hi", "routing": {"default": "gemma3:12b"}})
    assert settings.get("system_instructions") == "Hi"
    assert settings.get("routing") == {"default": "gemma3:12b"}  # replaced, not merged
    saved = yaml.safe_load((settings.data_dir / "hooty.yaml").read_text())
    assert saved["system_instructions"] == "Hi"


@pytest.mark.parametrize(
    "change",
    [
        {"files": {"allowed_paths": ["/"]}},
        {"python": {"enabled": True}},
        {"server": {"host": "0.0.0.0"}},
        {"user": {"name": 5}},
        {"routing": ["not", "a", "dict"]},
    ],
)
def test_api_cannot_widen_access_or_send_bad_types(settings, change):
    with pytest.raises(SettingsError):
        settings.update_from_api(change)


def test_migrates_legacy_rules_yaml(tmp_path):
    (tmp_path / "rules.yaml").write_text(
        "user: {name: Sam}\nsearch: {enabled: false, auto_search: true}\n"
    )
    settings = Settings.load(tmp_path, env={})
    assert settings.get("user", "name") == "Sam"
    assert settings.get("tools", "enabled") is False
    assert (tmp_path / "hooty.yaml").exists()


def test_system_prompt_fills_date_and_keeps_other_braces(settings):
    settings.update_from_api({"system_instructions": 'Today is {date}. Reply as {"ok": true}.'})
    prompt = build_system_prompt(settings)
    assert "{date}" not in prompt
    assert '{"ok": true}' in prompt


def test_system_prompt_includes_user_name(settings):
    settings.update_from_api({"user": {"name": "Sam"}})
    assert "The user's name is Sam." in build_system_prompt(settings)
