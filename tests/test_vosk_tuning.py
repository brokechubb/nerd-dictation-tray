import pytest

from nerd_dictation_tray import app


def test_tune_vosk_model_config_replaces_and_appends(tmp_path):
    conf_dir = tmp_path / "model" / "conf"
    conf_dir.mkdir(parents=True)
    conf = conf_dir / "model.conf"
    original = (
        "--max-active=7000\n"
        "--endpoint.rule2.min-trailing-silence=0.5\n"
        "--endpoint.rule3.min-trailing-silence=1.0\n"
    )
    conf.write_text(original)
    backup = app.tune_vosk_model_config(tmp_path / "model")
    assert backup.exists()
    assert backup.read_text() == original
    text = conf.read_text()
    assert "--endpoint.rule2.min-trailing-silence=0.25" in text
    assert "--endpoint.rule3.min-trailing-silence=0.25" in text
    assert "--endpoint.rule4.min-trailing-silence=0.3" in text
    assert "--max-active=7000" in text
    # Apply again: values are replaced, not duplicated.
    app.tune_vosk_model_config(tmp_path / "model")
    text2 = conf.read_text()
    assert text2.count("--endpoint.rule2.min-trailing-silence=") == 1
    assert text2.count("--endpoint.rule4.min-trailing-silence=") == 1


def test_tune_vosk_model_config_missing_conf(tmp_path):
    with pytest.raises(FileNotFoundError):
        app.tune_vosk_model_config(tmp_path / "missing")
