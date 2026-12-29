from nerd_dictation_tray import app


def make_model(path):
    (path / "conf").mkdir(parents=True)
    (path / "conf" / "mfcc.conf").write_text("--sample-frequency=16000\n")
    return path


def test_list_model_dirs(monkeypatch, tmp_path):
    config_home = tmp_path / "config"
    default_model = make_model(config_home / "nerd-dictation" / "model")
    custom_model = make_model(tmp_path / "custom-model")
    monkeypatch.setattr(app, "_CONFIG_HOME", config_home)
    monkeypatch.setattr(app, "NERD_DICTATION_CONFIG_DIR", config_home / "nerd-dictation")
    models = app.list_model_dirs()
    assert str(default_model) in models
    assert str(custom_model) not in models
    # Search root inside configured config home is included as well.
    nested = make_model(config_home / "nerd-dictation" / "other-model")
    models = app.list_model_dirs()
    assert str(nested) in models


def test_detect_model_sample_rate():
    class Model:
        pass
    model = make_model(
        __import__("pathlib").Path(__import__("tempfile").mkdtemp())
    )
    assert app.detect_model_sample_rate(model) == 16000
    (model / "conf" / "mfcc.conf").write_text("--sample-frequency=8000\n")
    assert app.detect_model_sample_rate(model) == 8000
