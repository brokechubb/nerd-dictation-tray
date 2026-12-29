from nerd_dictation_tray import app


def test_get_command_option_variants():
    command = "nerd-dictation begin --vosk-model-dir /models/en --idle-time 0.05"
    assert app.get_command_option(command, "--vosk-model-dir") == "/models/en"
    assert app.get_command_option(command, "--idle-time") == "0.05"
    assert app.get_command_option(command, "--missing") == ""
    assert app.get_command_option("cmd --model='/a b/c'", "--model") == "/a b/c"
    assert app.get_command_option("cmd --model=/a/b", "--model") == "/a/b"


def test_set_command_option_add_replace_remove():
    base = "nerd-dictation begin --sample-rate 16000"
    assert (
        app.set_command_option(base, "--pulse-device-name", "mic name")
        == "nerd-dictation begin --sample-rate 16000 --pulse-device-name 'mic name'"
    )
    command = (
        "nerd-dictation begin --vosk-model-dir /old/model "
        "--sample-rate 16000 --pulse-device-name old"
    )
    updated = app.set_command_option(command, "--vosk-model-dir", "/new/model")
    assert "--vosk-model-dir /new/model" in updated
    assert "/old/model" not in updated
    assert "--sample-rate 16000" in updated
    removed = app.set_command_option(updated, "--vosk-model-dir", "")
    assert "--vosk-model-dir" not in removed
    assert "--sample-rate 16000" in removed


def test_list_audio_sources_parses_pactl(monkeypatch):
    output = """
Source #50
\tState: SUSPENDED
\tName: alsa_input.usb-mic.analog-stereo
\tDescription: HyperX SoloCast Analog Stereo
\tDriver: PipeWire

Source #51
\tState: RUNNING
\tName: monitor_source
\tDescription: Monitor of Output
"""
    class Result:
        returncode = 0
        stdout = output
    monkeypatch.setattr(
        app.subprocess,
        "run",
        lambda *a, **k: Result(),
    )
    sources = app.list_audio_sources()
    assert sources == [
        ("alsa_input.usb-mic.analog-stereo", "HyperX SoloCast Analog Stereo"),
        ("monitor_source", "Monitor of Output"),
    ]


def test_list_audio_sources_handles_missing_pactl(monkeypatch):
    def fail(*a, **k):
        raise FileNotFoundError("pactl")
    monkeypatch.setattr(app.subprocess, "run", fail)
    assert app.list_audio_sources() == []
