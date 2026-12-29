import math
import wave
from array import array

from nerd_dictation_tray import app


def _write_wav(path, samples, rate=16000):
    data = array("h", samples)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(data.tobytes())


def test_wav_levels(tmp_path):
    path = tmp_path / "tone.wav"
    samples = [int(16000 * math.sin(2 * math.pi * 440 * i / 16000)) for i in range(1600)]
    _write_wav(path, samples)
    seconds, peak, rms = app._wav_levels(path)
    assert seconds == 0.1
    assert 0.45 < peak < 0.55
    assert 0.3 < rms < 0.4


def test_format_audio_sources_marks_default_and_configured(monkeypatch):
    monkeypatch.setattr(
        app, "list_audio_sources", lambda: [("mic_a", "USB Mic"), ("mic_b", "Laptop Mic")]
    )
    monkeypatch.setattr(app, "_configured_microphone", lambda: "")
    text = app.format_audio_sources()
    assert "* @DEFAULT_SOURCE@" in text
    assert "  mic_a — USB Mic" in text
    assert "  mic_b — Laptop Mic" in text

    monkeypatch.setattr(app, "_configured_microphone", lambda: "mic_b")
    text = app.format_audio_sources()
    assert "  @DEFAULT_SOURCE@" in text
    assert "  mic_a — USB Mic" in text
    assert "* mic_b — Laptop Mic" in text


def test_format_audio_sources_no_sources(monkeypatch):
    monkeypatch.setattr(app, "list_audio_sources", lambda: [])
    monkeypatch.setattr(app, "_configured_microphone", lambda: "")
    text = app.format_audio_sources()
    assert "no sources found" in text


def test_source_audio_status_parses_volume_and_mute(monkeypatch):
    def fake(args, timeout=3):
        if args[0] == "get-source-volume":
            return (
                "Volume: front-left: 53084 /  81% / -5.49 dB\n"
                "        balance 0.00\n",
                "",
            )
        if args[0] == "get-source-mute":
            return "Mute: no\n", ""
        raise AssertionError(args)

    monkeypatch.setattr(app, "_pactl_command", fake)
    percent, muted, error = app.get_source_audio_status("")
    assert percent == 81
    assert muted is False
    assert error == ""


def test_set_source_audio_sets_volume_and_mute(monkeypatch):
    calls = []

    def fake(args, timeout=3):
        calls.append(args)
        return "", ""

    monkeypatch.setattr(app, "_pactl_command", fake)
    ok, error = app.set_source_audio("mic_name", 65, True)
    assert ok and error == ""
    assert calls[0][0] == "set-source-volume"
    assert calls[0][1].startswith("mic_name")
    assert calls[0][2] == "65%"
    assert calls[1][0] == "set-source-mute"
    assert calls[1][1].startswith("mic_name")
    assert calls[1][2] == "1"

    calls.clear()
    ok, error = app.set_source_audio("", 80, False)
    assert ok and error == ""
    assert calls[0][1].startswith("@DEFAULT_SOURCE@")
    assert calls[1][1].startswith("@DEFAULT_SOURCE@")
    assert calls[1][2] == "0"


def test_source_audio_status_handles_pactl_failure(monkeypatch):
    monkeypatch.setattr(
        app, "_pactl_command", lambda args, timeout=3: (None, "pactl missing")
    )
    percent, muted, error = app.get_source_audio_status("mic")
    assert percent is None
    assert muted is None
    assert "pactl missing" in error
    ok, error = app.set_source_audio("mic", 50, False)
    assert not ok
    assert "pactl missing" in error
