from nerd_dictation_tray import app


def load_template_module():
    source = app.basic_user_config_template()
    namespace = {}
    exec(compile(source, "nerd-dictation.py", "exec"), namespace)
    return namespace


def test_template_is_packaged_and_has_processor():
    source = app.basic_user_config_template()
    assert "def nerd_dictation_process(text):" in source
    namespace = load_template_module()
    assert callable(namespace["nerd_dictation_process"])


def test_template_basic_punctuation_and_spacing():
    process = load_template_module()["nerd_dictation_process"]
    assert process("hello comma world period") == "hello, world."
    assert process("what is this question mark") == "what is this?"
    assert process("open paren hello close paren") == "(hello)"


def test_template_control_keys_and_capitalization():
    process = load_template_module()["nerd_dictation_process"]
    assert process("hello press enter world") == "hello\rworld"
    assert process("hello enter key world") == "hello\rworld"
    assert process("hello press tab world") == "hello\tworld"
    assert process("hello press backspace") == "hello\x08"
    assert process("press space world") == " world"
    assert process("i use linux and the api") == "I use Linux and the API"


def test_template_ordinary_words_do_not_trigger_control_keys():
    process = load_template_module()["nerd_dictation_process"]
    assert process("i have entered the building") == "I have entered the building"
    assert process("when you get here enter the house") == "when you get here enter the house"
    assert process("open a new tab in the browser") == "open a new tab in the browser"
    assert process("outer space is big") == "outer space is big"
