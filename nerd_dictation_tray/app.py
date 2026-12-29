#!/usr/bin/env python3
# nerd-dictation-tray — hold-key dictation launcher for nerd-dictation
#
# X11 system-tray app (PyQt6). XInput2 raw key events (via libXi/libX11) detect
# both press and release of a held hotkey without grabbing the keyboard, so
# text typed by nerd-dictation reaches the focused window during dictation.
# The hold key can be recorded by pressing it in the tray menu dialog.
#
# Hold the key    ->  nerd-dictation resume   (warm model kept loaded)
# Release the key ->  nerd-dictation suspend
# Custom commands without --suspend-on-start fall back to direct begin/end.
# Dictation can be disabled from the tray and auto-pauses for fullscreen
# windows, games, etc.
#
# Depends on: PyQt6, libXi, libX11 (standard on X11 systems)
# No external icon file needed — a small icon is generated in code.

import argparse
import ast
import contextlib
import ctypes
import ctypes.util
import html
import io
import json
import logging
import math
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from array import array
from pathlib import Path

from PyQt6.QtCore import (
    QLockFile,
    QObject,
    QProcess,
    QRectF,
    QSocketNotifier,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QFontDatabase,
    QIcon,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PyQt6.QtNetwork import QLocalServer
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

try:
    from . import __version__
except ImportError:  # Allow running app.py directly from a checkout.
    __version__ = "0.5.0"

APP_NAME = "nerd-dictation-tray"
logger = logging.getLogger(APP_NAME)
_CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
CONFIG_PATH = Path(_CONFIG_HOME) / APP_NAME / "config.json"
NERD_DICTATION_CONFIG_DIR = Path(_CONFIG_HOME) / "nerd-dictation"


def _runtime_dir():
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime).is_dir():
        return Path(runtime)
    return Path(tempfile.gettempdir())


RUNTIME_DIR = _runtime_dir()
LOCK_PATH = RUNTIME_DIR / f"{APP_NAME}-{os.getuid()}.lock"
IPC_SOCKET_PATH = RUNTIME_DIR / f"{APP_NAME}-{os.getuid()}.sock"


# ---------------------------------------------------------------------------
# nerd-dictation model / recommended settings
# ---------------------------------------------------------------------------

def detect_model_dir():
    """Pick the best locally available Vosk model (largest/accurate model).

    The default nerd-dictation model directory is preferred when present,
    otherwise fall back to the best model under /usr/share/vosk-models.
    """
    default_dir = NERD_DICTATION_CONFIG_DIR / "model"
    if (default_dir / "conf" / "mfcc.conf").exists() or (default_dir / "am" / "final.mdl").exists():
        return default_dir

    usr_share = Path("/usr/share/vosk-models")
    candidates = []
    try:
        if usr_share.is_dir():
            candidates = sorted(p for p in usr_share.iterdir() if p.is_dir())
    except OSError:
        candidates = []

    best_dir = None
    best_size = -1
    for candidate in candidates:
        if not (
            (candidate / "conf" / "mfcc.conf").exists()
            or (candidate / "am" / "final.mdl").exists()
        ):
            continue
        size = 0
        for path in (
            candidate / "am" / "final.mdl",
            candidate / "graph" / "HCLG.fst",
            candidate / "graph" / "Gr.fst",
        ):
            try:
                size += path.stat().st_size
            except OSError:
                pass
        if size > best_size:
            best_size = size
            best_dir = candidate
    return best_dir


def detect_model_sample_rate(model_dir):
    if model_dir is not None:
        try:
            text = (model_dir / "conf" / "mfcc.conf").read_text()
        except OSError:
            text = ""
        match = re.search(r"--sample-frequency=(\d+)", text)
        if match:
            rate = int(match.group(1))
            if 8000 <= rate <= 48000:
                return rate
    return 16000


VOSK_ENDPOINT_DEFAULTS = (
    ("--endpoint.rule2.min-trailing-silence", 0.5),
    ("--endpoint.rule3.min-trailing-silence", 1.0),
    ("--endpoint.rule4.min-trailing-silence", 2.0),
)
VOSK_ENDPOINT_RESPONSIVE = (
    ("--endpoint.rule2.min-trailing-silence", 0.25),
    ("--endpoint.rule3.min-trailing-silence", 0.25),
    ("--endpoint.rule4.min-trailing-silence", 0.3),
)
VOSK_ENDPOINT_TUNING = VOSK_ENDPOINT_RESPONSIVE

# Before suspending the warm engine, let it finish processing recorded audio
# and typing any pending result. Sending SIGUSR1 while nerd-dictation is in the
# middle of progressive xdotool typing can re-enter its result handler and
# duplicate text; sending it immediately can also drop audio still queued by
# the engine. Waiting for a short idle period avoids both problems.
WARM_IDLE_SETTLE_SECONDS = 0.2
WARM_DRAIN_TIMEOUT_SECONDS = 15.0
_AUDIO_CAPTURE_COMMS = {"parec", "sox", "pw-cat"}


def _proc_state_letter(pid):
    try:
        text = Path(f"/proc/{pid}/stat").read_text(errors="replace")
    except OSError:
        return ""
    end = text.rfind(") ")
    if end == -1:
        return ""
    fields = text[end + 2:].split()
    return fields[0][:1] if fields else ""


def _proc_comm(pid):
    try:
        return Path(f"/proc/{pid}/comm").read_text(errors="replace").strip()
    except OSError:
        return ""


def _proc_children(pid):
    try:
        text = Path(f"/proc/{pid}/task/{pid}/children").read_text()
        return [int(item) for item in text.split() if item.isdigit()]
    except OSError:
        pass
    children = []
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return children
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            status = (entry / "status").read_text(errors="replace")
        except OSError:
            continue
        for line in status.splitlines():
            if line.startswith("PPid:"):
                try:
                    if int(line.split(":", 1)[1].strip()) == pid:
                        children.append(int(entry.name))
                except ValueError:
                    pass
                break
    return children


def process_ready_for_warm_suspend(pid):
    """Return True when a nerd-dictation engine is idle and safe to suspend."""
    if pid <= 0:
        return False
    if _proc_state_letter(pid) != "S":
        return False
    for child in _proc_children(pid):
        if _proc_state_letter(child) == "Z":
            continue
        comm = _proc_comm(child)
        if not comm:
            continue
        if comm not in _AUDIO_CAPTURE_COMMS:
            return False
    return True


def _backup_file(path):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(path.name + f".bak-{stamp}")
    counter = 1
    while backup.exists():
        backup = path.with_name(path.name + f".bak-{stamp}-{counter}")
        counter += 1
    backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    return backup


def _format_float(value):
    return f"{float(value):g}"


def read_vosk_endpoint_values(model_dir):
    """Return the endpoint trailing-silence values for a Vosk model."""
    values = {key: default for key, default in VOSK_ENDPOINT_DEFAULTS}
    conf_path = Path(model_dir).expanduser() / "conf" / "model.conf"
    try:
        text = conf_path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        stripped = line.strip()
        for key in values:
            prefix = key + "="
            if stripped.startswith(prefix):
                raw = stripped[len(prefix):].strip()
                try:
                    values[key] = float(raw)
                except ValueError:
                    pass
    return values


def write_vosk_endpoint_values(model_dir, values):
    """Write endpoint trailing-silence values into a Vosk model.conf.

    A timestamped backup is created first. Returns the backup path.
    """
    model_path = Path(model_dir).expanduser()
    conf_path = model_path / "conf" / "model.conf"
    if not conf_path.is_file():
        raise FileNotFoundError(conf_path)
    prepared = []
    keys = [key for key, _default in VOSK_ENDPOINT_DEFAULTS]
    for key in keys:
        if key not in values:
            continue
        value = float(values[key])
        if value <= 0:
            raise ValueError(f"{key} must be greater than zero")
        prepared.append((key, value))
    original = conf_path.read_text(encoding="utf-8")
    backup = _backup_file(conf_path)
    text = original
    for key, value in prepared:
        replacement = f"{key}={_format_float(value)}"
        pattern = re.compile(
            r"^\s*" + re.escape(key) + r"\s*=.*$", re.MULTILINE
        )
        if pattern.search(text):
            text = pattern.sub(lambda _m, v=replacement: v, text, count=1)
        else:
            if text and not text.endswith("\n"):
                text += "\n"
            text += replacement + "\n"
    conf_path.write_text(text, encoding="utf-8")
    return backup


def tune_vosk_model_config(model_dir):
    """Apply extra-responsive endpoint settings to a Vosk model.conf.

    Returns the path to the backup copy.
    """
    return write_vosk_endpoint_values(model_dir, dict(VOSK_ENDPOINT_RESPONSIVE))


def dictation_config_path():
    return NERD_DICTATION_CONFIG_DIR / "nerd-dictation.py"


def validate_user_config_text(text):
    """Return (ok, error_message) for a nerd-dictation user config script."""
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        line = f" on line {e.lineno}" if e.lineno else ""
        return False, f"Syntax error{line}: {e.msg}"
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "nerd_dictation_process":
                return True, ""
    return False, "Missing required function: nerd_dictation_process(text)"


def save_dictation_user_config(text):
    """Validate and atomically save the nerd-dictation user config.

    Returns (path, backup_path_or_none).
    """
    ok, error = validate_user_config_text(text)
    if not ok:
        raise ValueError(error)
    target = dictation_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_file(target) if target.exists() else None
    tmp_path = target.with_name(target.name + ".tmp")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    return target, backup


def basic_user_config_template():
    template_path = Path(__file__).resolve().parent / "templates" / "nerd-dictation.py"
    return template_path.read_text(encoding="utf-8")


def _looks_like_model_dir(path):
    try:
        return (
            (path / "conf" / "mfcc.conf").exists()
            or (path / "am" / "final.mdl").exists()
        )
    except OSError:
        return False


def list_model_dirs():
    """Return locally installed Vosk model directories, best/standard first."""
    models = []
    seen = set()

    def add(path):
        try:
            resolved = str(path.resolve())
        except OSError:
            resolved = str(path)
        if resolved in seen or not _looks_like_model_dir(path):
            return
        seen.add(resolved)
        models.append(str(path))

    default_dir = NERD_DICTATION_CONFIG_DIR / "model"
    if _looks_like_model_dir(default_dir):
        add(default_dir)

    search_roots = (
        NERD_DICTATION_CONFIG_DIR,
        Path(_CONFIG_HOME) / "vosk-models",
        Path("/usr/share/vosk-models"),
    )
    for root in search_roots:
        try:
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if child.is_dir():
                    add(child)
        except OSError:
            pass
    return models


def list_audio_sources():
    """Return [(device_name, description)] from PulseAudio/PipeWire."""
    try:
        result = subprocess.run(
            ["pactl", "list", "sources"],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except Exception:
        return []
    if result.returncode != 0:
        return []
    sources = []
    blocks = re.split(r"\n\s*Source #\d+\n", "\n" + result.stdout)
    for block in blocks[1:]:
        name_match = re.search(r"^\s*Name:\s*(.+)$", block, re.MULTILINE)
        if not name_match:
            continue
        name = name_match.group(1).strip()
        desc_match = re.search(r"^\s*Description:\s*(.+)$", block, re.MULTILINE)
        description = desc_match.group(1).strip() if desc_match else name
        sources.append((name, description))
    return sources


def _pactl_command(args, timeout=3):
    try:
        result = subprocess.run(
            ["pactl", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except Exception as e:
        return None, str(e)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        return None, detail or f"pactl exited with code {result.returncode}"
    return result.stdout, ""


def get_source_volume_percent(source_name):
    source = source_name or "@DEFAULT_SOURCE@"
    output, error = _pactl_command(["get-source-volume", source])
    if output is None:
        return None, error
    match = re.search(r"/\s*(\d+)%", output) or re.search(r"(\d+)%", output)
    if not match:
        return None, "Could not parse source volume output"
    return int(match.group(1)), ""


def get_source_mute(source_name):
    source = source_name or "@DEFAULT_SOURCE@"
    output, error = _pactl_command(["get-source-mute", source])
    if output is None:
        return None, error
    match = re.search(r"Mute:\s*(yes|no)", output, re.IGNORECASE)
    if not match:
        return None, "Could not parse source mute output"
    return match.group(1).lower() == "yes", ""


def get_source_audio_status(source_name):
    percent, error = get_source_volume_percent(source_name)
    if percent is None:
        return None, None, error
    muted, mute_error = get_source_mute(source_name)
    return percent, muted, mute_error if muted is None else ""


def set_source_audio(source_name, percent=None, muted=None):
    source = source_name or "@DEFAULT_SOURCE@"
    if percent is not None:
        value = max(0, min(150, int(round(percent))))
        output, error = _pactl_command(
            ["set-source-volume", source, f"{value}%"]
        )
        if output is None:
            return False, error
    if muted is not None:
        output, error = _pactl_command(
            ["set-source-mute", source, "1" if muted else "0"]
        )
        if output is None:
            return False, error
    return True, ""


def _configured_microphone():
    config = load_config()
    return get_command_option(config.get("begin_cmd", ""), "--pulse-device-name")


def format_audio_sources():
    """Format available audio sources for --list-mics."""
    sources = list_audio_sources()
    current = _configured_microphone()
    lines = ["Available audio sources:"]
    if not sources:
        lines.append(
            "  (no sources found — is PulseAudio/PipeWire running?)"
        )
        return "\n".join(lines)
    if current:
        lines.append("  @DEFAULT_SOURCE@ — system default")
    else:
        lines.append("* @DEFAULT_SOURCE@ — system default (configured)")
    for name, description in sources:
        marker = "*" if name == current else " "
        lines.append(f"{marker} {name} — {description}")
    return "\n".join(lines)


def _wav_levels(path):
    """Return (seconds, peak_fraction, rms_fraction) for a PCM WAV file."""
    with wave.open(str(path), "rb") as wav:
        channels = wav.getnchannels()
        rate = wav.getframerate()
        frames = wav.getnframes()
        raw = wav.readframes(frames)
    if not raw:
        raise ValueError("audio file is empty")
    samples = array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        raise ValueError("audio file has no samples")
    peak = max(abs(sample) for sample in samples) / 32768.0
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples)) / 32768.0
    seconds = frames / float(rate) if rate else 0.0
    return seconds, peak, rms


def run_audio_test(seconds=3.0, microphone=None):
    """Record a short WAV from the configured source for diagnostics."""
    try:
        seconds = max(0.5, min(float(seconds), 30.0))
    except (TypeError, ValueError):
        seconds = 3.0
    if microphone is None:
        microphone = _configured_microphone()
    output = Path(tempfile.gettempdir()) / f"{APP_NAME}-mic-test.wav"
    cmd = [
        "parec",
        "--record",
        "--raw",
        "--rate=16000",
        "--channels=1",
        "--format=s16ne",
        "--latency-msec=10",
    ]
    if microphone:
        cmd.append(f"--device={microphone}")
    try:
        result = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=seconds
        )
        raw = result.stdout
        stderr = result.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as e:
        raw = e.stdout or b""
        stderr = ""
        if isinstance(e.stderr, bytes):
            stderr = e.stderr.decode("utf-8", "replace")
        elif e.stderr:
            stderr = str(e.stderr)
    except OSError as e:
        print(f"{APP_NAME}: could not start parec: {e}", file=sys.stderr)
        return 1
    if not raw:
        detail = stderr.strip()
        print(
            f"{APP_NAME}: audio test failed"
            + (f": {detail}" if detail else " (no audio data recorded)"),
            file=sys.stderr,
        )
        return 1
    try:
        with wave.open(str(output), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(raw[: len(raw) - len(raw) % 2])
        duration, peak, rms = _wav_levels(output)
    except (OSError, EOFError, ValueError, wave.Error) as e:
        print(f"{APP_NAME}: could not read recorded audio: {e}", file=sys.stderr)
        return 1
    source = microphone or "system default source"
    print(f"Recorded {duration:.1f}s from {source} -> {output}")
    print(f"Peak: {peak * 100:.1f}%  RMS: {rms * 100:.1f}%")
    if peak < 0.01 or rms < 0.001:
        print(
            "No meaningful signal detected. Check that the microphone is not "
            "muted, the right source is selected, and input volume is up."
        )
    else:
        print("Audio signal detected. If dictation still fails, check nerd-dictation logs.")
    print(f"Play back with: paplay {shlex.quote(str(output))}")
    return 0


def _option_pattern(option):
    return re.compile(
        r'(?:(?<=\s)|^)' + re.escape(option)
        + r'(?:=|\s+)(?:"[^"]*"|\'[^\']*\'|\S+)'
    )


def get_command_option(command, option):
    match = _option_pattern(option).search(command or "")
    if not match:
        return ""
    raw = match.group(0).strip()
    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()
    if len(tokens) > 1:
        return tokens[1]
    if len(tokens) == 1 and tokens[0].startswith(option + "="):
        return tokens[0][len(option) + 1:]
    return ""


def set_command_option(command, option, value):
    """Set or remove a --option VALUE pair in a shell command string."""
    command = (command or "").strip()
    pattern = _option_pattern(option)
    if value:
        replacement = f"{option} {shlex.quote(value)}"
        if pattern.search(command):
            return pattern.sub(lambda _m: replacement, command, count=1)
        return f"{command} {replacement}".strip()
    return re.sub(r"\s{2,}", " ", pattern.sub("", command, count=1)).strip()


def _python_has_vosk(python):
    try:
        result = subprocess.run(
            [python, "-c", "import vosk"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except Exception:
        return False
    return result.returncode == 0


def _find_nerd_dictation_launcher():
    """Return a shell command prefix that runs nerd-dictation with vosk available."""
    script = shutil.which("nerd-dictation")
    if not script:
        home_script = Path.home() / "bin" / "nerd-dictation"
        if home_script.exists():
            script = str(home_script)
    if script:
        candidates = []
        for candidate in (shutil.which("python3"), shutil.which("python"), sys.executable):
            if candidate and candidate not in candidates:
                candidates.append(candidate)
        # nerd-dictation's `#!/usr/bin/env python3` may point at a Python without
        # vosk installed. Check pyenv versions as well and pick one that has it.
        pyenv_versions = Path.home() / ".pyenv" / "versions"
        try:
            if pyenv_versions.is_dir():
                for version_dir in sorted(pyenv_versions.iterdir(), reverse=True):
                    for name in ("python", "python3"):
                        candidate = version_dir / "bin" / name
                        if candidate.exists():
                            candidate = str(candidate)
                            if candidate not in candidates:
                                candidates.append(candidate)
                            break
        except OSError:
            pass
        for candidate in candidates:
            if _python_has_vosk(candidate):
                return f"{shlex.quote(candidate)} {shlex.quote(script)}"
        return shlex.quote(script)
    return "nerd-dictation"


_NERD_LAUNCHER = _find_nerd_dictation_launcher()


def nerd_dictation_command(action):
    return f"{_NERD_LAUNCHER} {action}"


def recommended_begin_cmd():
    # The bundled English Vosk models are trained at 16 kHz, so recording at
    # 16 kHz matches the acoustic model (less audio data/CPU and better
    # accuracy than resampling 44.1 kHz). --suspend-on-start keeps the large
    # accurate model loaded in memory between hold-key presses so dictation
    # starts immediately instead of reloading the model every time.
    model_dir = detect_model_dir()
    sample_rate = detect_model_sample_rate(model_dir)
    parts = [
        nerd_dictation_command("begin"),
        "--suspend-on-start",
        "--verbose", "1",
        "--sample-rate", str(sample_rate),
        "--idle-time", "0.05",
        "--full-sentence",
        # Convert spoken numbers >= 2 to digits (keeps "one", "no one",
        # "first", and "second" as words); no ordinal suffixes.
        "--numbers-as-digits",
        "--numbers-min-value", "2",
        "--numbers-no-suffix",
    ]
    if model_dir is not None:
        parts.extend(["--vosk-model-dir", shlex.quote(str(model_dir))])
    return " ".join(parts)


DEFAULT_AUTO_PAUSE_APPS = []

# Optional examples: detect Wine/Proton runs typically used by Steam/Proton games.
EXAMPLE_AUTO_PAUSE_APPS = [
    r"^wine(?:64)?(?:-preloader)?$|[/\\]wine(?:64)?(?:-preloader)?(?=$|[/\\\s\"'])|^wineserver$",
    r"^proton(?:[-_][a-z0-9.]+)?$|[/\\]proton(?:[-_][a-z0-9.]+)?(?=$|[/\\\s\"'])",
    r"pressure-vessel|gamescope|steam_app_\d+",
]

DEFAULT_CONFIG = {
    "hold_key": "",
    "enabled": True,
    "auto_pause": True,
    "auto_pause_fullscreen": True,
    "auto_pause_apps": list(DEFAULT_AUTO_PAUSE_APPS),
    "begin_cmd": recommended_begin_cmd(),
    "resume_cmd": nerd_dictation_command("resume"),
    "end_cmd": nerd_dictation_command("suspend"),
}


# ---------------------------------------------------------------------------
# X11 helpers via libX11 and ctypes
# ---------------------------------------------------------------------------

class _XKeyEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("root", ctypes.c_ulong),
        ("subwindow", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("x_root", ctypes.c_int),
        ("y_root", ctypes.c_int),
        ("state", ctypes.c_uint),
        ("keycode", ctypes.c_uint),
        ("same_screen", ctypes.c_int),
    ]


class _XGenericEventCookie(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("extension", ctypes.c_int),
        ("evtype", ctypes.c_int),
        ("cookie", ctypes.c_uint),
        ("data", ctypes.c_void_p),
    ]


class _XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xkey", _XKeyEvent),
        ("xcookie", _XGenericEventCookie),
        ("pad", ctypes.c_long * 24),
    ]


class _XIRawEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("extension", ctypes.c_int),
        ("evtype", ctypes.c_int),
        ("time", ctypes.c_ulong),
        ("deviceid", ctypes.c_int),
        ("sourceid", ctypes.c_int),
        ("detail", ctypes.c_int),
        ("flags", ctypes.c_int),
        ("valuators_mask_len", ctypes.c_int),
        ("valuators_mask", ctypes.c_void_p),
        ("valuators_values", ctypes.c_void_p),
        ("raw_values", ctypes.c_void_p),
    ]


class _XIEventMask(ctypes.Structure):
    _fields_ = [
        ("deviceid", ctypes.c_int),
        ("mask_len", ctypes.c_int),
        ("mask", ctypes.POINTER(ctypes.c_ubyte)),
    ]


class _XModifierKeymap(ctypes.Structure):
    _fields_ = [
        ("max_keypermod", ctypes.c_int),
        ("modifiermap", ctypes.POINTER(ctypes.c_ubyte)),
    ]


class _XErrorEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("resourceid", ctypes.c_ulong),
        ("serial", ctypes.c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]


_X_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(_XErrorEvent))
_X_ERROR_CODE = None
_X11_LIB = None
_XI_LIB = None


def _global_x_error_handler(_display, event_ptr):
    global _X_ERROR_CODE
    try:
        _X_ERROR_CODE = int(event_ptr.contents.error_code)
    except Exception:
        _X_ERROR_CODE = -1
    return 0


_X_ERROR_CB = _X_ERROR_HANDLER(_global_x_error_handler)


def _clear_x_error():
    global _X_ERROR_CODE
    _X_ERROR_CODE = None


def _get_x_error():
    return _X_ERROR_CODE


def _load_x11():
    global _X11_LIB
    if _X11_LIB is not None:
        return _X11_LIB

    libname = ctypes.util.find_library("X11") or "libX11.so.6"
    try:
        x = ctypes.cdll.LoadLibrary(libname)
    except OSError as e:
        raise RuntimeError("libX11 is required to register global shortcuts") from e

    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x.XCloseDisplay.restype = ctypes.c_int
    x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    x.XStringToKeysym.argtypes = [ctypes.c_char_p]
    x.XStringToKeysym.restype = ctypes.c_ulong
    x.XKeysymToString.argtypes = [ctypes.c_ulong]
    x.XKeysymToString.restype = ctypes.c_char_p
    x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x.XKeysymToKeycode.restype = ctypes.c_ubyte
    x.XkbKeycodeToKeysym.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int]
    x.XkbKeycodeToKeysym.restype = ctypes.c_ulong
    x.XGrabKey.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong,
        ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ]
    x.XGrabKey.restype = ctypes.c_int
    x.XUngrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong]
    x.XUngrabKey.restype = ctypes.c_int
    x.XGrabKeyboard.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
    ]
    x.XGrabKeyboard.restype = ctypes.c_int
    x.XUngrabKeyboard.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x.XUngrabKeyboard.restype = ctypes.c_int
    x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    x.XSync.restype = ctypes.c_int
    x.XPending.argtypes = [ctypes.c_void_p]
    x.XPending.restype = ctypes.c_int
    x.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XEvent)]
    x.XNextEvent.restype = ctypes.c_int
    x.XConnectionNumber.argtypes = [ctypes.c_void_p]
    x.XConnectionNumber.restype = ctypes.c_int
    x.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ubyte)]
    x.XQueryKeymap.restype = ctypes.c_int
    x.XkbSetDetectableAutoRepeat.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
    ]
    x.XkbSetDetectableAutoRepeat.restype = ctypes.c_int
    x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x.XInternAtom.restype = ctypes.c_ulong
    x.XGetWindowProperty.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
        ctypes.c_long, ctypes.c_long, ctypes.c_int, ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
    ]
    x.XGetWindowProperty.restype = ctypes.c_int
    x.XFree.argtypes = [ctypes.c_void_p]
    x.XFree.restype = ctypes.c_int
    x.XGetInputFocus.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
    ]
    x.XGetInputFocus.restype = ctypes.c_int
    x.XSetErrorHandler.argtypes = [_X_ERROR_HANDLER]
    x.XSetErrorHandler.restype = ctypes.c_void_p
    x.XSetErrorHandler(_X_ERROR_CB)
    x.XQueryExtension.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
    ]
    x.XQueryExtension.restype = ctypes.c_int
    x.XGetEventData.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XGenericEventCookie)]
    x.XGetEventData.restype = ctypes.c_int
    x.XFreeEventData.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XGenericEventCookie)]
    x.XFreeEventData.restype = None
    x.XGetModifierMapping.argtypes = [ctypes.c_void_p]
    x.XGetModifierMapping.restype = ctypes.POINTER(_XModifierKeymap)
    x.XFreeModifiermap.argtypes = [ctypes.POINTER(_XModifierKeymap)]
    x.XFreeModifiermap.restype = ctypes.c_int
    x.XQueryTree.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)), ctypes.POINTER(ctypes.c_uint),
    ]
    x.XQueryTree.restype = ctypes.c_int

    _X11_LIB = x
    return x


def _load_xi():
    global _XI_LIB
    if _XI_LIB is not None:
        return _XI_LIB
    libname = ctypes.util.find_library("Xi") or "libXi.so.6"
    try:
        xi = ctypes.cdll.LoadLibrary(libname)
    except OSError as e:
        raise RuntimeError("libXi is required for global shortcut monitoring") from e
    xi.XIQueryVersion.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
    ]
    xi.XIQueryVersion.restype = ctypes.c_int
    xi.XISelectEvents.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XIEventMask), ctypes.c_int,
    ]
    xi.XISelectEvents.restype = ctypes.c_int
    _XI_LIB = xi
    return xi


_SHIFT_MASK = 1 << 0
_LOCK_MASK = 1 << 1
_CONTROL_MASK = 1 << 2
_MOD1_MASK = 1 << 3
_MOD2_MASK = 1 << 4
_MOD3_MASK = 1 << 5
_MOD4_MASK = 1 << 6
_MOD5_MASK = 1 << 7

_MODIFIER_MASKS = {
    "shift": _SHIFT_MASK,
    "control": _CONTROL_MASK,
    "ctrl": _CONTROL_MASK,
    "primary": _CONTROL_MASK,
    "alt": _MOD1_MASK,
    "mod1": _MOD1_MASK,
    "meta": _MOD1_MASK,
    "mod2": _MOD2_MASK,
    "mod3": _MOD3_MASK,
    "super": _MOD4_MASK,
    "mod4": _MOD4_MASK,
    "hyper": _MOD4_MASK,
    "mod5": _MOD5_MASK,
}

_KEY_PRESS = 2
_KEY_RELEASE = 3
_GENERIC_EVENT = 35
_GRAB_MODE_ASYNC = 1
_BAD_ACCESS = 10
_XI_RAW_KEY_PRESS = 13
_XI_RAW_KEY_RELEASE = 14
_XI_ALL_MASTER_DEVICES = 1

_XK_ESCAPE = 0xFF1B
_MODIFIER_KEYSYMS = frozenset({
    0xFFE1,  # Shift_L
    0xFFE2,  # Shift_R
    0xFFE3,  # Control_L
    0xFFE4,  # Control_R
    0xFFE5,  # Caps_Lock
    0xFFE6,  # Shift_Lock
    0xFFE7,  # Meta_L
    0xFFE8,  # Meta_R
    0xFFE9,  # Alt_L
    0xFFEA,  # Alt_R
    0xFFEB,  # Super_L
    0xFFEC,  # Super_R
    0xFFED,  # Hyper_L
    0xFFEE,  # Hyper_R
    0xFF7E,  # Mode_switch
    0xFE03,  # ISO_Level3_Shift
    0xFE11,  # ISO_Level5_Shift
})


class X11KeyGrabber(QObject):
    """Monitor a global key combination and emit press/release signals."""

    pressed = pyqtSignal()
    released = pyqtSignal()
    captured = pyqtSignal(str)
    capture_cancelled = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._x11 = _load_x11()
        self._xi = _load_xi()
        self._dpy = self._x11.XOpenDisplay(None)
        if not self._dpy:
            raise RuntimeError("could not open the X11 display (is DISPLAY set?)")
        self._root = self._x11.XDefaultRootWindow(self._dpy)

        opcode = ctypes.c_int(0)
        event_base = ctypes.c_int(0)
        error_base = ctypes.c_int(0)
        if not self._x11.XQueryExtension(
            self._dpy,
            b"XInputExtension",
            ctypes.byref(opcode),
            ctypes.byref(event_base),
            ctypes.byref(error_base),
        ):
            raise RuntimeError("XInput2 is required to monitor global shortcuts")
        self._xi_opcode = int(opcode.value)
        major = ctypes.c_int(2)
        minor = ctypes.c_int(0)
        if self._xi.XIQueryVersion(
            self._dpy, ctypes.byref(major), ctypes.byref(minor)
        ) != 0 or major.value < 2:
            raise RuntimeError("XInput2 version 2.0 or newer is required")

        # Observe raw key events without a keyboard grab, so keys (including
        # synthetic typing from nerd-dictation) continue to reach the
        # focused application while the hold key is down.
        mask_len = (_XI_RAW_KEY_RELEASE >> 3) + 1
        mask = (ctypes.c_ubyte * mask_len)()
        mask[_XI_RAW_KEY_PRESS >> 3] |= 1 << (_XI_RAW_KEY_PRESS & 7)
        mask[_XI_RAW_KEY_RELEASE >> 3] |= 1 << (_XI_RAW_KEY_RELEASE & 7)
        evmask = _XIEventMask(
            _XI_ALL_MASTER_DEVICES,
            mask_len,
            ctypes.cast(mask, ctypes.POINTER(ctypes.c_ubyte)),
        )
        _clear_x_error()
        status = self._xi.XISelectEvents(self._dpy, self._root, ctypes.byref(evmask), 1)
        self._x11.XSync(self._dpy, 0)
        if status != 0 or _get_x_error() is not None:
            raise RuntimeError("could not select XInput2 raw key events")

        self._binding = None
        self._down = False
        self._pending_release = None
        self._held_keycodes = set()
        self._modifier_map = {}
        self._refresh_modifier_map()
        self._refresh_held_keys()
        self._release_timer = QTimer(self)
        self._release_timer.setSingleShot(True)
        self._release_timer.setInterval(12)
        self._release_timer.timeout.connect(self._finalize_pending_release)

        self._capturing = False
        self._capture_done = False
        self._capture_pressed = set()
        self._capture_modifier_names = {}

        self._notifier = QSocketNotifier(
            int(self._x11.XConnectionNumber(self._dpy)),
            QSocketNotifier.Type.Read,
            self,
        )
        self._notifier.activated.connect(self._on_socket_activated)

    def _lookup_keysym(self, name):
        candidates = [name]
        if len(name) == 1:
            candidates.append(name.lower())
        elif "_" in name:
            candidates.append("_".join(p[:1].upper() + p[1:].lower() for p in name.split("_")))
        else:
            candidates.append(name[:1].upper() + name[1:].lower())
        for candidate in dict.fromkeys(candidates):
            keysym = int(self._x11.XStringToKeysym(candidate.encode("utf-8")))
            if keysym:
                return keysym
        return 0

    def _parse_accelerator(self, keystring):
        text = keystring.strip()
        if not text:
            raise ValueError("key name cannot be empty")
        modmask = 0
        while text.startswith("<"):
            end = text.find(">")
            if end == -1:
                raise ValueError("unclosed modifier in key name")
            name = text[1:end].strip().lower()
            if name not in _MODIFIER_MASKS:
                raise ValueError(f"unknown modifier <{name}>")
            modmask |= _MODIFIER_MASKS[name]
            text = text[end + 1:].strip()
        if not text:
            raise ValueError("missing key name after modifier")
        keysym = self._lookup_keysym(text)
        if not keysym:
            raise ValueError(f"unknown key name: {text!r}")
        keycode = int(self._x11.XKeysymToKeycode(self._dpy, keysym))
        if not keycode:
            raise ValueError(f"key {text!r} has no keycode on this layout")
        return keysym, keycode, modmask

    def validate(self, keystring):
        self._parse_accelerator(keystring.strip())

    def _refresh_modifier_map(self):
        modifier_map = {}
        mapping = self._x11.XGetModifierMapping(self._dpy)
        if mapping:
            try:
                info = mapping.contents
                max_kpm = int(info.max_keypermod)
                for modifier_index in range(8):
                    offset = modifier_index * max_kpm
                    for j in range(max_kpm):
                        keycode = int(info.modifiermap[offset + j])
                        if keycode:
                            modifier_map[keycode] = (
                                modifier_map.get(keycode, 0) | (1 << modifier_index)
                            )
            finally:
                self._x11.XFreeModifiermap(mapping)
        self._modifier_map = modifier_map

    def _refresh_held_keys(self):
        keys = (ctypes.c_ubyte * 32)()
        self._x11.XQueryKeymap(self._dpy, keys)
        held = set()
        for byte_index in range(32):
            value = keys[byte_index]
            if not value:
                continue
            for bit_index in range(8):
                if value & (1 << bit_index):
                    held.add(byte_index * 8 + bit_index)
        self._held_keycodes = held

    def _current_modmask(self):
        modmask = 0
        for keycode in self._held_keycodes:
            modmask |= self._modifier_map.get(keycode, 0)
        return modmask

    def _drain_events(self):
        event = _XEvent()
        while self._x11.XPending(self._dpy) > 0:
            self._x11.XNextEvent(self._dpy, ctypes.byref(event))
            if (event.type & 0x7F) == _GENERIC_EVENT:
                if self._x11.XGetEventData(self._dpy, ctypes.byref(event.xcookie)):
                    self._x11.XFreeEventData(self._dpy, ctypes.byref(event.xcookie))

    def is_bound(self):
        return self._binding is not None

    def bind(self, keystring):
        keystring = keystring.strip()
        keysym, keycode, modmask = self._parse_accelerator(keystring)
        self._binding = {
            "keystring": keystring,
            "keysym": keysym,
            "keycode": keycode,
            "modmask": modmask,
        }
        self._down = False
        self._pending_release = None
        self._release_timer.stop()
        self._refresh_modifier_map()
        self._refresh_held_keys()
        self._drain_events()

    def unbind(self):
        self._binding = None
        self._down = False
        self._pending_release = None
        self._release_timer.stop()
        if self._dpy:
            self._drain_events()

    # -- recording a key combination for the "Set hold key" dialog ---------

    def begin_capture(self):
        if self._capturing:
            return
        self._drain_events()
        self._capture_done = False
        self._capture_pressed = set()
        self._capture_modifier_names = {}
        self._pending_release = None
        self._release_timer.stop()
        _clear_x_error()
        status = self._x11.XGrabKeyboard(
            self._dpy, self._root, 0,
            _GRAB_MODE_ASYNC, _GRAB_MODE_ASYNC, 0,
        )
        self._x11.XSync(self._dpy, 0)
        error = _get_x_error()
        if status != 0 or error is not None:
            self._x11.XUngrabKeyboard(self._dpy, 0)
            self._x11.XSync(self._dpy, 0)
            raise RuntimeError("could not grab the keyboard for key capture (another application is grabbing input)")
        self._capturing = True
        self._down = False

    def end_capture(self):
        if not self._capturing:
            return
        self._x11.XUngrabKeyboard(self._dpy, 0)
        self._x11.XSync(self._dpy, 0)
        self._capturing = False
        self._capture_done = False
        self._capture_pressed.clear()
        self._capture_modifier_names.clear()
        self._pending_release = None
        self._release_timer.stop()
        if self._dpy:
            self._drain_events()
            self._refresh_held_keys()

    def _keysym_for_keycode(self, keycode):
        return int(self._x11.XkbKeycodeToKeysym(self._dpy, keycode, 0, 0))

    def _keysym_name(self, keysym):
        raw = self._x11.XKeysymToString(keysym)
        if not raw:
            return None
        try:
            return raw.decode("ascii")
        except UnicodeDecodeError:
            return raw.decode("latin-1")

    @staticmethod
    def _modifier_prefix(state):
        parts = []
        if state & _SHIFT_MASK:
            parts.append("<Shift>")
        if state & _CONTROL_MASK:
            parts.append("<Ctrl>")
        if state & _MOD1_MASK:
            parts.append("<Alt>")
        if state & _MOD3_MASK:
            parts.append("<Mod3>")
        if state & _MOD4_MASK:
            parts.append("<Super>")
        if state & _MOD5_MASK:
            parts.append("<Mod5>")
        return "".join(parts)

    def _on_capture_event(self, event):
        event_type = event.type & 0x7F
        if event_type == _KEY_PRESS:
            self._on_capture_key_press(event.xkey)
        elif event_type == _KEY_RELEASE:
            self._on_capture_key_release(event.xkey)

    def _on_capture_key_press(self, xkey):
        if self._capture_done:
            return
        if xkey.keycode in self._capture_pressed:
            return  # auto-repeat
        keysym = self._keysym_for_keycode(xkey.keycode)
        if not keysym:
            return
        if keysym == _XK_ESCAPE:
            self._capture_done = True
            self.capture_cancelled.emit()
            return
        name = self._keysym_name(keysym)
        if not name:
            return
        self._capture_pressed.add(xkey.keycode)
        if keysym in _MODIFIER_KEYSYMS:
            self._capture_modifier_names[xkey.keycode] = name
            return
        prefix = self._modifier_prefix(xkey.state)
        self._capture_done = True
        self.captured.emit(prefix + name)

    def _on_capture_key_release(self, xkey):
        if self._capture_done:
            return
        if xkey.keycode not in self._capture_pressed:
            return
        self._capture_pressed.discard(xkey.keycode)
        name = self._capture_modifier_names.pop(xkey.keycode, None)
        if self._capture_pressed:
            return
        if name is not None:
            # Only modifier key(s) were pressed: bind the modifier key itself.
            self._capture_done = True
            self.captured.emit(name)

    # -- normal key monitoring (XInput2 raw events, no keyboard grab) -----

    def _is_key_down(self, keycode):
        keys = (ctypes.c_ubyte * 32)()
        self._x11.XQueryKeymap(self._dpy, keys)
        return bool(keys[keycode >> 3] & (1 << (keycode & 7)))

    def _on_socket_activated(self, _socket):
        if not self._dpy:
            return
        event = _XEvent()
        while self._x11.XPending(self._dpy) > 0:
            self._x11.XNextEvent(self._dpy, ctypes.byref(event))
            if self._capturing:
                event_type = event.type & 0x7F
                if event_type in (_KEY_PRESS, _KEY_RELEASE):
                    self._on_capture_event(event)
                if self._capture_done:
                    return
                continue
            event_type = event.type & 0x7F
            if event_type != _GENERIC_EVENT:
                continue
            if not self._x11.XGetEventData(self._dpy, ctypes.byref(event.xcookie)):
                continue
            try:
                if event.xcookie.extension != self._xi_opcode:
                    continue
                raw = ctypes.cast(
                    event.xcookie.data, ctypes.POINTER(_XIRawEvent)
                ).contents
                if raw.evtype in (_XI_RAW_KEY_PRESS, _XI_RAW_KEY_RELEASE):
                    self._on_raw_key_event(
                        int(raw.evtype), int(raw.detail), int(raw.time)
                    )
            finally:
                self._x11.XFreeEventData(self._dpy, ctypes.byref(event.xcookie))

    def _finalize_pending_release(self, force=False):
        pending = self._pending_release
        if pending is None:
            return
        self._pending_release = None
        self._release_timer.stop()
        binding = self._binding
        if binding is None or pending["keycode"] != binding["keycode"]:
            return
        if not self._down:
            return
        if not force and self._is_key_down(pending["keycode"]):
            # Still held: this was an auto-repeat release event. Keep the key
            # logically down until the real final release.
            return
        self._down = False
        self.released.emit()

    def _on_raw_key_event(self, evtype, keycode, timestamp):
        binding = self._binding
        if evtype == _XI_RAW_KEY_PRESS:
            if self._pending_release is not None:
                pending = self._pending_release
                if pending["keycode"] == keycode and pending["time"] == timestamp:
                    # Auto-repeat: X11 emits a release/press pair with the same
                    # timestamp while the key is still physically held.
                    self._pending_release = None
                    self._release_timer.stop()
                    self._held_keycodes.add(keycode)
                    return
                self._finalize_pending_release(force=True)
            if binding is not None and keycode == binding["keycode"] and not self._down:
                if binding["keysym"] in _MODIFIER_KEYSYMS:
                    mods_ok = True
                else:
                    mods = self._current_modmask()
                    ignore = _LOCK_MASK
                    if not (binding["modmask"] & _MOD2_MASK):
                        ignore |= _MOD2_MASK
                    mods_ok = (
                        (mods & ~ignore) == (binding["modmask"] & ~ignore)
                    )
                if mods_ok:
                    self._down = True
                    self.pressed.emit()
            self._held_keycodes.add(keycode)
        elif evtype == _XI_RAW_KEY_RELEASE:
            if (
                binding is not None
                and keycode == binding["keycode"]
                and self._down
                and self._pending_release is None
            ):
                self._pending_release = {
                    "keycode": keycode,
                    "time": timestamp,
                }
                self._release_timer.start()
            self._held_keycodes.discard(keycode)

    def close(self):
        self.end_capture()
        self.unbind()
        self._release_timer.stop()
        if self._dpy:
            self._notifier.setEnabled(False)
            self._x11.XCloseDisplay(self._dpy)
            self._dpy = None


# ---------------------------------------------------------------------------
# Automatic pause while games / Wine / Proton / fullscreen apps are active
# ---------------------------------------------------------------------------

def window_match_fields(info):
    wm_class = str(info.get("wm_class", ""))
    process = str(info.get("process", ""))
    fields = [wm_class, str(info.get("title", ""))]
    fields.extend(wm_class.split())
    for line in process.splitlines():
        fields.append(line)
    return [field for field in fields if field]


def compile_auto_pause_patterns(patterns):
    includes = []
    excludes = []
    for raw in patterns:
        pattern = str(raw).strip()
        if not pattern:
            continue
        is_exclude = pattern.startswith("!")
        regex_text = pattern[1:].strip() if is_exclude else pattern
        if not regex_text:
            continue
        try:
            compiled = (pattern, re.compile(regex_text, re.IGNORECASE))
        except re.error as e:
            logger.warning("Ignoring invalid auto-pause pattern %r: %s", pattern, e)
            continue
        if is_exclude:
            excludes.append(compiled)
        else:
            includes.append(compiled)
    return includes, excludes


def _regex_matches_any(regex, fields):
    return any(regex.search(field) for field in fields)


def classify_window_info(
    info, includes, excludes, fullscreen=False, pause_fullscreen=True
):
    fields = window_match_fields(info)
    reasons = []
    excluded = any(_regex_matches_any(regex, fields) for _pattern, regex in excludes)
    if not excluded:
        for pattern, regex in includes:
            if not _regex_matches_any(regex, fields):
                continue
            match = None
            for field in fields:
                match = regex.search(field)
                if match:
                    break
            matched_text = ((match.group(0) if match else "") or pattern).strip()
            if len(matched_text) > 40:
                matched_text = matched_text[:37] + "..."
            reasons.append(f"app match: {matched_text}")
            break
    if fullscreen and pause_fullscreen:
        reasons.append("fullscreen window")
    if not reasons:
        return False, ""
    label = (info.get("title") or info.get("wm_class") or "").strip()
    if len(label) > 60:
        label = label[:57] + "..."
    reason = ", ".join(reasons)
    if label:
        reason += f" ({label})"
    return True, reason


class X11WindowMonitor(QObject):
    blocked_changed = pyqtSignal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._x11 = _load_x11()
        self._dpy = self._x11.XOpenDisplay(None)
        if not self._dpy:
            raise RuntimeError("could not open the X11 display for window monitoring")
        self._root = self._x11.XDefaultRootWindow(self._dpy)
        self._atoms = {}
        self._last_window = None
        self._last_info = None
        self._blocked = False
        self._reason = ""
        self._compiled_patterns = []
        self._excluded_patterns = []
        self._pause_fullscreen = True
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.check_now)

    @staticmethod
    def _match_fields(info):
        return window_match_fields(info)

    def set_rules(self, patterns, pause_fullscreen):
        includes, excludes = compile_auto_pause_patterns(patterns)
        self._compiled_patterns = includes
        self._excluded_patterns = excludes
        self._pause_fullscreen = bool(pause_fullscreen)
        if self._dpy and self._timer.isActive():
            self.check_now()

    def start(self):
        self._timer.start()
        QTimer.singleShot(0, self.check_now)

    def close(self):
        self._timer.stop()
        if self._dpy:
            self._x11.XCloseDisplay(self._dpy)
            self._dpy = None

    def _atom(self, name):
        atom = self._atoms.get(name)
        if atom is None:
            atom = int(self._x11.XInternAtom(self._dpy, name.encode("ascii"), 0))
            self._atoms[name] = atom
        return atom

    def _get_property(self, window, name, req_type=0, long_length=1024):
        atom = self._atom(name)
        actual_type = ctypes.c_ulong()
        actual_format = ctypes.c_int()
        nitems = ctypes.c_ulong()
        bytes_after = ctypes.c_ulong()
        prop = ctypes.POINTER(ctypes.c_ubyte)()
        _clear_x_error()
        status = self._x11.XGetWindowProperty(
            self._dpy, window, atom, 0, long_length, 0, req_type,
            ctypes.byref(actual_type), ctypes.byref(actual_format),
            ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(prop),
        )
        if status != 0 or not prop:
            if prop:
                self._x11.XFree(prop)
            return None, 0
        fmt = int(actual_format.value)
        count = int(nitems.value)
        try:
            if fmt == 32:
                values = [
                    int(ctypes.cast(prop, ctypes.POINTER(ctypes.c_ulong))[i])
                    for i in range(count)
                ]
            elif fmt == 8:
                values = ctypes.string_at(prop, count)
            elif fmt == 16:
                values = ctypes.string_at(prop, count * 2)
            else:
                values = None
        finally:
            self._x11.XFree(prop)
        return values, fmt

    def _active_window(self):
        data, _fmt = self._get_property(self._root, "_NET_ACTIVE_WINDOW", req_type=33, long_length=1)
        window = 0
        if isinstance(data, list) and data:
            window = int(data[0])
        if window <= 1:
            focus = ctypes.c_ulong(0)
            revert = ctypes.c_int(0)
            _clear_x_error()
            self._x11.XGetInputFocus(self._dpy, ctypes.byref(focus), ctypes.byref(revert))
            window = int(focus.value)
        if window <= 1 or window == self._root:
            return 0
        return window

    def _read_process_info(self, pid):
        chunks = []
        seen = set()
        for _ in range(12):
            if not pid or pid <= 1 or pid in seen:
                break
            seen.add(pid)
            try:
                chunks.append(Path(f"/proc/{pid}/comm").read_text(errors="replace").strip())
            except OSError:
                pass
            try:
                chunks.append(os.readlink(f"/proc/{pid}/exe"))
            except OSError:
                pass
            try:
                chunks.append(
                    Path(f"/proc/{pid}/cmdline").read_bytes()
                    .decode("utf-8", "replace")
                    .replace("\x00", " ")
                )
            except OSError:
                pass
            try:
                status = Path(f"/proc/{pid}/status").read_text(errors="replace")
            except OSError:
                break
            ppid = 0
            for line in status.splitlines():
                if line.startswith("PPid:"):
                    try:
                        ppid = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        ppid = 0
                    break
            pid = ppid
        return "\n".join(chunks)

    def _window_info(self, window):
        if window == self._last_window and self._last_info is not None:
            return self._last_info

        pid = None
        pid_data, _fmt = self._get_property(window, "_NET_WM_PID", req_type=6, long_length=1)
        if isinstance(pid_data, list) and pid_data:
            pid = int(pid_data[0])

        wm_class = ""
        wm_class_parts = []
        class_data, _fmt = self._get_property(window, "WM_CLASS", long_length=256)
        if isinstance(class_data, bytes):
            wm_class_parts = [
                part.decode("utf-8", "replace")
                for part in class_data.split(b"\x00")
                if part
            ]
            wm_class = " ".join(wm_class_parts)

        title = ""
        title_data, _fmt = self._get_property(window, "_NET_WM_NAME", long_length=256)
        if isinstance(title_data, bytes):
            title = title_data.decode("utf-8", "replace")
        if not title:
            title_data, _fmt = self._get_property(window, "WM_NAME", long_length=256)
            if isinstance(title_data, bytes):
                title = title_data.decode("utf-8", "replace")

        info = {
            "window": window,
            "pid": pid,
            "wm_class": wm_class,
            "wm_class_parts": wm_class_parts,
            "title": title,
            "process": self._read_process_info(pid) if pid else "",
        }
        self._last_window = window
        self._last_info = info
        return info

    def _is_app_window(self, window):
        types, _fmt = self._get_property(window, "_NET_WM_WINDOW_TYPE", req_type=4, long_length=32)
        if isinstance(types, list) and types:
            forbidden = {
                self._atom("_NET_WM_WINDOW_TYPE_DOCK"),
                self._atom("_NET_WM_WINDOW_TYPE_DESKTOP"),
                self._atom("_NET_WM_WINDOW_TYPE_TOOLBAR"),
                self._atom("_NET_WM_WINDOW_TYPE_MENU"),
                self._atom("_NET_WM_WINDOW_TYPE_SPLASH"),
                self._atom("_NET_WM_WINDOW_TYPE_TOOLTIP"),
                self._atom("_NET_WM_WINDOW_TYPE_NOTIFICATION"),
                self._atom("_NET_WM_WINDOW_TYPE_DND"),
                self._atom("_NET_WM_WINDOW_TYPE_DROPDOWN_MENU"),
                self._atom("_NET_WM_WINDOW_TYPE_POPUP_MENU"),
                self._atom("_NET_WM_WINDOW_TYPE_COMBO"),
            }
            if any(atom in forbidden for atom in types):
                return False
        states, _fmt = self._get_property(window, "_NET_WM_STATE", req_type=4, long_length=32)
        if isinstance(states, list):
            if (
                self._atom("_NET_WM_STATE_SKIP_TASKBAR") in states
                or self._atom("_NET_WM_STATE_SKIP_PAGER") in states
            ):
                return False
        return True

    @staticmethod
    def _app_identity(info):
        parts = [part.strip() for part in info.get("wm_class_parts", []) if part.strip()]
        if parts:
            # WM_CLASS is (instance, class); the class name is usually cleaner.
            key = parts[1] if len(parts) > 1 else parts[0]
        else:
            key = ""
        if not key:
            process = str(info.get("process", ""))
            key = process.splitlines()[0].strip() if process else ""
        if not key:
            key = str(info.get("title", "")).strip()
        return key

    def _root_children(self):
        root_ret = ctypes.c_ulong()
        parent_ret = ctypes.c_ulong()
        children = ctypes.POINTER(ctypes.c_ulong)()
        count = ctypes.c_uint(0)
        _clear_x_error()
        status = self._x11.XQueryTree(
            self._dpy,
            self._root,
            ctypes.byref(root_ret),
            ctypes.byref(parent_ret),
            ctypes.byref(children),
            ctypes.byref(count),
        )
        if status == 0 or not children:
            return []
        try:
            return [int(children[i]) for i in range(int(count.value))]
        finally:
            self._x11.XFree(ctypes.cast(children, ctypes.c_void_p))

    def list_open_apps(self):
        if not self._dpy:
            return []
        windows, _fmt = self._get_property(
            self._root, "_NET_CLIENT_LIST", req_type=33, long_length=1024
        )
        if not isinstance(windows, list) or not windows:
            windows = self._root_children()
        entries = {}
        for raw_window in windows:
            window = int(raw_window)
            if window <= 1 or window == self._root:
                continue
            if not self._is_app_window(window):
                continue
            info = self._window_info(window)
            if info.get("pid") == os.getpid():
                continue
            key = self._app_identity(info)
            if not key:
                continue
            title = str(info.get("title", "")).strip()
            group_key = key.casefold()
            entry = entries.get(group_key)
            if entry is None:
                entry = {
                    "key": key,
                    "titles": [],
                    "info": info,
                    "fields": self._match_fields(info),
                }
                entries[group_key] = entry
            if title and title not in entry["titles"]:
                entry["titles"].append(title)
        apps = []
        for entry in entries.values():
            label = entry["key"]
            if entry["titles"]:
                first_title = entry["titles"][0]
                if first_title.casefold() != label.casefold():
                    label = f"{label} — {first_title}"
                if len(entry["titles"]) > 1:
                    label += f" ({len(entry['titles'])} windows)"
            apps.append({
                "key": entry["key"],
                "label": label,
                "info": entry["info"],
                "fields": entry["fields"],
            })
        apps.sort(key=lambda item: item["key"].casefold())
        return apps

    def _is_fullscreen(self, window):
        data, _fmt = self._get_property(window, "_NET_WM_STATE", req_type=4, long_length=32)
        if not isinstance(data, list):
            return False
        return self._atom("_NET_WM_STATE_FULLSCREEN") in data

    @staticmethod
    def _pattern_matches_fields(regex, fields):
        return _regex_matches_any(regex, fields)

    def classify(self, info, fullscreen=False):
        return classify_window_info(
            info,
            self._compiled_patterns,
            self._excluded_patterns,
            fullscreen=fullscreen,
            pause_fullscreen=self._pause_fullscreen,
        )

    def check_now(self):
        if not self._dpy:
            return
        try:
            window = self._active_window()
            if not window:
                self._last_window = None
                self._last_info = None
                blocked, reason = False, ""
            else:
                info = self._window_info(window)
                if info.get("pid") == os.getpid():
                    # Ignore our own dialogs (e.g. status) so they don't clear
                    # an auto-pause while a game is still running behind them.
                    return
                fullscreen = (
                    self._is_fullscreen(window) if self._pause_fullscreen else False
                )
                blocked, reason = self.classify(info, fullscreen)
        except Exception:
            blocked, reason = False, ""
        if blocked != self._blocked or reason != self._reason:
            self._blocked = blocked
            self._reason = reason
            self.blocked_changed.emit(blocked, reason)


# ---------------------------------------------------------------------------
# Hold state
# ---------------------------------------------------------------------------

class HoldState:
    def __init__(self):
        self.lock = threading.Lock()
        self.key_pressed = False          # the bound key is currently held
        self.recording = False            # dictation is currently active
        self.bound_key = ""               # accelerator string like "F9"
        self.begin_cmd = DEFAULT_CONFIG["begin_cmd"]
        self.resume_cmd = DEFAULT_CONFIG["resume_cmd"]
        self.end_cmd = DEFAULT_CONFIG["end_cmd"]


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def load_config():
    config = {
        key: (list(value) if isinstance(value, list) else value)
        for key, value in DEFAULT_CONFIG.items()
    }
    try:
        raw = json.loads(CONFIG_PATH.read_text())
    except FileNotFoundError:
        return config
    except (OSError, ValueError):
        return config
    if not isinstance(raw, dict):
        return config
    for key, default in DEFAULT_CONFIG.items():
        value = raw.get(key)
        if isinstance(default, bool):
            if isinstance(value, bool):
                config[key] = value
        elif isinstance(default, list):
            if isinstance(value, list):
                config[key] = [
                    item.strip()
                    for item in value
                    if isinstance(item, str) and item.strip()
                ]
        elif isinstance(value, str):
            config[key] = value
    return config


def save_config(config):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = {key: config.get(key, DEFAULT_CONFIG[key]) for key in DEFAULT_CONFIG}
    tmp_path = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    try:
        tmp_path.write_text(json.dumps(data, indent=2) + "\n")
        os.replace(tmp_path, CONFIG_PATH)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Icon helpers (generated in code, no external file needed)
# ---------------------------------------------------------------------------

_ICON_FG = QColor(0xEC, 0xEC, 0xEC)        # matches the Numix panel glyph colour
_ICON_RECORD = QColor(0xEF, 0x55, 0x5C)  # Numix recording/notification red
_ICON_LOADING = QColor(0x00, 0x66, 0xFF)  # bright blue while the engine loads
_ICON_DISABLED = QColor(0x8A, 0x8F, 0x98)


def _draw_dictation_icon(state, size):
    """Unique nerd-dictation-tray icon: a speech bubble with a waveform.

    idle: white bubble with waveform cut out
    loading: white bubble with a blue waveform until the engine is ready
    recording: white bubble with a red waveform
    disabled/paused: muted bubble with pause bars cut out
    """
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    scale = size / 22.0
    p.scale(scale, scale)
    p.setPen(Qt.PenStyle.NoPen)

    bubble = _ICON_DISABLED if state == "disabled" else _ICON_FG
    p.setBrush(bubble)

    # Speech bubble body and tail.
    p.drawRoundedRect(QRectF(2, 3, 18, 13), 3, 3)
    tail = QPainterPath()
    tail.moveTo(5.4, 15.4)
    tail.lineTo(5.0, 19.8)
    tail.lineTo(10.4, 16.0)
    tail.closeSubpath()
    p.drawPath(tail)

    if state == "disabled":
        # Pause bars cut out of the bubble.
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.setBrush(Qt.GlobalColor.transparent)
        p.drawRoundedRect(QRectF(8.1, 5.9, 2.2, 7.4), 0.9, 0.9)
        p.drawRoundedRect(QRectF(11.7, 5.9, 2.2, 7.4), 0.9, 0.9)
    elif state in ("loading", "recording"):
        # Blue waveform while the engine loads, red while recording.
        p.setBrush(_ICON_LOADING if state == "loading" else _ICON_RECORD)
        bars = ((4.8, 6.6), (8.2, 10.6), (11.6, 8.2), (15.0, 5.4))
        for x, height in bars:
            p.drawRoundedRect(QRectF(x, 9.5 - height / 2.0, 2.2, height), 1.0, 1.0)
    else:
        # Waveform cut out of the bubble.
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.setBrush(Qt.GlobalColor.transparent)
        bars = ((4.8, 6.6), (8.2, 10.6), (11.6, 8.2), (15.0, 5.4))
        for x, height in bars:
            p.drawRoundedRect(QRectF(x, 9.5 - height / 2.0, 2.2, height), 1.0, 1.0)

    p.end()
    return pm


def _make_dictation_icon(state):
    icon = QIcon()
    for size in (16, 22, 24, 32, 44, 64):
        icon.addPixmap(_draw_dictation_icon(state, size))
    return icon


def make_idle_icon():
    return _make_dictation_icon("idle")


def make_loading_icon():
    return _make_dictation_icon("loading")


def make_recording_icon():
    return _make_dictation_icon("recording")


def make_disabled_icon():
    return _make_dictation_icon("disabled")


# ---------------------------------------------------------------------------
# The tray app
# ---------------------------------------------------------------------------

class TrayApp(QApplication):
    def __init__(self, argv):
        super().__init__(argv)
        self.setApplicationName(APP_NAME)
        self.setApplicationDisplayName(APP_NAME)
        self.setQuitOnLastWindowClosed(False)

        self._instance_lock = QLockFile(str(LOCK_PATH))
        self._instance_lock.setStaleLockTime(0)
        if not self._instance_lock.tryLock():
            print(f"{APP_NAME}: already running", file=sys.stderr)
            raise SystemExit(0)
        logger.info("Starting %s v%s", APP_NAME, __version__)

        self.state = HoldState()
        self.config = load_config()
        self.state.begin_cmd = self.config["begin_cmd"]
        self.state.resume_cmd = self.config["resume_cmd"]
        self.state.end_cmd = self.config["end_cmd"]

        self._auto_blocked = False
        self._auto_block_reason = ""
        self._daemon_proc = None
        self._daemon_ready = False
        self._daemon_loading = False
        self._daemon_expected_exit = False
        self._daemon_stderr_text = ""
        self._daemon_line_buf = ""
        self._daemon_check_timer = QTimer(self)
        self._daemon_check_timer.setInterval(100)
        self._daemon_check_timer.timeout.connect(self._check_daemon_ready)
        self._warm_cmd_proc = None
        self._warm_target = False
        self._warm_applied = False
        self._warm_phase = "idle"  # idle / starting / draining / stopping
        self._warm_phase_started_at = 0.0
        self._warm_settle_until = 0.0
        self._warm_started_seen = False
        self._warm_idle_since = 0.0
        self._warm_phase_timer = QTimer(self)
        self._warm_phase_timer.setInterval(20)
        self._warm_phase_timer.timeout.connect(self._advance_warm_phase)
        self._begin_proc = None
        self._begin_expected_exit = False
        self._end_procs = set()
        self._status_dialog = None
        self._ipc_server = None
        self._pending_quit_signal = None

        try:
            self.grabber = X11KeyGrabber(self)
        except Exception as e:
            print(f"{APP_NAME}: {e}", file=sys.stderr)
            raise SystemExit(1)
        self.grabber.pressed.connect(self._on_key_pressed)
        self.grabber.released.connect(self._on_key_released)

        self.idle_icon = make_idle_icon()
        self.loading_icon = make_loading_icon()
        self.recording_icon = make_recording_icon()
        self.disabled_icon = make_disabled_icon()

        self.tray = QSystemTrayIcon(self)
        self.tray.setIcon(self.idle_icon)

        # Keep a reference to the menu: QSystemTrayIcon does not own it.
        self.menu = QMenu()
        self.enabled_action = self.menu.addAction("Enabled")
        self.enabled_action.setCheckable(True)
        self.enabled_action.triggered.connect(self._on_enable_action)
        self.menu.addSeparator()
        self.menu.addAction("Settings…").triggered.connect(self._open_settings)
        self.menu.addSeparator()
        self.menu.addAction("Status").triggered.connect(self._show_status)
        self.menu.addSeparator()
        self.menu.addAction("Quit").triggered.connect(self.quit)
        self.tray.setContextMenu(self.menu)
        self.tray.show()

        self.monitor = None
        try:
            self.monitor = X11WindowMonitor(self)
            self.monitor.set_rules(
                self.config.get("auto_pause_apps", DEFAULT_AUTO_PAUSE_APPS),
                self.config.get("auto_pause_fullscreen", True),
            )
            self.monitor.blocked_changed.connect(self._on_auto_block_changed)
            self.monitor.start()
        except Exception as e:
            logger.error("Auto-pause monitor unavailable: %s", e)

        self._start_ipc_server()
        self._signal_timer = QTimer(self)
        self._signal_timer.setInterval(200)
        self._signal_timer.timeout.connect(self._check_pending_quit_signal)
        self._signal_timer.start()
        self._prev_signal_handlers = {}
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            try:
                self._prev_signal_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, self._on_unix_signal)
            except (ValueError, OSError):
                pass

        self.state.bound_key = self.config.get("hold_key", "").strip()
        self._refresh_activation()

    # -- config persistence / status --------------------------------------

    def _persist_config(self):
        try:
            save_config(self.config)
        except OSError as e:
            self._show_message(f"Could not save configuration:\n{e}")

    # -- IPC / CLI / signal handling --------------------------------------

    def _start_ipc_server(self):
        try:
            QLocalServer.removeServer(str(IPC_SOCKET_PATH))
        except Exception:
            pass
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(str(IPC_SOCKET_PATH)):
            logger.warning(
                "Could not start IPC server at %s: %s",
                IPC_SOCKET_PATH,
                server.errorString(),
            )
            return
        self._ipc_server = server
        server.newConnection.connect(self._on_ipc_new_connection)
        logger.info("IPC server listening at %s", IPC_SOCKET_PATH)

    def _stop_ipc_server(self):
        if self._ipc_server is not None:
            self._ipc_server.close()
            self._ipc_server = None
        try:
            QLocalServer.removeServer(str(IPC_SOCKET_PATH))
        except Exception:
            pass

    def _on_ipc_new_connection(self):
        if self._ipc_server is None:
            return
        while self._ipc_server.hasPendingConnections():
            sock = self._ipc_server.nextPendingConnection()
            sock._ndt_buffer = b""
            sock.readyRead.connect(lambda s=sock: self._on_ipc_ready_read(s))
            sock.disconnected.connect(lambda s=sock: s.deleteLater())
            if sock.bytesAvailable():
                self._on_ipc_ready_read(sock)

    def _on_ipc_ready_read(self, sock):
        try:
            sock._ndt_buffer += bytes(sock.readAll())
        except RuntimeError:
            return
        if b"\n" not in sock._ndt_buffer:
            return
        line, rest = sock._ndt_buffer.split(b"\n", 1)
        sock._ndt_buffer = rest
        command = line.decode("utf-8", "replace").strip().lower()
        logger.info("IPC command received: %s", command)
        try:
            response = self._handle_ipc_command(command)
        except Exception as e:
            logger.exception("IPC command failed")
            response = {"ok": False, "message": f"Internal error: {e}"}
        payload = (json.dumps(response) + "\n").encode("utf-8")
        sock.write(payload)
        sock.flush()
        sock.disconnectFromServer()
        if command == "exit":
            QTimer.singleShot(100, self.quit)

    def _handle_ipc_command(self, command):
        if command in ("begin", "resume"):
            if not self._effective_enabled():
                if not self.config.get("enabled", True):
                    reason = "Dictation is disabled."
                else:
                    reason = f"Dictation is auto-paused: {self._auto_block_reason}"
                return {"ok": False, "message": reason}
            with self.state.lock:
                if self.state.recording:
                    return {"ok": True, "message": "Dictation is already active."}
            self._start_dictation()
            with self.state.lock:
                recording = self.state.recording
            if recording:
                return {"ok": True, "message": "Dictation started."}
            if self._warm_mode() and self._daemon_loading and not self._daemon_ready:
                return {"ok": False, "message": "Dictation engine is still loading."}
            return {"ok": False, "message": "Could not start dictation."}
        if command in ("end", "suspend"):
            with self.state.lock:
                recording = self.state.recording
            if not recording:
                return {"ok": True, "message": "Dictation is not active."}
            self._end_dictation()
            return {"ok": True, "message": "Dictation ended."}
        if command == "toggle":
            with self.state.lock:
                recording = self.state.recording
            return self._handle_ipc_command("end" if recording else "begin")
        if command == "status":
            return {"ok": True, "message": self._status_text()}
        if command == "exit":
            return {"ok": True, "message": "Exiting."}
        return {"ok": False, "message": f"Unknown command: {command}"}

    def _on_unix_signal(self, signum, _frame):
        self._pending_quit_signal = signum

    def _check_pending_quit_signal(self):
        if self._pending_quit_signal is not None:
            signum = self._pending_quit_signal
            self._pending_quit_signal = None
            logger.info("Received signal %s, shutting down", signum)
            self.quit()

    def _warm_mode(self):
        return "--suspend-on-start" in self.state.begin_cmd

    def _effective_enabled(self):
        if not self.config.get("enabled", True):
            return False
        if self.config.get("auto_pause", True) and self._auto_blocked:
            return False
        return True

    def _show_message(self, msg, duration=4000):
        self.tray.showMessage(
            APP_NAME,
            msg,
            QSystemTrayIcon.MessageIcon.Information,
            duration,
        )

    def _update_ui(self):
        effective = self._effective_enabled()
        if self.state.recording and effective:
            icon = self.recording_icon
        elif not effective:
            icon = self.disabled_icon
        elif (
            self._warm_mode()
            and self._daemon_loading
            and not self._daemon_ready
        ):
            icon = self.loading_icon
        else:
            icon = self.idle_icon
        self.tray.setIcon(icon)

        auto_paused = (
            self.config.get("auto_pause", True) and self._auto_blocked
        )
        if not self.config.get("enabled", True):
            tooltip = f"{APP_NAME} — disabled"
        elif auto_paused:
            tooltip = f"{APP_NAME} — auto-paused: {self._auto_block_reason}"
        elif not self.state.bound_key:
            tooltip = f"{APP_NAME} — no key bound"
        elif (
            self._warm_mode()
            and self._daemon_loading
            and not self._daemon_ready
        ):
            tooltip = f"{APP_NAME} — loading model… (hold {self.state.bound_key})"
        else:
            tooltip = f"{APP_NAME} — hold {self.state.bound_key} to dictate"
        self.tray.setToolTip(tooltip)

        if auto_paused:
            self.enabled_action.setText("Paused (auto-pause)")
            self.enabled_action.setChecked(False)
            self.enabled_action.setEnabled(False)
        else:
            self.enabled_action.setText("Enabled")
            self.enabled_action.setChecked(bool(self.config.get("enabled", True)))
            self.enabled_action.setEnabled(True)

    # -- enable / disable / auto-pause ------------------------------------

    def _refresh_activation(self):
        should_grab = self._effective_enabled() and bool(self.state.bound_key)
        if should_grab:
            binding = getattr(self.grabber, "_binding", None)
            bound_key = binding.get("keystring") if isinstance(binding, dict) else ""
            if not self.grabber.is_bound() or bound_key != self.state.bound_key:
                try:
                    self.grabber.bind(self.state.bound_key)
                except Exception as e:
                    self._show_message(f"Cannot bind {self.state.bound_key!r}:\n{e}")
            if self.grabber.is_bound() and self._warm_mode():
                self._ensure_daemon()
        else:
            self._stop_engine()
            if self.grabber.is_bound():
                self.grabber.unbind()
        self._update_ui()

    def _stop_engine(self):
        with self.state.lock:
            self.state.recording = False
            self.state.key_pressed = False
        self._warm_target = False
        self._warm_phase = "idle"
        self._warm_phase_timer.stop()
        self._stop_warm_command()
        self._stop_warm_daemon()
        self._stop_direct_process()
        self._warm_applied = False

    def _on_enable_action(self, checked):
        self.config["enabled"] = bool(checked)
        self._persist_config()
        self._refresh_activation()
        self._show_message("Dictation enabled." if checked else "Dictation disabled.", 2000)

    @staticmethod
    def _pattern_matches(regex, fields):
        return any(regex.search(field) for field in fields)

    @staticmethod
    def _regex_matches_text(pattern, fields):
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error:
            return False
        return any(regex.search(field) for field in fields)

    def _app_is_auto_paused(self, fields, patterns):
        included = False
        excluded = False
        for raw in patterns:
            pattern = str(raw).strip()
            if not pattern:
                continue
            is_exclude = pattern.startswith("!")
            regex_text = pattern[1:].strip() if is_exclude else pattern
            if not regex_text:
                continue
            try:
                regex = re.compile(regex_text, re.IGNORECASE)
            except re.error:
                continue
            if self._pattern_matches(regex, fields):
                if is_exclude:
                    excluded = True
                else:
                    included = True
        return included and not excluded

    @staticmethod
    def _exact_app_pattern(key):
        return "^" + re.escape(key) + "$"

    def _apply_auto_pause_apps(self, patterns):
        self.config["auto_pause_apps"] = patterns
        self._persist_config()
        if self.monitor is not None:
            self.monitor.set_rules(
                self.config["auto_pause_apps"],
                self.config.get("auto_pause_fullscreen", True),
            )
        self._refresh_activation()

    def _choose_auto_pause_apps(self):
        if self.monitor is None:
            self._show_message("Window monitor is not available.")
            return
        apps = self.monitor.list_open_apps()
        current_patterns = list(self.config.get("auto_pause_apps", DEFAULT_AUTO_PAUSE_APPS))

        dlg = QDialog()
        dlg.setWindowTitle("Auto-pause apps")
        layout = QVBoxLayout(dlg)
        label = QLabel(
            "Check the open applications that should auto-pause dictation while active.\n"
            "Applications are matched by WM_CLASS/process name. Fullscreen windows are\n"
            "controlled separately by “Auto-pause fullscreen windows”."
        )
        label.setWordWrap(True)
        app_list = QListWidget()
        app_list.setMinimumHeight(220)
        items = []
        for app in apps:
            checked = self._app_is_auto_paused(app["fields"], current_patterns)
            item = QListWidgetItem(app["label"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
            item.setData(Qt.ItemDataRole.UserRole, app)
            app_list.addItem(item)
            items.append(item)
        if not apps:
            placeholder = QListWidgetItem("No open application windows found")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            app_list.addItem(placeholder)

        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        layout.addWidget(label)
        layout.addWidget(app_list)
        layout.addWidget(box)
        dlg.resize(640, 420)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        patterns = list(current_patterns)
        for item in items:
            app = item.data(Qt.ItemDataRole.UserRole)
            fields = app["fields"]
            was_checked = self._app_is_auto_paused(fields, current_patterns)
            now_checked = item.checkState() == Qt.CheckState.Checked
            if now_checked == was_checked:
                continue
            exact = self._exact_app_pattern(app["key"])
            if now_checked:
                patterns = [
                    p for p in patterns
                    if not (
                        isinstance(p, str)
                        and p.strip().startswith("!")
                        and self._regex_matches_text(p.strip()[1:].strip(), fields)
                    )
                ]
                if not any(
                    isinstance(p, str)
                    and p.strip()
                    and not p.strip().startswith("!")
                    and self._regex_matches_text(p.strip(), fields)
                    for p in patterns
                ):
                    patterns.append(exact)
            else:
                patterns = [p for p in patterns if p != exact]
                still_included = any(
                    isinstance(p, str)
                    and p.strip()
                    and not p.strip().startswith("!")
                    and self._regex_matches_text(p.strip(), fields)
                    for p in patterns
                )
                if still_included:
                    already_excluded = any(
                        isinstance(p, str)
                        and p.strip().startswith("!")
                        and p.strip()[1:].strip()
                        and self._regex_matches_text(p.strip()[1:].strip(), fields)
                        for p in patterns
                    )
                    if not already_excluded:
                        patterns.append("!" + exact)

        patterns = list(dict.fromkeys(p for p in patterns if isinstance(p, str) and p.strip()))
        self._apply_auto_pause_apps(patterns)
        self._show_message(
            f"Auto-pause apps updated ({len(patterns)} pattern(s)).", 2000
        )

    def _edit_auto_pause_patterns(self):
        dlg = QDialog()
        dlg.setWindowTitle("Auto-pause patterns")
        layout = QVBoxLayout(dlg)
        label = QLabel(
            "Dictation auto-pauses while an active window matches any include line below.\n"
            "Each line is a case-insensitive regular expression matched against the\n"
            "window title, WM_CLASS, and process name/path/command line.\n"
            "Prefix a line with ! to exclude matching apps.\n"
            "No app patterns are enabled by default; use “Insert examples” for\n"
            "Steam/Proton/Wine detection patterns (or choose open apps from the\n"
            "“Configure auto-pause apps…” dialog)."
        )
        label.setWordWrap(True)
        edit = QPlainTextEdit()
        edit.setPlainText("\n".join(self.config.get("auto_pause_apps", DEFAULT_AUTO_PAUSE_APPS)))
        edit.setMinimumHeight(180)
        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        examples_btn = box.addButton("Insert examples", QDialogButtonBox.ButtonRole.ResetRole)
        examples_btn.clicked.connect(
            lambda: edit.setPlainText("\n".join(EXAMPLE_AUTO_PAUSE_APPS))
        )
        result = {}

        def on_accept():
            patterns = []
            for line in edit.toPlainText().splitlines():
                pattern = line.strip()
                if not pattern:
                    continue
                regex_text = pattern[1:].strip() if pattern.startswith("!") else pattern
                if not regex_text:
                    self._show_message("Empty exclusion pattern (a regex must follow !).", 3000)
                    edit.setFocus()
                    return
                try:
                    re.compile(regex_text, re.IGNORECASE)
                except re.error as e:
                    self._show_message(f"Invalid pattern {pattern!r}:\n{e}", 3000)
                    edit.setFocus()
                    return
                patterns.append(pattern)
            result["patterns"] = patterns
            dlg.accept()

        box.accepted.connect(on_accept)
        box.rejected.connect(dlg.reject)
        layout.addWidget(label)
        layout.addWidget(edit)
        layout.addWidget(box)
        dlg.resize(600, 320)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        patterns = result.get("patterns", [])
        self._apply_auto_pause_apps(patterns)
        self._show_message(
            f"Auto-pause patterns updated ({len(patterns)} pattern(s)).",
            2000,
        )

    def _on_auto_block_changed(self, blocked, reason):
        if blocked == self._auto_blocked and reason == self._auto_block_reason:
            return
        was_effective = self._effective_enabled()
        self._auto_blocked = blocked
        self._auto_block_reason = reason
        logger.info("Auto-pause changed: blocked=%s reason=%s", blocked, reason)
        now_effective = self._effective_enabled()
        self._refresh_activation()
        if was_effective != now_effective and self.config.get("enabled", True):
            if not now_effective:
                self._show_message(f"Dictation paused: {reason}", 3000)
            else:
                self._show_message("Dictation resumed.", 2000)

    # -- warm nerd-dictation engine (suspend/resume) ----------------------

    def _daemon_pid(self):
        proc = self._daemon_proc
        if proc is None:
            return 0
        try:
            return int(proc.processId())
        except Exception:
            return 0

    def _daemon_proc_state(self):
        pid = self._daemon_pid()
        if pid <= 0:
            return ""
        try:
            status = Path(f"/proc/{pid}/status").read_text(errors="replace")
        except OSError:
            return ""
        for line in status.splitlines():
            if line.startswith("State:"):
                value = line.split(":", 1)[1].strip()
                return value[:1] if value else ""
        return ""

    def _daemon_supports_signals(self):
        pid = self._daemon_pid()
        if pid <= 0:
            return False
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return False
        if b"nerd-dictation" in cmdline:
            return True
        # Fall back to the cookie PID (covers renamed/custom script paths).
        for cookie in (Path(tempfile.gettempdir()) / "nerd-dictation.cookie",):
            try:
                if int(cookie.read_text().strip()) == pid:
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _command_is_nerd_action(cmd, action):
        try:
            tokens = shlex.split(cmd)
        except ValueError:
            return False
        if not tokens or tokens[-1] != action:
            return False
        return any("nerd-dictation" in token for token in tokens)

    def _use_direct_signals(self, action):
        cmd = self.state.resume_cmd if action == "resume" else self.state.end_cmd
        return self._command_is_nerd_action(cmd, action) and self._daemon_supports_signals()

    def _send_daemon_signal(self, sig):
        pid = self._daemon_pid()
        if pid <= 0:
            return False
        try:
            os.kill(pid, sig)
            return True
        except OSError:
            return False

    def _daemon_verbose(self):
        return "--verbose" in self.state.begin_cmd

    def _ensure_daemon(self):
        if not self._warm_mode():
            return
        if self._daemon_proc is not None:
            return
        if not self._effective_enabled() or not self.state.bound_key:
            return
        cmd = self.state.begin_cmd.strip()
        if not cmd:
            return
        proc = QProcess(self)
        proc.setStandardOutputFile(os.devnull)
        proc.started.connect(lambda p=proc: self._on_daemon_started(p))
        proc.readyReadStandardError.connect(lambda p=proc: self._read_daemon_stderr(p))
        proc.finished.connect(lambda code, status, p=proc: self._on_daemon_finished(p, code))
        proc.errorOccurred.connect(lambda err, p=proc: self._on_daemon_error(p, err))
        self._daemon_proc = proc
        self._daemon_ready = False
        self._daemon_loading = True
        self._daemon_expected_exit = False
        self._daemon_stderr_text = ""
        self._daemon_line_buf = ""
        self._warm_phase = "idle"
        self._warm_applied = False
        self._warm_phase_timer.stop()
        self._daemon_check_timer.start()
        proc.start("/bin/sh", ["-c", cmd])
        self._update_ui()

    def _on_daemon_started(self, proc):
        if proc is not self._daemon_proc:
            return
        self._check_daemon_ready()

    def _handle_daemon_line(self, proc, line):
        if proc is not self._daemon_proc:
            return
        stripped = line.strip()
        if not self._daemon_ready and "Model loaded." in stripped:
            self._mark_daemon_ready(proc)
        if stripped == "Recording." and self._warm_phase == "starting":
            self._warm_started_seen = True
            self._advance_warm_phase()

    def _read_daemon_stderr(self, proc):
        if proc is not self._daemon_proc:
            return
        try:
            data = bytes(proc.readAllStandardError())
        except Exception:
            return
        if not data:
            return
        text = data.decode("utf-8", "replace")
        self._daemon_stderr_text = (self._daemon_stderr_text + text)[-8192:]
        self._daemon_line_buf += text
        while "\n" in self._daemon_line_buf:
            line, self._daemon_line_buf = self._daemon_line_buf.split("\n", 1)
            self._handle_daemon_line(proc, line)

    def _check_daemon_ready(self):
        proc = self._daemon_proc
        if proc is None or self._daemon_ready:
            return
        self._read_daemon_stderr(proc)
        if self._daemon_ready:
            return
        state = self._daemon_proc_state()
        if state.startswith(("T", "t")):
            self._mark_daemon_ready(proc)

    def _mark_daemon_ready(self, proc):
        if proc is not self._daemon_proc or self._daemon_ready:
            return
        self._daemon_ready = True
        self._daemon_loading = False
        logger.info("Dictation engine ready")
        self._daemon_check_timer.stop()
        self._warm_phase = "idle"
        self._warm_applied = False
        self._warm_phase_timer.stop()
        self._update_ui()
        if self.state.key_pressed and self._effective_enabled():
            self._start_dictation()
        self._show_message("Dictation engine ready.", 2000)

    def _on_daemon_error(self, proc, error):
        if proc is not self._daemon_proc:
            return
        if error == QProcess.ProcessError.FailedToStart:
            self._daemon_proc = None
            self._daemon_ready = False
            self._daemon_loading = False
            self._daemon_check_timer.stop()
            self._warm_phase = "idle"
            self._warm_phase_timer.stop()
            with self.state.lock:
                self.state.recording = False
            self._update_ui()
            self._show_message("Failed to start the dictation engine.")

    def _on_daemon_finished(self, proc, exit_code):
        if proc is not self._daemon_proc:
            return
        expected = self._daemon_expected_exit
        stderr_tail = self._daemon_stderr_text.strip()
        self._daemon_proc = None
        self._daemon_ready = False
        self._daemon_loading = False
        self._daemon_check_timer.stop()
        self._warm_phase = "idle"
        self._warm_phase_timer.stop()
        self._warm_applied = False
        self._warm_target = False
        with self.state.lock:
            was_recording = self.state.recording
            self.state.recording = False
            self.state.key_pressed = False
        if was_recording:
            self._update_ui()
        if expected:
            logger.info("Dictation engine stopped")
        else:
            logger.warning("Dictation engine exited unexpectedly with code %s", exit_code)
        if not expected and self._effective_enabled():
            detail = ""
            if stderr_tail:
                last_line = stderr_tail.splitlines()[-1]
                if last_line and not last_line.startswith("Model loaded"):
                    detail = f"\n{last_line[:200]}"
            self._show_message(f"Dictation engine exited with code {exit_code}.{detail}")
        self._stop_warm_command()
        self._warm_applied = False
        self._update_ui()

    def _stop_warm_daemon(self):
        self._daemon_check_timer.stop()
        self._warm_phase_timer.stop()
        self._warm_phase = "idle"
        self._daemon_loading = False
        self._daemon_ready = False
        proc = self._daemon_proc
        if proc is not None:
            self._daemon_proc = None
            self._daemon_expected_exit = True
            proc.kill()
            proc.waitForFinished(300)
            proc.deleteLater()
        self._warm_applied = False

    def _stop_warm_command(self):
        proc = self._warm_cmd_proc
        if proc is not None:
            self._warm_cmd_proc = None
            try:
                proc.kill()
                proc.waitForFinished(300)
            except Exception:
                pass
            proc.deleteLater()

    def _pump_warm_actions(self):
        if self._warm_phase != "idle":
            return
        if not self._warm_mode():
            return
        if self._daemon_proc is None or not self._daemon_ready:
            return
        if self._warm_target == self._warm_applied:
            return
        want_resume = self._warm_target
        self._warm_settle_until = 0.0
        self._warm_started_seen = False
        self._warm_idle_since = 0.0
        if not want_resume:
            # Let nerd-dictation drain buffered audio and finish typing before
            # sending SIGUSR1; see WARM_IDLE_SETTLE_SECONDS.
            self._warm_phase = "draining"
            self._warm_phase_started_at = time.monotonic()
            self._warm_phase_timer.start()
            return
        self._warm_phase = "starting"
        self._warm_phase_started_at = time.monotonic()
        self._warm_phase_timer.start()
        self._run_warm_resume_command()

    def _run_warm_resume_command(self):
        action = "resume"
        if self._use_direct_signals(action):
            if not self._send_daemon_signal(signal.SIGCONT):
                self._fail_warm_phase(f"Could not signal the dictation engine ({action}).")
                return
            return

        cmd = self.state.resume_cmd.strip()
        if not cmd:
            self._fail_warm_phase(f"Dictation {action} command is empty.")
            return
        proc = QProcess(self)
        proc.setStandardOutputFile(os.devnull)
        proc.setStandardErrorFile(os.devnull)
        self._warm_cmd_proc = proc
        proc.finished.connect(
            lambda code, status, p=proc, w=True: self._on_warm_command_finished(p, w, code)
        )
        proc.errorOccurred.connect(
            lambda err, p=proc, w=True: self._on_warm_command_error(p, w, err)
        )
        proc.start("/bin/sh", ["-c", cmd])

    def _begin_warm_suspend(self):
        self._warm_phase = "stopping"
        self._warm_phase_started_at = time.monotonic()
        self._warm_idle_since = 0.0
        self._warm_phase_timer.start()
        action = "suspend"
        if self._use_direct_signals(action):
            if not self._send_daemon_signal(signal.SIGUSR1):
                self._fail_warm_phase(f"Could not signal the dictation engine ({action}).")
                return
            return

        cmd = self.state.end_cmd.strip()
        if not cmd:
            self._fail_warm_phase(f"Dictation {action} command is empty.")
            return
        proc = QProcess(self)
        proc.setStandardOutputFile(os.devnull)
        proc.setStandardErrorFile(os.devnull)
        self._warm_cmd_proc = proc
        proc.finished.connect(
            lambda code, status, p=proc, w=False: self._on_warm_command_finished(p, w, code)
        )
        proc.errorOccurred.connect(
            lambda err, p=proc, w=False: self._on_warm_command_error(p, w, err)
        )
        proc.start("/bin/sh", ["-c", cmd])

    def _advance_warm_phase(self):
        if self._warm_phase == "idle":
            self._warm_phase_timer.stop()
            return
        if self._daemon_proc is None:
            self._fail_warm_phase("Dictation engine stopped unexpectedly.")
            return
        state = self._daemon_proc_state()
        now = time.monotonic()

        if self._warm_phase == "starting":
            # With --verbose 1 nerd-dictation prints "Recording." once recording
            # has been (re)started. Without verbose, fall back to process state.
            if self._warm_started_seen or (
                not self._daemon_verbose() and state in ("S", "R")
            ):
                if self._warm_settle_until == 0.0:
                    # Give nerd-dictation a moment to finish starting parec.
                    self._warm_settle_until = now + 0.05
                if now >= self._warm_settle_until:
                    self._warm_phase = "idle"
                    self._warm_phase_timer.stop()
                    self._warm_applied = True
                    self._pump_warm_actions()
                    self._update_ui()
            elif now - self._warm_phase_started_at > 5.0:
                self._fail_warm_phase("Dictation engine did not resume in time.")
        elif self._warm_phase == "draining":
            if self._warm_target:
                # Key pressed again before the engine was suspended.
                self._warm_phase = "idle"
                self._warm_phase_timer.stop()
                self._warm_idle_since = 0.0
                self._pump_warm_actions()
                self._update_ui()
                return
            if process_ready_for_warm_suspend(self._daemon_pid()):
                if self._warm_idle_since == 0.0:
                    self._warm_idle_since = now
                if now - self._warm_idle_since >= WARM_IDLE_SETTLE_SECONDS:
                    self._begin_warm_suspend()
            else:
                self._warm_idle_since = 0.0
            if self._warm_phase == "draining" and (
                now - self._warm_phase_started_at > WARM_DRAIN_TIMEOUT_SECONDS
            ):
                logger.warning(
                    "Dictation engine did not become idle; suspending anyway"
                )
                self._begin_warm_suspend()
        elif self._warm_phase == "stopping":
            # SIGSTOP is only reached after nerd-dictation has finished processing
            # and typing the final result, so waiting for T avoids resume races.
            if state == "T":
                self._warm_phase = "idle"
                self._warm_phase_timer.stop()
                self._warm_applied = False
                self._pump_warm_actions()
                self._update_ui()
            elif now - self._warm_phase_started_at > 15.0:
                self._fail_warm_phase("Dictation engine did not suspend in time.")

    def _fail_warm_phase(self, message):
        phase = self._warm_phase
        self._warm_phase = "idle"
        self._warm_phase_timer.stop()
        self._stop_warm_command()
        self._show_message(message)
        self._warm_target = False
        self._warm_applied = False
        if phase == "stopping":
            self._stop_warm_daemon()
        with self.state.lock:
            self.state.recording = False
        self._update_ui()

    def _on_warm_command_error(self, proc, want_resume, error):
        if proc is not self._warm_cmd_proc:
            return
        if error == QProcess.ProcessError.FailedToStart:
            self._warm_cmd_proc = None
            proc.deleteLater()
            action = "resume" if want_resume else "suspend"
            self._fail_warm_phase(f"Dictation {action} command failed to start.")

    def _on_warm_command_finished(self, proc, want_resume, exit_code):
        if proc is not self._warm_cmd_proc:
            return
        self._warm_cmd_proc = None
        proc.deleteLater()
        if exit_code != 0:
            action = "resume" if want_resume else "suspend"
            self._fail_warm_phase(f"Dictation {action} command exited with code {exit_code}.")
            return
        # The phase timer (or verbose output) confirms the actual engine state.
        self._advance_warm_phase()

    # -- dictation key handling -------------------------------------------

    def _on_key_pressed(self):
        with self.state.lock:
            if self.state.key_pressed:
                return
            self.state.key_pressed = True
            recording = self.state.recording
        if not recording:
            self._start_dictation()

    def _on_key_released(self):
        with self.state.lock:
            if not self.state.key_pressed:
                return
            self.state.key_pressed = False
            should_end = self.state.recording
        if should_end:
            self._end_dictation()

    def _start_dictation(self):
        if not self._effective_enabled():
            return
        cmd = self.state.begin_cmd.strip()
        if not cmd:
            self._show_message("No dictation command set.")
            return

        if self._warm_mode():
            if self._daemon_proc is None:
                self._ensure_daemon()
                self._show_message("Loading dictation engine…", 2000)
                return
            if not self._daemon_ready:
                self._show_message("Dictation engine is still loading, please wait…", 2000)
                return
            with self.state.lock:
                if self.state.recording:
                    return
                self.state.recording = True
            self._warm_target = True
            self._update_ui()
            self._pump_warm_actions()
            return

        # Direct mode (custom begin command without --suspend-on-start).
        with self.state.lock:
            if self.state.recording:
                return
            self.state.recording = True
        self._begin_expected_exit = False
        proc = QProcess(self)
        proc.setStandardOutputFile(os.devnull)
        proc.setStandardErrorFile(os.devnull)
        proc.started.connect(lambda p=proc: self._on_begin_started(p))
        proc.finished.connect(lambda code, status, p=proc: self._on_begin_finished(p, code))
        proc.errorOccurred.connect(lambda err, p=proc: self._on_begin_error(p, err))
        self._begin_proc = proc
        self._update_ui()
        proc.start("/bin/sh", ["-c", cmd])

    def _end_dictation(self):
        with self.state.lock:
            if not self.state.recording:
                return
            self.state.recording = False
        self._update_ui()

        if self._warm_mode():
            self._warm_target = False
            self._pump_warm_actions()
            return

        cmd = self.state.end_cmd.strip() or DEFAULT_CONFIG["end_cmd"]
        self._begin_expected_exit = True
        proc = QProcess(self)
        proc.setStandardOutputFile(os.devnull)
        proc.setStandardErrorFile(os.devnull)
        self._end_procs.add(proc)
        proc.finished.connect(lambda code, status, p=proc: self._on_end_finished(p, code))
        proc.errorOccurred.connect(lambda err, p=proc: self._on_end_error(p, err))
        proc.start("/bin/sh", ["-c", cmd])

    # -- direct mode process callbacks ------------------------------------

    def _on_begin_started(self, proc):
        if proc is not self._begin_proc:
            return

    def _on_begin_error(self, proc, error):
        if proc is not self._begin_proc:
            return
        if error == QProcess.ProcessError.FailedToStart:
            self._begin_proc = None
            with self.state.lock:
                self.state.recording = False
            self._update_ui()
            self._show_message("Failed to start the dictation command.")

    def _on_begin_finished(self, proc, exit_code):
        if proc is not self._begin_proc:
            return
        self._begin_proc = None
        expected = self._begin_expected_exit
        self._begin_expected_exit = False
        with self.state.lock:
            was_recording = self.state.recording
            if was_recording:
                self.state.recording = False
        if was_recording:
            self._update_ui()
            if exit_code != 0:
                self._show_message(f"Dictation command exited with code {exit_code}.")
            elif not expected:
                self._show_message("Dictation command exited unexpectedly.")

    def _stop_direct_process(self):
        proc = self._begin_proc
        if proc is not None:
            self._begin_proc = None
            self._begin_expected_exit = True
            proc.kill()
            proc.waitForFinished(300)
            proc.deleteLater()
        self._begin_proc = None

    def _on_end_error(self, proc, error):
        if error != QProcess.ProcessError.FailedToStart:
            return
        self._end_procs.discard(proc)
        proc.deleteLater()
        self._show_message("Failed to start the dictation end command.")

    def _on_end_finished(self, proc, exit_code):
        self._end_procs.discard(proc)
        proc.deleteLater()
        if exit_code != 0:
            self._show_message(f"Dictation end command exited with code {exit_code}.")

    def _status_info(self):
        state = self.state
        with state.lock:
            key_pressed = state.key_pressed
            recording = state.recording

        enabled = bool(self.config.get("enabled", True))
        auto_pause = bool(self.config.get("auto_pause", True))
        auto_fullscreen = bool(self.config.get("auto_pause_fullscreen", True))
        app_patterns = self.config.get("auto_pause_apps", DEFAULT_AUTO_PAUSE_APPS)
        auto_paused = auto_pause and self._auto_blocked
        warm = self._warm_mode()

        if not enabled:
            status_text, status_color = "Disabled", "#6b7280"
        elif auto_paused:
            status_text, status_color = "Auto-paused", "#d97706"
        elif recording:
            status_text, status_color = "Recording", "#dc2626"
        elif warm and self._daemon_loading and not self._daemon_ready:
            status_text, status_color = "Loading model…", "#d97706"
        else:
            status_text, status_color = "Ready", "#16a34a"

        if warm:
            if self._daemon_ready:
                engine = "Warm — model loaded and suspended"
            elif self._daemon_loading or self._daemon_proc is not None:
                engine = "Warm — loading model…"
            else:
                engine = "Warm — stopped"
        else:
            engine = "Direct — cold start on each key press"

        model_dir = get_command_option(state.begin_cmd, "--vosk-model-dir")
        if not model_dir:
            detected = detect_model_dir()
            model_dir = str(detected) if detected else "(nerd-dictation default)"
        microphone = (
            get_command_option(state.begin_cmd, "--pulse-device-name")
            or "(system default)"
        )
        return {
            "key_pressed": key_pressed,
            "recording": recording,
            "enabled": enabled,
            "auto_pause": auto_pause,
            "auto_fullscreen": auto_fullscreen,
            "app_patterns": app_patterns,
            "auto_paused": auto_paused,
            "status_text": status_text,
            "status_color": status_color,
            "engine": engine,
            "model_dir": model_dir,
            "microphone": microphone,
        }

    def _status_markdown(self):
        info = self._status_info()
        state = self.state

        def yes_no(value):
            return "Yes" if value else "No"

        def md_code(text):
            return "`" + (text or "(empty)").replace("`", "\\`") + "`"

        status_value = (
            f"<span style='color:{info['status_color']}; font-weight:700;'>"
            f"● {html.escape(info['status_text'])}</span>"
        )
        return "\n".join([
            f"## {APP_NAME} status",
            "",
            f"**Version:** v{__version__}",
            "",
            "### State",
            f"- **Status:** {status_value}",
            f"- **Hold key:** {md_code(state.bound_key) if state.bound_key else '*(none)*'}",
            f"- **Key held:** {yes_no(info['key_pressed'])}",
            f"- **Dictation running:** {yes_no(info['recording'])}",
            f"- **Enabled (manual):** {yes_no(info['enabled'])}",
            "",
            "### Auto-pause",
            f"- **Currently paused:** {html.escape(self._auto_block_reason) if info['auto_paused'] else 'No'}",
            f"- **Auto-pause for listed apps:** {yes_no(info['auto_pause'])}",
            f"- **Auto-pause fullscreen windows:** {yes_no(info['auto_fullscreen'])}",
            f"- **Listed app patterns:** {len(info['app_patterns'])} configured",
            "",
            "### Engine",
            f"- **Mode:** {html.escape(info['engine'])}",
            f"- **Model directory:** {md_code(info['model_dir'])}",
            f"- **Microphone:** {md_code(info['microphone'])}",
            f"- **Begin command:** {md_code(state.begin_cmd)}",
            f"- **Resume command:** {md_code(state.resume_cmd)}",
            f"- **End command:** {md_code(state.end_cmd)}",
        ])

    def _status_text(self):
        info = self._status_info()
        state = self.state
        return "\n".join([
            f"Version: {__version__}",
            f"Status: {info['status_text']}",
            f"Hold key: {state.bound_key or '(none)'}",
            f"Key held: {'Yes' if info['key_pressed'] else 'No'}",
            f"Dictation running: {'Yes' if info['recording'] else 'No'}",
            f"Enabled: {'Yes' if info['enabled'] else 'No'}",
            f"Auto-paused: {self._auto_block_reason if info['auto_paused'] else 'No'}",
            f"Auto-pause listed apps: {'Yes' if info['auto_pause'] else 'No'}",
            f"Auto-pause fullscreen: {'Yes' if info['auto_fullscreen'] else 'No'}",
            f"Auto-pause patterns: {len(info['app_patterns'])} configured",
            f"Mode: {info['engine']}",
            f"Model directory: {info['model_dir']}",
            f"Microphone: {info['microphone']}",
            f"Begin command: {state.begin_cmd}",
            f"Resume command: {state.resume_cmd}",
            f"End command: {state.end_cmd}",
        ])

    def _show_status(self):
        if self._status_dialog is not None:
            self._status_dialog.raise_()
            self._status_dialog.activateWindow()
            return
        dlg = QDialog()
        self._status_dialog = dlg
        dlg.setWindowTitle(f"{APP_NAME} v{__version__} status")
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        label = QLabel(self._status_markdown())
        label.setTextFormat(Qt.TextFormat.MarkdownText)
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        def refresh():
            markdown = self._status_markdown()
            if markdown == label.text():
                return
            label.setText(markdown)
            if dlg.isVisible():
                hint = dlg.sizeHint()
                width = max(dlg.width(), hint.width())
                height = max(dlg.height(), hint.height())
                if width != dlg.width() or height != dlg.height():
                    dlg.resize(width, height)

        timer = QTimer(dlg)
        timer.setInterval(200)
        timer.timeout.connect(refresh)
        timer.start()
        btn = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        btn.accepted.connect(dlg.accept)
        layout.addWidget(label)
        layout.addWidget(btn)
        dlg.setMinimumWidth(680)
        dlg.adjustSize()
        try:
            dlg.exec()
        finally:
            timer.stop()
            self._status_dialog = None
            dlg.deleteLater()

    # -- hold-key capture dialog ------------------------------------------

    def _capture_hold_key_dialog(self):
        dlg = QDialog()
        dlg.setWindowTitle("Set hold key")
        layout = QVBoxLayout(dlg)
        text = (
            "Press the key or key combination you want to hold for dictation.\n\n"
            "Examples: F9, F10, Super_L, <Super>d, <Ctrl><Alt>Delete.\n"
            "Press Esc to cancel."
        )
        if self.state.bound_key:
            text += f"\n\nCurrent hold key: {self.state.bound_key}"
        label = QLabel(text)
        label.setWordWrap(True)

        box = QDialogButtonBox()
        remove_btn = box.addButton("Remove key", QDialogButtonBox.ButtonRole.DestructiveRole)
        remove_btn.setEnabled(bool(self.state.bound_key))
        box.addButton(QDialogButtonBox.StandardButton.Cancel)
        box.rejected.connect(dlg.reject)
        remove_btn.clicked.connect(lambda: dlg.done(2))

        layout.addWidget(label)
        layout.addWidget(box)
        dlg.resize(480, 200)

        captured = []

        def on_captured(key):
            captured.append(key)
            dlg.accept()

        def on_cancelled():
            dlg.reject()

        self.grabber.captured.connect(on_captured)
        self.grabber.capture_cancelled.connect(on_cancelled)
        try:
            self.grabber.begin_capture()
            dlg.show()
            result = dlg.exec()
        except Exception as e:
            dlg.reject()
            self._show_message(f"Cannot capture key:\n{e}")
            result = 0
        finally:
            try:
                self.grabber.captured.disconnect(on_captured)
            except (TypeError, RuntimeError):
                pass
            try:
                self.grabber.capture_cancelled.disconnect(on_cancelled)
            except (TypeError, RuntimeError):
                pass
            self.grabber.end_capture()
            dlg.deleteLater()

        if captured:
            return "key", captured[0]
        if result == 2:
            return "remove", None
        return None, None

    # -- command settings dialogs -----------------------------------------

    def _open_settings(self):
        current_model_option = get_command_option(self.state.begin_cmd, "--vosk-model-dir")
        detected_model = detect_model_dir()
        initial_model = current_model_option or (str(detected_model) if detected_model else "")
        initial_model_normalized = (
            str(Path(initial_model).expanduser()) if initial_model else ""
        )
        initial_mic = get_command_option(self.state.begin_cmd, "--pulse-device-name")
        initial_cmd = self.state.begin_cmd
        initial_hold_key = self.state.bound_key
        initial_resume_cmd = self.state.resume_cmd
        initial_end_cmd = self.state.end_cmd
        initial_enabled = bool(self.config.get("enabled", True))
        initial_auto_pause = bool(self.config.get("auto_pause", True))
        initial_auto_pause_fullscreen = bool(
            self.config.get("auto_pause_fullscreen", True)
        )
        config_path = dictation_config_path()
        try:
            template_text = basic_user_config_template()
        except OSError:
            template_text = ""
        try:
            config_file_exists = config_path.exists()
            initial_config_text = (
                config_path.read_text(encoding="utf-8")
                if config_file_exists
                else template_text
            )
        except OSError:
            config_file_exists = False
            initial_config_text = template_text

        def endpoint_defaults():
            return {key: default for key, default in VOSK_ENDPOINT_DEFAULTS}

        def load_model_values(model_text):
            if model_text:
                model_path = Path(model_text).expanduser()
                if _looks_like_model_dir(model_path):
                    return read_vosk_endpoint_values(str(model_path))
            return endpoint_defaults()

        dlg = QDialog()
        dlg.setWindowTitle("Dictation settings")
        dlg.setMinimumWidth(760)
        layout = QVBoxLayout(dlg)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        # --- General tab
        general_tab = QWidget()
        general_layout = QVBoxLayout(general_tab)
        general_form = QFormLayout()
        enabled_check = QCheckBox("Enable dictation")
        enabled_check.setChecked(initial_enabled)
        general_form.addRow("", enabled_check)

        hold_key_state = {"value": initial_hold_key}
        hold_row = QHBoxLayout()
        hold_key_label = QLabel(initial_hold_key or "(none)")
        capture_key_btn = QPushButton("Set hold key…")
        hold_row.addWidget(hold_key_label, 1)
        hold_row.addWidget(capture_key_btn)
        general_form.addRow("Hold key:", hold_row)

        def capture_hold_key():
            action, key = self._capture_hold_key_dialog()
            if action is None:
                return
            hold_key_state["value"] = "" if action == "remove" else key
            hold_key_label.setText(hold_key_state["value"] or "(none)")

        capture_key_btn.clicked.connect(capture_hold_key)

        auto_pause_check = QCheckBox("Pause while a listed app is active")
        auto_pause_check.setChecked(initial_auto_pause)
        auto_pause_full_check = QCheckBox(
            "Pause while a fullscreen window is active"
        )
        auto_pause_full_check.setChecked(initial_auto_pause_fullscreen)
        general_form.addRow("Auto-pause:", auto_pause_check)
        general_form.addRow("", auto_pause_full_check)
        general_layout.addLayout(general_form)

        auto_buttons = QHBoxLayout()
        apps_btn = QPushButton("Configure auto-pause apps…")
        patterns_btn = QPushButton("Edit auto-pause patterns…")
        apps_btn.clicked.connect(self._choose_auto_pause_apps)
        patterns_btn.clicked.connect(self._edit_auto_pause_patterns)
        auto_buttons.addWidget(apps_btn)
        auto_buttons.addWidget(patterns_btn)
        auto_buttons.addStretch(1)
        general_layout.addLayout(auto_buttons)
        general_note = QLabel(
            "Hold key capture opens a key recorder dialog. Auto-pause app and "
            "pattern editors apply their changes immediately."
        )
        general_note.setWordWrap(True)
        general_layout.addWidget(general_note)
        general_layout.addStretch(1)
        tabs.addTab(general_tab, "General")

        # --- Model and audio tab
        model_tab = QWidget()
        model_layout = QVBoxLayout(model_tab)
        model_form = QFormLayout()

        model_combo = QComboBox()
        model_combo.setEditable(True)
        for model_path in list_model_dirs():
            model_combo.addItem(model_path, model_path)
        model_index = model_combo.findData(initial_model)
        if model_index >= 0:
            model_combo.setCurrentIndex(model_index)
        else:
            model_combo.setEditText(initial_model)
        browse_btn = QPushButton("Browse…")
        model_row = QHBoxLayout()
        model_row.addWidget(model_combo, 1)
        model_row.addWidget(browse_btn)
        model_form.addRow("Model directory:", model_row)

        mic_combo = QComboBox()

        def populate_mic_combo(selected):
            mic_combo.blockSignals(True)
            mic_combo.clear()
            mic_combo.addItem("System default", "")
            for name, description in list_audio_sources():
                if description and description != name:
                    mic_combo.addItem(f"{description} — {name}", name)
                else:
                    mic_combo.addItem(name, name)
            index = mic_combo.findData(selected)
            if index < 0 and selected:
                mic_combo.addItem(f"{selected} (current)", selected)
                index = mic_combo.count() - 1
            if index >= 0:
                mic_combo.setCurrentIndex(index)
            else:
                mic_combo.setCurrentIndex(0)
            mic_combo.blockSignals(False)

        populate_mic_combo(initial_mic)
        model_form.addRow("Microphone:", mic_combo)

        volume_row = QHBoxLayout()
        volume_slider = QSlider(Qt.Orientation.Horizontal)
        volume_slider.setRange(0, 100)
        volume_slider.setSingleStep(1)
        volume_label = QLabel("—")
        volume_label.setMinimumWidth(44)
        mute_check = QCheckBox("Mute")
        volume_row.addWidget(volume_slider, 1)
        volume_row.addWidget(volume_label)
        volume_row.addWidget(mute_check)
        model_form.addRow("Input volume:", volume_row)

        volume_help = QLabel()
        volume_help.setWordWrap(True)
        volume_state = {"initial_percent": None, "initial_muted": False}

        def refresh_volume_controls():
            source = mic_combo.currentData() or ""
            percent, muted, error = get_source_audio_status(source)
            volume_state["initial_percent"] = percent
            volume_state["initial_muted"] = bool(muted) if muted is not None else False
            if percent is None:
                volume_slider.blockSignals(True)
                volume_slider.setValue(0)
                volume_slider.blockSignals(False)
                volume_slider.setEnabled(False)
                mute_check.setEnabled(False)
                mute_check.blockSignals(True)
                mute_check.setChecked(False)
                mute_check.blockSignals(False)
                volume_label.setText("n/a")
                volume_help.setText(
                    "Input volume unavailable: "
                    + (error or "pactl could not read the source")
                )
                return
            volume_slider.blockSignals(True)
            volume_slider.setValue(percent)
            volume_slider.blockSignals(False)
            volume_label.setText(f"{percent}%")
            volume_slider.setEnabled(True)
            mute_check.setEnabled(muted is not None)
            mute_check.blockSignals(True)
            mute_check.setChecked(bool(muted))
            mute_check.blockSignals(False)
            volume_help.setText(
                "Input volume adjusts the PulseAudio/PipeWire source gain used "
                "by dictation. The USB hardware capture gain is separate "
                "(for example: alsamixer -c 0)."
            )

        volume_slider.valueChanged.connect(
            lambda value: volume_label.setText(f"{value}%")
        )
        mic_combo.currentIndexChanged.connect(
            lambda _index: refresh_volume_controls()
        )
        model_layout.addLayout(model_form)
        model_layout.addWidget(volume_help)

        audio_buttons = QHBoxLayout()
        refresh_mics_btn = QPushButton("Refresh sources")
        test_mic_btn = QPushButton("Test microphone (3 s)")
        audio_buttons.addWidget(refresh_mics_btn)
        audio_buttons.addWidget(test_mic_btn)
        audio_buttons.addStretch(1)
        model_layout.addLayout(audio_buttons)

        def refresh_sources():
            selected = mic_combo.currentData() or ""
            populate_mic_combo(selected)
            refresh_volume_controls()

        refresh_mics_btn.clicked.connect(refresh_sources)

        def test_microphone():
            source = mic_combo.currentData() or ""
            output = io.StringIO()
            errors = io.StringIO()
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(
                    errors
                ):
                    code = run_audio_test(3.0, microphone=source)
            finally:
                QApplication.restoreOverrideCursor()
            text = (output.getvalue() + errors.getvalue()).strip()
            if code == 0:
                QMessageBox.information(
                    dlg, "Microphone test", text or "Microphone test finished."
                )
            else:
                QMessageBox.warning(
                    dlg, "Microphone test", text or "Microphone test failed."
                )

        test_mic_btn.clicked.connect(test_microphone)

        model_note = QLabel(
            "Model/microphone changes update the begin command and restart the "
            "dictation engine. Input volume and mute changes are applied to the "
            "selected PulseAudio/PipeWire source when you press OK."
        )
        model_note.setWordWrap(True)
        model_layout.addWidget(model_note)
        model_layout.addStretch(1)
        refresh_volume_controls()
        tabs.addTab(model_tab, "Model && audio")

        # --- Vosk tuning tab
        tuning_tab = QWidget()
        tuning_layout = QVBoxLayout(tuning_tab)
        tuning_path_label = QLabel()
        tuning_path_label.setWordWrap(True)
        tuning_layout.addWidget(tuning_path_label)
        tuning_form = QFormLayout()

        def make_spin():
            spin = QDoubleSpinBox()
            spin.setDecimals(2)
            spin.setRange(0.05, 10.0)
            spin.setSingleStep(0.05)
            spin.setSuffix(" s")
            return spin

        spins = {
            key: make_spin() for key, _default in VOSK_ENDPOINT_DEFAULTS
        }
        rule_labels = {
            "--endpoint.rule2.min-trailing-silence": "Rule 2 (short pause):",
            "--endpoint.rule3.min-trailing-silence": "Rule 3 (medium pause):",
            "--endpoint.rule4.min-trailing-silence": "Rule 4 (long pause):",
        }
        for key, _default in VOSK_ENDPOINT_DEFAULTS:
            tuning_form.addRow(rule_labels[key], spins[key])
        tuning_layout.addLayout(tuning_form)

        tuning_presets = QHBoxLayout()
        stock_btn = QPushButton("Stock defaults")
        responsive_btn = QPushButton("Responsive preset")
        reload_tuning_btn = QPushButton("Reload")
        tuning_presets.addWidget(stock_btn)
        tuning_presets.addWidget(responsive_btn)
        tuning_presets.addWidget(reload_tuning_btn)
        tuning_presets.addStretch(1)
        tuning_layout.addLayout(tuning_presets)

        tuning_note = QLabel(
            "Lower trailing-silence values finalize phrases sooner but can split "
            "sentences at short pauses and reduce recognition accuracy. Stock Vosk "
            "defaults are 0.50 / 1.00 / 2.00 s; the responsive preset is "
            "0.25 / 0.25 / 0.30 s.\n\n"
            "Saving changes writes the selected model's conf/model.conf after "
            "creating a timestamped backup and restarts the dictation engine."
        )
        tuning_note.setWordWrap(True)
        tuning_layout.addWidget(tuning_note)
        tuning_layout.addStretch(1)
        tabs.addTab(tuning_tab, "Vosk tuning")

        tuning_state = {"initial_values": endpoint_defaults()}

        def set_spin_values(values):
            for key, spin in spins.items():
                default = dict(VOSK_ENDPOINT_DEFAULTS)[key]
                spin.setValue(float(values.get(key, default)))

        def refresh_tuning_fields():
            model_text = model_combo.currentText().strip()
            model_path = Path(model_text).expanduser() if model_text else None
            values = load_model_values(model_text)
            tuning_state["initial_values"] = values
            set_spin_values(values)
            if model_path and _looks_like_model_dir(model_path):
                conf_path = model_path / "conf" / "model.conf"
                if conf_path.is_file():
                    tuning_path_label.setText(
                        f"Selected model: {model_text}\nConfiguration file: {conf_path}"
                    )
                else:
                    tuning_path_label.setText(
                        f"Selected model has no conf/model.conf: {conf_path}"
                    )
            else:
                tuning_path_label.setText(
                    "Select a valid Vosk model directory to edit its endpoint settings."
                )

        stock_btn.clicked.connect(
            lambda: set_spin_values(dict(VOSK_ENDPOINT_DEFAULTS))
        )
        responsive_btn.clicked.connect(
            lambda: set_spin_values(dict(VOSK_ENDPOINT_RESPONSIVE))
        )
        reload_tuning_btn.clicked.connect(refresh_tuning_fields)

        # --- Dictation config editor tab
        config_tab = QWidget()
        config_layout = QVBoxLayout(config_tab)
        config_label = QLabel(
            f"nerd-dictation user configuration: {config_path}\n"
            + (
                ""
                if config_file_exists
                else "Not installed yet — the bundled template is loaded; Save will install it.\n"
            )
            + "Save validates the Python syntax and requires a "
            "nerd_dictation_process(text) function. A backup is created before "
            "overwriting an existing file; a running engine is reloaded."
        )
        config_label.setWordWrap(True)
        config_layout.addWidget(config_label)
        config_edit = QPlainTextEdit()
        config_edit.setPlainText(initial_config_text)
        config_edit.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        config_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        config_edit.setMinimumHeight(320)
        config_layout.addWidget(config_edit, 1)
        config_buttons = QHBoxLayout()
        reload_config_btn = QPushButton("Reload from disk")
        template_btn = QPushButton("Load bundled template")
        config_buttons.addWidget(reload_config_btn)
        config_buttons.addWidget(template_btn)
        config_buttons.addStretch(1)
        config_layout.addLayout(config_buttons)
        tabs.addTab(config_tab, "Dictation config")

        config_baseline = {
            "text": config_edit.toPlainText() if config_file_exists else ""
        }

        def reload_config_from_disk():
            exists = config_path.exists()
            try:
                text = (
                    config_path.read_text(encoding="utf-8")
                    if exists
                    else template_text
                )
            except OSError as e:
                QMessageBox.warning(
                    dlg, "Dictation config", f"Could not read {config_path}:\n{e}"
                )
                return
            config_edit.setPlainText(text)
            config_baseline["text"] = config_edit.toPlainText() if exists else ""

        def load_template_into_editor():
            if config_edit.toPlainText() != config_baseline["text"]:
                reply = QMessageBox.question(
                    dlg,
                    "Load bundled template",
                    "Replace the editor contents with the bundled basic dictation "
                    "config? Your current edits are not saved until you press OK.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            config_edit.setPlainText(template_text)

        reload_config_btn.clicked.connect(reload_config_from_disk)
        template_btn.clicked.connect(load_template_into_editor)

        def browse_model():
            self._browse_model_dir(dlg, model_combo)
            refresh_tuning_fields()

        browse_btn.clicked.connect(browse_model)
        model_combo.currentIndexChanged.connect(lambda _index: refresh_tuning_fields())
        if model_combo.lineEdit() is not None:
            model_combo.lineEdit().editingFinished.connect(refresh_tuning_fields)
        refresh_tuning_fields()

        # --- Commands tab
        commands_tab = QWidget()
        commands_layout = QVBoxLayout(commands_tab)
        commands_form = QFormLayout()
        begin_edit = QLineEdit(initial_cmd)
        resume_edit = QLineEdit(initial_resume_cmd)
        end_edit = QLineEdit(initial_end_cmd)
        commands_form.addRow("Begin command:", begin_edit)
        commands_form.addRow("Resume command:", resume_edit)
        commands_form.addRow("End / suspend command:", end_edit)
        commands_layout.addLayout(commands_form)
        reset_commands_btn = QPushButton("Reset commands to recommended")
        commands_layout.addWidget(reset_commands_btn)
        commands_note = QLabel(
            "Commands are passed to a shell, so ~ and $HOME work. Keep "
            "--suspend-on-start in the begin command for warm-engine mode; "
            "without it the tray cold-starts/ends on each key press."
        )
        commands_note.setWordWrap(True)
        commands_layout.addWidget(commands_note)
        commands_layout.addStretch(1)
        tabs.addTab(commands_tab, "Commands")

        def reset_commands():
            begin_edit.setText(recommended_begin_cmd())
            resume_edit.setText(DEFAULT_CONFIG["resume_cmd"])
            end_edit.setText(
                DEFAULT_CONFIG["end_cmd"]
                if "--suspend-on-start" in recommended_begin_cmd()
                else nerd_dictation_command("end")
            )

        reset_commands_btn.clicked.connect(reset_commands)

        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        layout.addWidget(box)

        def on_accept():
            model_text = model_combo.currentText().strip()
            model_path = Path(model_text).expanduser() if model_text else None
            if model_path is not None and not _looks_like_model_dir(model_path):
                QMessageBox.warning(
                    dlg,
                    "Model directory",
                    f"{model_text!r} does not look like a Vosk model directory.\n"
                    "Expected conf/mfcc.conf or am/final.mdl inside it.",
                )
                tabs.setCurrentWidget(model_tab)
                return

            new_model = str(model_path) if model_path else ""
            new_mic = mic_combo.currentData() or ""
            new_config_text = config_edit.toPlainText()
            config_changed = new_config_text != config_baseline["text"]
            if config_changed:
                ok, error = validate_user_config_text(new_config_text)
                if not ok:
                    QMessageBox.warning(
                        dlg,
                        "Dictation config",
                        f"Invalid nerd-dictation config:\n{error}",
                    )
                    tabs.setCurrentWidget(config_tab)
                    config_edit.setFocus()
                    return

            new_tuning = {key: float(spin.value()) for key, spin in spins.items()}
            old_tuning = tuning_state["initial_values"]
            tuning_changed = any(
                abs(new_tuning[key] - float(old_tuning.get(key, default))) > 1e-9
                for key, default in VOSK_ENDPOINT_DEFAULTS
            )
            if tuning_changed and (
                model_path is None
                or not (model_path / "conf" / "model.conf").is_file()
            ):
                QMessageBox.warning(
                    dlg,
                    "Vosk tuning",
                    "Cannot apply Vosk endpoint tuning because the selected model "
                    "has no conf/model.conf file.",
                )
                tabs.setCurrentWidget(tuning_tab)
                return

            new_hold_key = hold_key_state["value"].strip()
            hold_key_changed = new_hold_key != initial_hold_key
            if hold_key_changed and new_hold_key:
                try:
                    self.grabber.validate(new_hold_key)
                except Exception as e:
                    QMessageBox.warning(
                        dlg,
                        "Hold key",
                        f"Cannot bind {new_hold_key!r}:\n{e}",
                    )
                    tabs.setCurrentWidget(general_tab)
                    return

            new_begin_cmd = begin_edit.text().strip() or recommended_begin_cmd()
            new_resume_cmd = (
                resume_edit.text().strip() or DEFAULT_CONFIG["resume_cmd"]
            )
            warm_new_begin = "--suspend-on-start" in new_begin_cmd
            new_end_cmd = end_edit.text().strip() or (
                DEFAULT_CONFIG["end_cmd"]
                if warm_new_begin
                else nerd_dictation_command("end")
            )
            final_begin_cmd = new_begin_cmd
            if new_model != initial_model_normalized:
                final_begin_cmd = set_command_option(
                    final_begin_cmd, "--vosk-model-dir", new_model
                )
            if new_mic != initial_mic:
                final_begin_cmd = set_command_option(
                    final_begin_cmd, "--pulse-device-name", new_mic
                )
            begin_changed = final_begin_cmd != initial_cmd
            resume_changed = new_resume_cmd != initial_resume_cmd
            end_changed = new_end_cmd != initial_end_cmd
            enabled_changed = enabled_check.isChecked() != initial_enabled
            auto_pause_changed = (
                auto_pause_check.isChecked() != initial_auto_pause
            )
            auto_pause_full_changed = (
                auto_pause_full_check.isChecked() != initial_auto_pause_fullscreen
            )

            volume_available = (
                volume_slider.isEnabled()
                and volume_state["initial_percent"] is not None
            )
            new_volume = int(volume_slider.value()) if volume_available else None
            new_muted = (
                bool(mute_check.isChecked()) if mute_check.isEnabled() else None
            )
            volume_changed = volume_available and (
                new_volume != volume_state["initial_percent"]
                or (
                    new_muted is not None
                    and new_muted != volume_state["initial_muted"]
                )
            )
            if volume_changed:
                ok, error = set_source_audio(new_mic, new_volume, new_muted)
                if not ok:
                    QMessageBox.warning(
                        dlg,
                        "Input volume",
                        f"Could not set microphone input volume:\n{error}",
                    )
                    tabs.setCurrentWidget(model_tab)
                    return

            tuning_backup = None
            if tuning_changed:
                try:
                    tuning_backup = write_vosk_endpoint_values(
                        str(model_path), new_tuning
                    )
                except (OSError, ValueError) as e:
                    QMessageBox.warning(
                        dlg, "Vosk tuning", f"Could not update model.conf:\n{e}"
                    )
                    tabs.setCurrentWidget(tuning_tab)
                    return

            config_backup = None
            if config_changed:
                try:
                    _saved_path, config_backup = save_dictation_user_config(
                        new_config_text
                    )
                except (OSError, ValueError) as e:
                    QMessageBox.warning(
                        dlg, "Dictation config", f"Could not save config:\n{e}"
                    )
                    tabs.setCurrentWidget(config_tab)
                    return

            if hold_key_changed and self.state.recording:
                self._end_dictation()
            config_dirty = False
            if enabled_changed:
                self.config["enabled"] = enabled_check.isChecked()
                config_dirty = True
            if auto_pause_changed:
                self.config["auto_pause"] = auto_pause_check.isChecked()
                config_dirty = True
            if auto_pause_full_changed:
                self.config["auto_pause_fullscreen"] = (
                    auto_pause_full_check.isChecked()
                )
                config_dirty = True
            if hold_key_changed:
                with self.state.lock:
                    self.state.key_pressed = False
                self.state.bound_key = new_hold_key
                self.config["hold_key"] = new_hold_key
                config_dirty = True
            if begin_changed:
                self.state.begin_cmd = final_begin_cmd
                self.config["begin_cmd"] = final_begin_cmd
                config_dirty = True
            if resume_changed:
                self.state.resume_cmd = new_resume_cmd
                self.config["resume_cmd"] = new_resume_cmd
                config_dirty = True
            if end_changed:
                self.state.end_cmd = new_end_cmd
                self.config["end_cmd"] = new_end_cmd
                config_dirty = True
            if config_dirty:
                self._persist_config()
            if auto_pause_full_changed and self.monitor is not None:
                self.monitor.set_rules(
                    self.config.get("auto_pause_apps", DEFAULT_AUTO_PAUSE_APPS),
                    self.config.get("auto_pause_fullscreen", True),
                )

            engine_restart = begin_changed or tuning_changed
            activation_changed = (
                enabled_changed
                or hold_key_changed
                or auto_pause_changed
                or auto_pause_full_changed
            )
            if engine_restart:
                self._stop_engine()
                self._refresh_activation()
            elif activation_changed:
                self._refresh_activation()
            config_reloaded = False
            if (
                config_changed
                and not engine_restart
                and self._daemon_proc is not None
                and self._daemon_ready
            ):
                config_reloaded = self._send_daemon_signal(signal.SIGHUP)

            messages = ["Settings saved."]
            if tuning_backup:
                messages.append(f"Vosk config backup: {tuning_backup}")
            if config_changed:
                messages.append(
                    f"Dictation config saved: {config_path}"
                    + (f" (backup: {config_backup})" if config_backup else "")
                )
            if engine_restart:
                messages.append("Dictation engine restarted.")
            elif config_reloaded:
                messages.append("Dictation config reloaded.")
            logger.info("Settings updated")
            self._show_message("\n".join(messages), 4000)
            dlg.accept()

        box.accepted.connect(on_accept)
        box.rejected.connect(dlg.reject)
        dlg.resize(800, 560)
        dlg.exec()

    @staticmethod
    def _browse_model_dir(parent, combo):
        start_dir = combo.currentText().strip()
        if not start_dir or not Path(start_dir).expanduser().is_dir():
            detected = detect_model_dir()
            start_dir = str(detected) if detected else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(
            parent, "Select Vosk model directory", start_dir
        )
        if chosen:
            combo.setEditText(chosen)

    # -- cleanup ----------------------------------------------------------

    def clean_up(self):
        warm = self._warm_mode()
        if self.state.recording:
            if warm:
                cmd = self.state.end_cmd.strip()
                if cmd:
                    try:
                        subprocess.run(
                            cmd,
                            shell=True,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                        )
                        time.sleep(0.3)
                    except Exception:
                        pass
            else:
                cmd = self.state.end_cmd.strip() or nerd_dictation_command("end")
                try:
                    subprocess.run(
                        cmd,
                        shell=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                    )
                except Exception:
                    pass
            self.state.recording = False

        self._warm_target = False
        self._stop_warm_command()
        self._stop_warm_daemon()
        self._stop_direct_process()

        for proc in list(self._end_procs):
            if proc.state() != QProcess.ProcessState.NotRunning:
                if not proc.waitForFinished(1000):
                    proc.kill()
                    proc.waitForFinished(300)
        self._end_procs.clear()

        if getattr(self, "_signal_timer", None) is not None:
            self._signal_timer.stop()
        for sig, handler in getattr(self, "_prev_signal_handlers", {}).items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        self._stop_ipc_server()
        if self.monitor is not None:
            self.monitor.close()
            self.monitor = None
        if getattr(self, "grabber", None) is not None:
            self.grabber.close()
        if getattr(self, "_instance_lock", None) is not None:
            self._instance_lock.unlock()
            self._instance_lock = None
        logger.info("Shutdown complete")


def build_arg_parser():
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description=(
            "X11 system tray hold-to-talk dictation launcher for nerd-dictation. "
            "Run without command flags to start the tray; command flags are sent "
            "to the running instance over a local socket."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "-l",
        "--log-level",
        type=str.upper,
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        default="WARNING",
        help="Set logging level (default: WARNING)",
    )
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument(
        "--begin",
        action="store_true",
        help="Start dictation in the running instance",
    )
    commands.add_argument(
        "--end",
        action="store_true",
        help="End active dictation in the running instance",
    )
    commands.add_argument(
        "--toggle",
        action="store_true",
        help="Toggle dictation in the running instance",
    )
    commands.add_argument(
        "--suspend",
        action="store_true",
        help="Suspend active dictation (alias for --end)",
    )
    commands.add_argument(
        "--resume",
        action="store_true",
        help="Resume dictation (alias for --begin)",
    )
    commands.add_argument(
        "--status",
        action="store_true",
        help="Print live status from the running instance",
    )
    commands.add_argument(
        "--exit",
        action="store_true",
        help="Ask the running instance to exit",
    )
    commands.add_argument(
        "--list-mics",
        action="store_true",
        help="List available PulseAudio/PipeWire audio sources and exit",
    )
    commands.add_argument(
        "--test-mic",
        nargs="?",
        type=float,
        const=3.0,
        metavar="SECONDS",
        help="Record a short WAV from the configured microphone to diagnose audio input (default: 3 seconds)",
    )
    return parser


def _cli_command_from_args(args):
    if args.begin or args.resume:
        return "begin"
    if args.end or args.suspend:
        return "end"
    if args.toggle:
        return "toggle"
    if args.status:
        return "status"
    if args.exit:
        return "exit"
    return None


def send_ipc_command(command, timeout=3.0):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(IPC_SOCKET_PATH))
    except OSError:
        sock.close()
        return None
    try:
        sock.sendall((command + "\n").encode("utf-8"))
        chunks = []
        while True:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
    finally:
        sock.close()
    raw = b"".join(chunks).decode("utf-8", "replace").strip()
    if not raw:
        return {"ok": False, "message": "No response from the running instance."}
    try:
        return json.loads(raw)
    except ValueError:
        return {"ok": False, "message": raw}


def main():
    parser = build_arg_parser()
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.list_mics:
        print(format_audio_sources())
        sys.exit(0)
    if args.test_mic is not None:
        sys.exit(run_audio_test(args.test_mic))
    command = _cli_command_from_args(args)
    if command is not None:
        response = send_ipc_command(command)
        if response is None:
            print(f"{APP_NAME}: not running", file=sys.stderr)
            sys.exit(1)
        message = response.get("message", "")
        if response.get("ok"):
            if message:
                print(message)
            sys.exit(0)
        if message:
            print(f"{APP_NAME}: {message}", file=sys.stderr)
        sys.exit(1)

    app = TrayApp([sys.argv[0]])
    try:
        exit_code = app.exec()
    finally:
        app.clean_up()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
