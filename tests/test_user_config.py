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


def test_template_punctuation_and_quotes():
    process = load_template_module()["nerd_dictation_process"]
    assert process("hello comma world period") == "Hello, world."
    assert process("what is this question mark") == "What is this?"
    assert process("open paren hello close paren") == "(Hello)"
    assert process("hello open quote world close quote there") == 'Hello "world" there'
    assert process('open quote hello world close quote') == '"Hello world"'
    assert process("hello open quote world close quote comma next") == 'Hello "world", next'
    assert process("hello open paren world comma again close paren period") == (
        "Hello (world, again)."
    )
    assert process("this is a test ellipsis next sentence period") == (
        "This is a test... Next sentence."
    )


def test_template_symbols_and_hyphenation():
    process = load_template_module()["nerd_dictation_process"]
    assert process("use slash and underscore and at sign") == "Use / and _ and @"
    assert process("50 percent of people period") == "50% of people."
    assert process("e hyphen mail and well hyphen known") == "E-mail and well-known"
    assert process("hashtag chat period") == "# chat."


def test_template_chat_capitalization_and_fillers():
    process = load_template_module()["nerd_dictation_process"]
    assert process("um hello uh i use linux and the api on github period") == (
        "Hello I use Linux and the API on GitHub."
    )
    assert process("ok sounds good period") == "OK sounds good."
    assert process("my iphone is broken period") == "My iPhone is broken."
    assert process("what is this question mark next sentence period") == (
        "What is this? Next sentence."
    )
    assert process("im fine period") == "I'm fine."
    assert process("it apostrophe s fine period") == "It's fine."
    assert process("they apostrophe re here period") == "They're here."
    assert process("um uh") == ""


def test_template_control_keys_are_phrase_based_and_no_enter():
    process = load_template_module()["nerd_dictation_process"]
    assert process("hello press tab world") == "Hello\tworld"
    assert process("hello press backspace") == "Hello\x08"
    # Enter/new-line commands are intentionally disabled for chat safety.
    assert process("hello press enter world") == "Hello press enter world"
    assert process("hello new line world") == "Hello new line world"


def test_template_ordinary_words_are_not_rewritten():
    process = load_template_module()["nerd_dictation_process"]
    assert process("i have entered the building") == "I have entered the building"
    assert process("when you get here enter the house") == "When you get here enter the house"
    assert process("open a new tab in the browser") == "Open a new tab in the browser"
    assert process("outer space is big") == "Outer space is big"
    assert process("open the windows period") == "Open the windows."
