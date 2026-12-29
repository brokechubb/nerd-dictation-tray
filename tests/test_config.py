import json

from nerd_dictation_tray import app


def test_default_config_values(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "CONFIG_PATH", tmp_path / "missing.json")
    config = app.load_config()
    assert config["hold_key"] == ""
    assert config["enabled"] is True
    assert config["auto_pause"] is True
    assert config["auto_pause_fullscreen"] is True
    assert config["auto_pause_apps"] == []


def test_load_config_ignores_invalid_json(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    path.write_text("not json")
    monkeypatch.setattr(app, "CONFIG_PATH", path)
    assert app.load_config() == app.DEFAULT_CONFIG


def test_load_config_filters_types_and_list_items(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "hold_key": "F9",
                "enabled": False,
                "auto_pause_apps": ["firefox", "", 123, "  Steam  "],
                "begin_cmd": 42,
            }
        )
    )
    monkeypatch.setattr(app, "CONFIG_PATH", path)
    config = app.load_config()
    assert config["hold_key"] == "F9"
    assert config["enabled"] is False
    assert config["auto_pause_apps"] == ["firefox", "Steam"]
    assert config["begin_cmd"] == app.DEFAULT_CONFIG["begin_cmd"]


def test_save_and_reload_config(monkeypatch, tmp_path):
    path = tmp_path / "subdir" / "config.json"
    monkeypatch.setattr(app, "CONFIG_PATH", path)
    config = app.load_config()
    config["hold_key"] = "<Super>d"
    config["enabled"] = False
    config["auto_pause_apps"] = ["firefox"]
    app.save_config(config)
    loaded = app.load_config()
    assert loaded["hold_key"] == "<Super>d"
    assert loaded["enabled"] is False
    assert loaded["auto_pause_apps"] == ["firefox"]
    assert json.loads(path.read_text())["hold_key"] == "<Super>d"


def test_no_legacy_config_migration(monkeypatch, tmp_path):
    legacy_dir = tmp_path / "dictation-tray"
    legacy_dir.mkdir()
    (legacy_dir / "config.json").write_text(json.dumps({"hold_key": "F9"}))
    monkeypatch.setattr(app, "CONFIG_PATH", tmp_path / "nerd-dictation-tray" / "config.json")
    assert app.load_config()["hold_key"] == ""
