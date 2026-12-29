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
