import tools


def test_store_and_search():
    tools.memory_store("dog_name", "Biscuit")
    assert "Biscuit" in tools.memory_search("dog")


def test_update_is_persisted():
    tools.memory_store("units", "metric")
    tools.memory_store("units", "imperial")
    values = [m["value"] for m in tools.memory_get_all()]
    assert values == ["imperial"]


def test_delete():
    tools.memory_store("temp", "x")
    tools.memory_delete("temp")
    assert tools.memory_get_all() == []


def test_rejects_empty_key():
    assert "Error" in tools.memory_store("  ", "value")
