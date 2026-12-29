import pytest

from nerd_dictation_tray import app


def test_read_vosk_endpoint_values_and_custom_write(tmp_path):
    conf_dir = tmp_path / "model" / "conf"
    conf_dir.mkdir(parents=True)
    conf = conf_dir / "model.conf"
    conf.write_text(
        "--max-active=7000\n"
        "--endpoint.rule2.min-trailing-silence=0.5\n"
        "--endpoint.rule3.min-trailing-silence=1.0\n"
        "--endpoint.rule4.min-trailing-silence=2.0\n"
    )
    values = app.read_vosk_endpoint_values(tmp_path / "model")
    assert values == {
        "--endpoint.rule2.min-trailing-silence": 0.5,
        "--endpoint.rule3.min-trailing-silence": 1.0,
        "--endpoint.rule4.min-trailing-silence": 2.0,
    }
    backup = app.write_vosk_endpoint_values(
        tmp_path / "model",
        {
            "--endpoint.rule2.min-trailing-silence": 0.4,
            "--endpoint.rule3.min-trailing-silence": 0.8,
            "--endpoint.rule4.min-trailing-silence": 1.5,
        },
    )
    assert backup.exists()
    assert "--endpoint.rule2.min-trailing-silence=0.5" in backup.read_text()
    text = conf.read_text()
    assert "--endpoint.rule2.min-trailing-silence=0.4" in text
    assert "--endpoint.rule3.min-trailing-silence=0.8" in text
    assert "--endpoint.rule4.min-trailing-silence=1.5" in text
    assert "--max-active=7000" in text


def test_read_vosk_endpoint_values_defaults_when_missing(tmp_path):
    values = app.read_vosk_endpoint_values(tmp_path / "nonexistent")
    assert values == dict(app.VOSK_ENDPOINT_DEFAULTS)


def test_write_vosk_endpoint_values_rejects_nonpositive(tmp_path):
    conf_dir = tmp_path / "model" / "conf"
    conf_dir.mkdir(parents=True)
    (conf_dir / "model.conf").write_text(
        "--endpoint.rule2.min-trailing-silence=0.5\n"
    )
    with pytest.raises(ValueError):
        app.write_vosk_endpoint_values(
            tmp_path / "model",
            {"--endpoint.rule2.min-trailing-silence": 0},
        )


def test_validate_user_config_text():
    ok, error = app.validate_user_config_text(
        "def nerd_dictation_process(text):\n    return text\n"
    )
    assert ok and error == ""
    ok, error = app.validate_user_config_text("def broken(:\n")
    assert not ok and "Syntax error" in error
    ok, error = app.validate_user_config_text("def other(text):\n    return text\n")
    assert not ok and "nerd_dictation_process" in error


def test_save_dictation_user_config_with_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "NERD_DICTATION_CONFIG_DIR", tmp_path)
    target = tmp_path / "nerd-dictation.py"
    target.write_text(
        "def nerd_dictation_process(text):\n    return text + ' old'\n"
    )
    path, backup = app.save_dictation_user_config(
        "def nerd_dictation_process(text):\n    return text.upper()\n"
    )
    assert path == target
    assert backup is not None and backup.exists()
    assert "old" in backup.read_text()
    assert "upper" in target.read_text()
    with pytest.raises(ValueError):
        app.save_dictation_user_config("not python(")
    assert "upper" in target.read_text()


def test_save_dictation_user_config_creates_new_file(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "NERD_DICTATION_CONFIG_DIR", tmp_path / "new")
    path, backup = app.save_dictation_user_config(
        "def nerd_dictation_process(text):\n    return text\n"
    )
    assert path.exists()
    assert backup is None
