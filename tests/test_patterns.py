import re

from nerd_dictation_tray import app


def classify(info, patterns, fullscreen=False, pause_fullscreen=True):
    includes, excludes = app.compile_auto_pause_patterns(patterns)
    return app.classify_window_info(
        info,
        includes,
        excludes,
        fullscreen=fullscreen,
        pause_fullscreen=pause_fullscreen,
    )


def test_default_patterns_are_empty_and_examples_compile():
    assert app.DEFAULT_AUTO_PAUSE_APPS == []
    assert app.DEFAULT_CONFIG["auto_pause_apps"] == []
    assert app.EXAMPLE_AUTO_PAUSE_APPS
    for pattern in app.EXAMPLE_AUTO_PAUSE_APPS:
        re.compile(pattern)


def test_no_app_patterns_blocks_only_fullscreen():
    info = {"title": "World of Warcraft", "wm_class": "wow.exe", "process": "Wow.exe"}
    assert classify(info, []) == (False, "")
    blocked, reason = classify(info, [], fullscreen=True)
    assert blocked and "fullscreen window" in reason
    assert classify(info, [], fullscreen=True, pause_fullscreen=False) == (False, "")


def test_examples_detect_steam_proton_and_wine_processes():
    examples = app.EXAMPLE_AUTO_PAUSE_APPS
    proton = {
        "title": "Game",
        "wm_class": "game",
        "process": (
            "/home/user/.steam/steam/steamapps/common/"
            "Proton 9.0/proton waitforexitandrun game.exe"
        ),
    }
    pressure = {
        "title": "Game",
        "wm_class": "game",
        "process": "/usr/lib/pressure-vessel/wrap game",
    }
    steam_app = {"title": "Game", "wm_class": "steam_app_123", "process": "game"}
    wine = {"title": "Game", "wm_class": "game", "process": "wine64-preloader"}
    for info in (proton, pressure, steam_app, wine):
        blocked, reason = classify(info, examples)
        assert blocked, info
        assert "app match:" in reason


def test_examples_do_not_match_plain_titles():
    examples = app.EXAMPLE_AUTO_PAUSE_APPS
    for title in ("Proton Mail", "Wine tasting notes", "World of Warcraft"):
        info = {"title": title, "wm_class": "firefox", "process": "firefox"}
        assert classify(info, examples) == (False, "")


def test_inclusions_exclusions_and_invalid_patterns():
    info = {"title": "Firefox", "wm_class": "firefox Firefox", "process": "firefox"}
    assert classify(info, ["firefox"])[0] is True
    assert classify(info, ["firefox", "!^firefox$"])[0] is False
    assert classify(info, ["[not-a-regex"])[0] is False
    assert classify(info, ["!^firefox$"])[0] is False
