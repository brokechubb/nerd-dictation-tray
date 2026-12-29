"""Basic user configuration for nerd-dictation.

Install this file as:
    ~/.config/nerd-dictation/nerd-dictation.py

or use nerd-dictation-tray -> "Install basic dictation config…".

Spoken words are converted into punctuation, symbols, and basic control keys.
With nerd-dictation's default XDOTOOL input tool:
    "\r"  = Enter / Return
    "\t"  = Tab
    "\x08" = Backspace
"""

import re

# Spoken word/phrase -> output text or control character.
REPLACEMENTS = {
    # Sentence punctuation
    "period": ".",
    "full stop": ".",
    "comma": ",",
    "question mark": "?",
    "exclamation mark": "!",
    "exclamation point": "!",
    "colon": ":",
    "semicolon": ";",
    # Common symbols
    "dash": "-",
    "hyphen": "-",
    "underscore": "_",
    "slash": "/",
    "backslash": "\\",
    "at sign": "@",
    "hash": "#",
    "dollar sign": "$",
    "percent": "%",
    "ampersand": "&",
    "asterisk": "*",
    "plus": "+",
    "equals": "=",
    "less than": "<",
    "greater than": ">",
    "pipe": "|",
    "tilde": "~",
    "caret": "^",
    "equals sign": "=",
    # Brackets and quotes
    "open paren": "(",
    "close paren": ")",
    "open bracket": "[",
    "close bracket": "]",
    "open brace": "{",
    "close brace": "}",
    "open quote": '"',
    "close quote": '"',
    "double quote": '"',
    "single quote": "'",
    "apostrophe": "'",
    # Basic control keys (xdotool / X11)
    "enter": "\r",
    "new line": "\r",
    "newline": "\r",
    "tab": "\t",
    "backspace": "\x08",
    "space": " ",
}

# Common capitalization/acronym fixes.
WORD_FIXES = {
    "i": "I",
    "i'm": "I'm",
    "i've": "I've",
    "i'll": "I'll",
    "i'd": "I'd",
    "api": "API",
    "linux": "Linux",
}

WORD_FIXES_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(word) for word in WORD_FIXES) + r")\b",
    re.IGNORECASE,
)


def nerd_dictation_process(text):
    """Post-process text transcribed by nerd-dictation."""
    # Longer phrases first so "question mark" wins before a shorter match.
    for phrase in sorted(REPLACEMENTS, key=len, reverse=True):
        replacement = REPLACEMENTS[phrase]
        text = re.sub(
            r"\b" + re.escape(phrase) + r"\b",
            lambda _match, value=replacement: value,
            text,
            flags=re.IGNORECASE,
        )

    # Tidy spacing introduced around spoken punctuation/control words.
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)
    text = re.sub(r"([(\[{\"'])[ \t]+", r"\1", text)
    text = re.sub(r"[ \t]+([)\]}])", r"\1", text)
    text = re.sub(r"[ \t]*([\r\t\x08])[ \t]*", r"\1", text)
    text = re.sub(r" {2,}", " ", text)

    def fix_word(match):
        word = match.group(0)
        return WORD_FIXES.get(word.lower(), word)

    text = WORD_FIXES_RE.sub(fix_word, text)
    return text
