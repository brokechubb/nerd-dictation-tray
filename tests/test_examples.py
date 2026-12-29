import re

from nerd_dictation_tray import app


def test_model_helpers_and_constants():
    assert app.APP_NAME == "nerd-dictation-tray"
    assert re.match(r"^\d+\.\d+\.\d+$", app.__version__)
