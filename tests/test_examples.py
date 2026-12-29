import re

from nerd_dictation_tray import app


def test_model_helpers_and_constants():
    assert app.APP_NAME == "nerd-dictation-tray"
    assert re.match(r"^\d+\.\d+\.\d+$", app.__version__)


def test_recommended_begin_cmd_includes_chat_number_flags():
    command = app.recommended_begin_cmd()
    assert "--full-sentence" in command
    assert "--numbers-as-digits" in command
    assert "--numbers-min-value 2" in command
    assert "--numbers-no-suffix" in command
