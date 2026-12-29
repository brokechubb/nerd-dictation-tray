# nerd-dictation-tray

A Linux X11 system-tray app for [nerd-dictation](https://github.com/ideasman42/nerd-dictation) that provides **hold-to-talk (push-to-talk) offline speech-to-text and voice typing**, warm model loading, and auto-pause for fullscreen windows, games, etc.

Hold a global hotkey to dictate, release it to finish. The tray keeps the accurate Vosk speech-recognition model warm in memory so dictation starts immediately instead of reloading the model on every key press.

- Project repository:
  <https://github.com/brokechubb/nerd-dictation-tray>

## About nerd-dictation

[nerd-dictation](https://github.com/ideasman42/nerd-dictation) is an offline
speech-to-text utility for desktop Linux by Campbell Barton
([ideasman42](https://github.com/ideasman42)). It is a standalone Python
script that uses the [VOSK-API](https://github.com/alphacep/vosk-api) for
speech recognition and exposes `begin`/`end` commands for triggering
dictation.

- Upstream GitHub repository:
  <https://github.com/ideasman42/nerd-dictation>
- VOSK speech recognition API:
  <https://github.com/alphacep/vosk-api>
- Available VOSK models:
  <https://alphacephei.com/vosk/models>

`nerd-dictation-tray` is an independent companion front-end; it does not
include nerd-dictation itself. You need to install nerd-dictation separately
and make it available in `PATH` (or at `~/bin/nerd-dictation`).

### Installing nerd-dictation

See the upstream README for current instructions. A typical setup:

```sh
# Install VOSK for Python and fetch nerd-dictation
python3 -m pip install --user vosk
git clone https://github.com/ideasman42/nerd-dictation.git
cd nerd-dictation

# Download and unpack a VOSK model (start with small for testing,
# or use the larger accurate model for better dictation)
wget https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip
unzip vosk-model-small-en-us-0.15.zip
mkdir -p ~/.config/nerd-dictation
mv vosk-model-small-en-us-0.15 ~/.config/nerd-dictation/model

# Make the script available in PATH (example)
ln -s "$PWD/nerd-dictation" ~/.local/bin/nerd-dictation
```

nerd-dictation reads its default model from
`~/.config/nerd-dictation/model` and its optional user configuration from
`~/.config/nerd-dictation/nerd-dictation.py`. This tray app detects the best
available model directory and launches nerd-dictation in warm suspended mode
(`--suspend-on-start`), then resumes/suspends it with the hold key.

## Features

- **Hold-to-talk hotkey:** press and hold to record, release to finish.
- **Key capture dialog:** set the hold key by pressing it, including combinations such as `<Super>d` or `<Ctrl><Alt>Delete`.
- **Warm model engine:** keeps `nerd-dictation begin --suspend-on-start` running and uses `resume`/`suspend` signals directly.
- **Optimized defaults:** 16 kHz audio matching the Vosk model, responsive `--idle-time`, and automatic best-model detection.
- **Custom icons:** a speech-bubble waveform icon set that follows the panel icon style:
  - blue waveform while the model is loading
  - white cut-out waveform when ready
  - red waveform while recording
  - muted pause icon when disabled or auto-paused
- **Single instance:** launching the app while it is already running exits cleanly without starting a second tray icon.
- **Tray enable/disable:** manually enable or disable dictation from the right-click menu.
- **Auto-pause:** automatically disable dictation for fullscreen windows, games, etc.
  - Choose auto-pause apps from a checklist of currently open application windows.
  - Advanced case-insensitive regex patterns and `!` exclusions are supported.
  - App patterns are disabled by default; optional Steam/Proton/Wine example patterns are available in the pattern editor and below.
- **Live status window:** Markdown-formatted status with color-coded state, version, engine info, and commands that updates while open.
- **Settings dialog:** a tabbed settings window containing all configuration:
  - **General:** enable dictation, change the hold key, toggle auto-pause for listed apps/fullscreen windows, and open the auto-pause app/pattern editors.
  - **Model & audio:** pick an installed Vosk model directory (or browse for one), choose a PulseAudio/PipeWire source, adjust input volume and mute, refresh sources, and run a microphone test.
  - **Vosk tuning:** inspect and edit the selected model's endpoint trailing-silence thresholds, with stock/responsive presets, backups, and automatic engine restart.
  - **Dictation config:** edit the nerd-dictation user config (`~/.config/nerd-dictation/nerd-dictation.py`) in a code editor with Python syntax validation, `nerd_dictation_process` check, backups, template reload, and live reload of the running engine.
  - **Commands:** edit/reset the begin, resume, and end/suspend commands.
- **Chat-focused dictation config included:** bundle a ready-to-use nerd-dictation post-processing config for conversational text: spoken punctuation/symbols with clean spacing, quote/parenthesis handling, sentence capitalization, common chat/tech acronyms, filler-word cleanup, and phrase-based control keys; install or restore it from Settings. Recommended begin command converts spoken numbers ≥ 2 to digits while keeping “one/first/second” natural and without ordinal suffixes.
- **Audio diagnostics:** `--list-mics` lists PulseAudio/PipeWire sources and marks the configured microphone; `--test-mic [SECONDS]` records a short WAV and reports signal levels.
- **CLI control:** send `--begin`, `--end`, `--toggle`, `--status`, `--exit`, etc. to the running tray via a local socket.
- **Configurable commands:** customize the start, resume, and end/suspend commands.
- **Logging and graceful shutdown:** configurable `--log-level`, clean handling of `SIGINT`/`SIGTERM`/`SIGHUP`.
- **No external icon assets:** icons are rendered in code at multiple sizes.

## Requirements

- Linux with an **X11** session (XInput2 is required).
  - **Wayland is not supported** (the tray needs X11 global key monitoring and window introspection). Use an Xorg/X11 session.
- Python 3.10 or newer.
- [PyQt6](https://pypi.org/project/PyQt6/)
- System libraries: `libX11`, `libXi`
- [nerd-dictation](https://github.com/ideasman42/nerd-dictation) in `PATH` (or at `~/bin/nerd-dictation`) with the `vosk` Python package installed.
- A Vosk model, normally at `~/.config/nerd-dictation/model` or under `/usr/share/vosk-models/`.
- Audio recording for nerd-dictation: `parec` (PipeWire/PulseAudio) by default.
- Input simulation for nerd-dictation: typically `xdotool` (X11 only).

### Package examples

Arch Linux:

```sh
sudo pacman -S python-pyqt6 libx11 libxi pipewire-pulse xdotool
```

Debian / Ubuntu (X11 session):

```sh
sudo apt update
sudo apt install python3-pyqt6 libx11-6 libxi6 libxkbcommon-x11-0 \
    libxcb-cursor0 libegl1 libgl1 xdotool pulseaudio-utils
# Install nerd-dictation and vosk separately, then place/download a Vosk model.
```

Notes:

- `pulseaudio-utils` provides `parec` for both PulseAudio and PipeWire's PulseAudio compatibility layer.
- On a PipeWire system you can alternatively run nerd-dictation with `--input PW-CAT` and install `pipewire-bin`, if you prefer.
- If you use `pipx`/PyPI wheels for PyQt6 instead of `python3-pyqt6`, keep the X11/Qt runtime libraries above installed.

## Installation

From a clone of this repository:

```sh
# Recommended: isolated CLI install
pipx install .

# Or install into the current Python environment
python3 -m pip install --user .
```

This installs the `nerd-dictation-tray` command.

Debian / Ubuntu example using the system PyQt6 package (avoids PEP 668
externally-managed-environment restrictions on `pip install --user`):

```sh
sudo apt install python3-pyqt6 python3-venv
python3 -m venv --system-site-packages ~/.local/share/nerd-dictation-tray/venv
~/.local/share/nerd-dictation-tray/venv/bin/pip install .
mkdir -p ~/.local/bin
ln -sf ~/.local/share/nerd-dictation-tray/venv/bin/nerd-dictation-tray ~/.local/bin/nerd-dictation-tray
```

Alternatively install [pipx](https://pipx.pypa.io/) (`sudo apt install pipx`
on Debian/Ubuntu), run `pipx ensurepath`, then `pipx install .`.

You can also run directly from the checkout without installing:

```sh
python3 -m nerd_dictation_tray
```

## Usage

1. Start `nerd-dictation-tray`.
2. Right-click the tray icon.
3. Open **Settings… → General**, choose **Set hold key…**, and press the key or key combination to use.
4. Wait for the blue loading waveform to return to the idle icon (the model is loaded once).
5. Hold the key, speak, and release it.

The hotkey is monitored passively via XInput2 raw events, so the key event still reaches the focused application. Prefer an uncommon hold key such as `F9`, `Pause`, or `<Shift>F1` to avoid triggering application shortcuts.

### Tray menu

- **Enabled** — quick toggle to enable or disable dictation.
- **Settings…** — all configuration:
  - **General:** enabled checkbox, hold key capture, auto-pause toggles, and buttons for **Configure auto-pause apps…** and **Edit auto-pause patterns…**.
  - **Model & audio:** choose a Vosk model directory and PulseAudio/PipeWire microphone source; adjust input volume (0–100%), mute, refresh sources, and run **Test microphone (3 s)**.
  - **Vosk tuning:** edit the selected model's endpoint trailing-silence thresholds (rule 2/3/4), load stock defaults or the responsive preset (0.25/0.25/0.3 s), reload from disk, and apply with a timestamped backup of `conf/model.conf`. Changing values restarts the dictation engine.
  - **Dictation config:** edit `~/.config/nerd-dictation/nerd-dictation.py`; Save validates Python syntax and the required `nerd_dictation_process(text)` function, backs up the old file, and reloads a running engine. You can also reload from disk or load the bundled basic template (saves on OK).
  - **Commands:** edit the begin/resume/end commands or reset them to recommended values. Keep `--suspend-on-start` in the begin command for warm mode.
- **Status** — live Markdown-formatted status dialog.
- **Quit** — exit the tray.

### Microphone input volume

The **Input volume** slider and **Mute** checkbox in **Settings… → Model & audio** control the PulseAudio/PipeWire source volume used by dictation (via `pactl`). This is the same software source volume shown in `pavucontrol`’s **Input Devices** tab; `wpctl set-volume @DEFAULT_AUDIO_SOURCE@ 0.90` works too.

Some USB microphones such as the HyperX SoloCast also expose a separate hardware capture gain in ALSA. That is adjusted with `alsamixer -c 0` (or `amixer -c 0 sset Mic 78%`) and is independent of the PipeWire source volume. If a volume slider in `pavucontrol` appears not to change the hardware level, check **Input Devices** rather than **Output Devices**, and check the card’s ALSA `Mic` capture control.

Left-clicking the tray icon does nothing; use right-click for the menu.

### Command-line control

A running instance listens on a per-user local socket. Send commands from a terminal or a desktop shortcut:

```sh
nerd-dictation-tray --begin      # start dictation
nerd-dictation-tray --end        # end active dictation
nerd-dictation-tray --toggle     # toggle dictation
nerd-dictation-tray --resume     # alias for --begin
nerd-dictation-tray --suspend    # alias for --end
nerd-dictation-tray --status     # print live status
nerd-dictation-tray --exit       # ask the running tray to quit
```

Other options:

```sh
nerd-dictation-tray --version
nerd-dictation-tray --help
nerd-dictation-tray --log-level DEBUG
```

Audio diagnostics (work without a running tray):

```sh
nerd-dictation-tray --list-mics        # list sources; * marks configured/system default
nerd-dictation-tray --test-mic         # record 3 seconds and report peak/RMS levels
nerd-dictation-tray --test-mic 5       # record 5 seconds
```

The tray must already be running for control flags (`--begin`, `--end`, etc.). Normal startup uses the single-instance lock; duplicate launches exit without starting a second tray.

## Configuration

Configuration is stored at:

```text
~/.config/nerd-dictation-tray/config.json
```

Example:

```json
{
  "hold_key": "F9",
  "enabled": true,
  "auto_pause": true,
  "auto_pause_fullscreen": true,
  "auto_pause_apps": [],
  "begin_cmd": "nerd-dictation begin --suspend-on-start --verbose 1 --sample-rate 16000 --idle-time 0.05 --full-sentence --numbers-as-digits --numbers-min-value 2 --numbers-no-suffix --vosk-model-dir ~/.config/nerd-dictation/model",
  "resume_cmd": "nerd-dictation resume",
  "end_cmd": "nerd-dictation suspend"
}
```

### Auto-pause matching

Each `auto_pause_apps` entry is a case-insensitive regular expression matched against:

- window title
- `WM_CLASS`
- process name, executable path, and command line (including ancestors)

Prefix an entry with `!` to exclude matching apps. For example:

```json
"auto_pause_apps": [
  "firefox",
  "steam_app_\\d+",
  "!^firefox$"
]
```

Example patterns for detecting running Steam/Proton/Wine games are **not enabled by default**. You can insert them with **Insert examples** in **Edit auto-pause patterns…**, or add them manually:

```json
"auto_pause_apps": [
  "^wine(?:64)?(?:-preloader)?$|[/\\\\]wine(?:64)?(?:-preloader)?(?=$|[/\\\\\\s\"'])|^wineserver$",
  "^proton(?:[-_][a-z0-9.]+)?$|[/\\\\]proton(?:[-_][a-z0-9.]+)?(?=$|[/\\\\\\s\"'])",
  "pressure-vessel|gamescope|steam_app_\\d+"
]
```

The open-application checklist stores exact patterns for selected apps and adds exclusions when unchecking an app already covered by a broad pattern.

### Basic nerd-dictation user config

A ready-to-use nerd-dictation post-processing script is bundled at
`nerd_dictation_tray/templates/nerd-dictation.py`. Edit or install it through
**Settings… → Dictation config** (use **Load bundled template** and **OK** to
restore it), or manually:

```sh
mkdir -p ~/.config/nerd-dictation
cp nerd_dictation_tray/templates/nerd-dictation.py \
   ~/.config/nerd-dictation/nerd-dictation.py
```

The bundled config is tuned for general conversation/chat:

- Spoken punctuation (`comma`, `period`/`full stop`, `question mark`,
  `exclamation mark`/`exclamation point`, `colon`, `semicolon`, `ellipsis`,
  `dot dot dot`) with clean spacing, including quotes, parentheses, brackets,
  hyphens, and symbols such as `slash`, `underscore`, `at sign`, `hashtag`,
  `percent`, `plus sign`, and `pipe symbol`.
- Sentence capitalization, including after `.`, `?`, `!`, and newlines.
- Conservative whole-word fixes for common chat/tech terms (`i` → `I`,
  `i'm` → `I'm`, `ok` → `OK`, `api` → `API`, `linux` → `Linux`, `github` →
  `GitHub`, `iphone` → `iPhone`, etc.).
- Removes pure filler words (`um`, `uh`, `uhm`, `erm`).
- Phrase-based control keys so ordinary words stay untouched:

| Spoken phrase | Effect |
| --- | --- |
| `press tab`, `tab key` | Tab |
| `press backspace`, `backspace key` | Backspace |

**Enter/new-line commands are intentionally omitted** for chat safety,
because Return commonly sends the current message in chat apps. If your
target app uses Return for newlines, add `"press enter": "\r"` to
`REPLACEMENTS` in the config. Ordinary words such as “enter the house” or
“new line” are left as text. You can edit the installed file freely to add
or remove commands.

The recommended begin command also includes:

```text
--numbers-as-digits --numbers-min-value 2 --numbers-no-suffix
```

This converts spoken numbers of 2 or more to digits (`two minutes` → `2 minutes`)
while keeping `one`, `no one`, `first`, and `second` as words, avoiding “no 1”
and “1st/2nd” oddities. Combine with the `vosk-model-en-us-0.22` model and
stock Vosk endpoint timings for the best general chat accuracy.

### Vosk responsiveness tuning

Vosk's default trailing-silence rules can make final results feel delayed.
Open **Settings… → Vosk tuning** to view and edit the selected model's
endpoint timings:

```ini
--endpoint.rule2.min-trailing-silence=0.5
--endpoint.rule3.min-trailing-silence=1.0
--endpoint.rule4.min-trailing-silence=2.0
```

The tab provides **Stock defaults** (0.50 / 1.00 / 2.00 s) and **Responsive
preset** (0.25 / 0.25 / 0.30 s) buttons, plus **Reload** to reread the file.
On **OK**, changes are written to the selected model's `conf/model.conf`
after creating a timestamped backup (`model.conf.bak-YYYYMMDD-HHMMSS`) and
the dictation engine is restarted.

**Accuracy tradeoff:** aggressive endpointing can cut sentences at short
pauses and reduce recognition context, so leave the model defaults unless
latency is a real problem. Restore a backup or choose **Stock defaults** and
apply to reset.

The tray also waits until the warm engine has drained buffered audio and
finished any progressive typing before suspending it. This prevents trailing
words being dropped and avoids duplicate output from interrupting
nerd-dictation while it is still typing.

### Model selection

The **Settings… → Model & audio** tab lists Vosk models found in
`~/.config/nerd-dictation/model`, `~/.config/vosk-models/`, and
`/usr/share/vosk-models/`. Current English Vosk models from the
[Vosk model list](https://alphacephei.com/vosk/models):

| Model | Size | Reported WER (LibriSpeech / TED-LIUM) | Notes |
| --- | --- | --- | --- |
| `vosk-model-en-us-0.22` | 1.8 GB | 5.69 / 6.05 | Accurate general US English; good balanced default for dictation |
| `vosk-model-en-us-0.42-gigaspeech` | 2.3 GB | 5.64 / 6.24 | Trained on GigaSpeech; good for podcast-like speech, slightly less accurate on TED/call-center audio |
| `vosk-model-en-us-0.22-lgraph` | 128 MB | 7.82 / 8.20 | Dynamic graph; supports grammar/vocabulary restriction, lower accuracy and memory use |
| `vosk-model-small-en-us-0.15` | 40 MB | 9.85 / 10.38 | Fast/low-memory model for quick startup or constrained systems |

The large models can use several GB of RAM; choose the small model if
startup time or memory is more important than accuracy. For general
conversation/chat, `vosk-model-en-us-0.22` is the better balanced choice:
GigaSpeech scores slightly better on read/podcast speech but is worse on
short commands and TED-style speech. To test another model, unpack it into
`~/.config/vosk-models/<model-name>` (or browse for its directory in the
tray dialog). Restart or select the model to reload it.

### Python / Vosk environment

`nerd-dictation` is a Python script that imports `vosk`. Its shebang (`#!/usr/bin/env python3`) may point at a Python that does not have `vosk` installed. On startup the tray searches `python3`, `python`, and pyenv interpreters for one that can import `vosk`, and uses that interpreter with the nerd-dictation script. If you use a custom Python environment, set the begin command accordingly.

## Autostart

A desktop entry is provided in `contrib/nerd-dictation-tray.desktop`.

```sh
mkdir -p ~/.config/autostart
cp contrib/nerd-dictation-tray.desktop ~/.config/autostart/
```

## Troubleshooting

- **Status and logs:** open **Status** in the tray menu, or run
  `nerd-dictation-tray --status`; start the tray with
  `nerd-dictation-tray --log-level DEBUG` for detailed logs.
- **Nothing is typed:** check the icon state (a blue loading waveform means
  the model is still loading). Make sure the text field is focused and that
  `nerd-dictation` and its Python `vosk` module are installed and working.
- **Wrong or silent microphone:** run `nerd-dictation-tray --list-mics` to
  see available sources, then `nerd-dictation-tray --test-mic 5` to record a
  short WAV and check peak/RMS levels. Play it with
  `paplay /tmp/nerd-dictation-tray-mic-test.wav`. If the level is very low,
  check mute/input volume or pick a different source in **Settings… →
  Model & audio**.
- **No text while a game/fullscreen app is active:** auto-pause is probably
  working. Disable **Pause while a fullscreen window is active** or review
  the patterns in **Settings… → General → Edit auto-pause patterns…**.
- **Hotkey triggers an application shortcut:** the hold key is monitored
  passively but still reaches the focused app. Choose a less common key
  such as `F9`, `Pause`, or `<Shift>F1` in **Settings… → General → Set hold
  key…**.
- **Wayland:** not supported; use an X11/Xorg session.
- **Results feel slow or sentences split too often:** open **Settings… →
  Vosk tuning** to review the trailing-silence values (use **Stock defaults**
  to undo aggressive tuning), or try the smaller/faster model if startup is
  slow.
- **Custom start command issues:** **Settings… → Commands → Reset commands
  to recommended** restores the built-in commands. Keep
  `--suspend-on-start` for warm-engine mode.

## Related projects

- [nerd-dictation](https://github.com/ideasman42/nerd-dictation) — the
  offline Vosk-based dictation engine used by this tray.
- [VOSK-API](https://github.com/alphacep/vosk-api) and
  [Vosk models](https://alphacephei.com/vosk/models) — speech recognition
  library and downloadable models.
- [Elograf](https://github.com/papoteur-mga/elograf) — another desktop voice
  dictation front-end.
- [Numen](https://git.sr.ht/~geb/numen) — hands-free voice control for Linux
  using phonetic syllables and spoken command phrases (inspiration for the
  phrase-based command approach).

These are independent projects with their own licenses; this project does
not include their code.

## Development

```sh
python3 -m pip install ".[test]"
python3 -m pytest
python3 -m py_compile nerd_dictation_tray/app.py
python3 -m nerd_dictation_tray
```

GitHub Actions runs the test suite and builds the wheel on pushes and pull
requests (`.github/workflows/ci.yml`).

## License

MIT — see [LICENSE](LICENSE).
