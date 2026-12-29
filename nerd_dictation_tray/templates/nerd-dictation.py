"""Chat-focused user configuration for nerd-dictation.

Install this file as:
    ~/.config/nerd-dictation/nerd-dictation.py

or edit it from nerd-dictation-tray -> Settings... -> Dictation config.

Optimized for general conversation and chat:
- Spoken punctuation commands with clean spacing (comma, period, question
  mark, exclamation mark, ellipsis, quotes, brackets, symbols).
- Common chat/tech capitalization and acronym fixes.
- Removes pure filler words ("um", "uh", "erm").
- Capitalizes the start of every sentence, including after punctuation.
- Uses phrase-based control keys and intentionally omits Enter/new-line
  commands because Return commonly sends a message in chat apps. Add
  "press enter": "\r" yourself if your target app uses Return for newlines.
"""

import re

# Spoken phrase -> output text or control character. Longer phrases win.
# Quote commands use internal sentinel markers so opening and closing quotes
# can be spaced correctly even though both become '"'.
_OPEN_DOUBLE = "\x01"
_CLOSE_DOUBLE = "\x02"
_OPEN_SINGLE = "\x03"
_CLOSE_SINGLE = "\x04"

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
    "ellipsis": "...",
    "dot dot dot": "...",
    # Quotes
    "open quote": _OPEN_DOUBLE,
    "open quotes": _OPEN_DOUBLE,
    "close quote": _CLOSE_DOUBLE,
    "close quotes": _CLOSE_DOUBLE,
    "end quote": _CLOSE_DOUBLE,
    "open single quote": _OPEN_SINGLE,
    "close single quote": _CLOSE_SINGLE,
    "apostrophe s": "'s",
    "apostrophe t": "'t",
    "apostrophe re": "'re",
    "apostrophe ve": "'ve",
    "apostrophe ll": "'ll",
    "apostrophe d": "'d",
    "apostrophe m": "'m",
    "apostrophe": "'",
    # Brackets
    "open parenthesis": "(",
    "open parentheses": "(",
    "open paren": "(",
    "close parenthesis": ")",
    "close parentheses": ")",
    "close paren": ")",
    "open bracket": "[",
    "left bracket": "[",
    "close bracket": "]",
    "right bracket": "]",
    "open brace": "{",
    "left brace": "{",
    "close brace": "}",
    "right brace": "}",
    # Symbols used in chat, URLs, and technical discussion
    "hyphen": "-",
    "underscore": "_",
    "forward slash": "/",
    "slash": "/",
    "backslash": "\\",
    "at sign": "@",
    "hashtag": "#",
    "hash symbol": "#",
    "number sign": "#",
    "dollar sign": "$",
    "percent sign": "%",
    "percent": "%",
    "ampersand": "&",
    "asterisk": "*",
    "plus sign": "+",
    "equals sign": "=",
    "less than": "<",
    "greater than": ">",
    "pipe symbol": "|",
    "vertical bar": "|",
    "tilde": "~",
    "caret": "^",
    # Phrase-based control keys (safe in ordinary prose).
    # Enter/new-line commands are omitted on purpose for chat apps where
    # Return sends the current message. Add "press enter": "\r" if wanted.
    "press tab": "\t",
    "tab key": "\t",
    "press backspace": "\x08",
    "backspace key": "\x08",
}

# Pure filler words removed from dictation output.
FILLERS = ("um", "uh", "uhm", "erm")

# Case/acronym fixes for common chat and technical terms. Matched as whole
# words, case-insensitively. Keep this list conservative to avoid changing
# ordinary words (for example, do not add "us" -> "US" or "windows").
WORD_FIXES = {
    "i": "I",
    "i'm": "I'm",
    "i've": "I've",
    "i'll": "I'll",
    "i'd": "I'd",
    "im": "I'm",
    "ok": "OK",
    "api": "API",
    "ai": "AI",
    "ui": "UI",
    "ux": "UX",
    "url": "URL",
    "http": "HTTP",
    "https": "HTTPS",
    "json": "JSON",
    "yaml": "YAML",
    "html": "HTML",
    "css": "CSS",
    "sql": "SQL",
    "pdf": "PDF",
    "linux": "Linux",
    "github": "GitHub",
    "gitlab": "GitLab",
    "discord": "Discord",
    "python": "Python",
    "javascript": "JavaScript",
    "typescript": "TypeScript",
    "english": "English",
    "google": "Google",
    "youtube": "YouTube",
    "reddit": "Reddit",
    "telegram": "Telegram",
    "android": "Android",
    "iphone": "iPhone",
    "ipad": "iPad",
    "macos": "macOS",
    "openai": "OpenAI",
    "chatgpt": "ChatGPT",
}

FILLER_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(word) for word in FILLERS) + r")\b",
    re.IGNORECASE,
)

WORD_FIXES_RE = re.compile(
    r"\b(?:" + "|".join(
        re.escape(word) for word in sorted(WORD_FIXES, key=len, reverse=True)
    ) + r")\b",
    re.IGNORECASE,
)

SENTENCE_START_RE = re.compile(
    r"""(^|[.!?](?:["')\]]*)[ \t]+|[\r\n]+)(["'(\[{]*)([a-z])"""
)


def _capitalize_sentence(match):
    return match.group(1) + match.group(2) + match.group(3).upper()


def _fix_word(match):
    word = match.group(0)
    return WORD_FIXES.get(word.lower(), word)


def nerd_dictation_process(text):
    """Post-process nerd-dictation output for conversational chat text."""
    # 1. Spoken punctuation/symbol phrases, longest first.
    for phrase in sorted(REPLACEMENTS, key=len, reverse=True):
        replacement = REPLACEMENTS[phrase]
        text = re.sub(
            r"\b" + re.escape(phrase) + r"\b",
            lambda _match, value=replacement: value,
            text,
            flags=re.IGNORECASE,
        )

    # 2. Drop pure filler words.
    text = FILLER_RE.sub("", text)

    # 3. Resolve quote sentinels: opening quotes hug the next word, closing
    # quotes hug the previous word.
    text = re.sub(r"\x01[ \t]+", '"', text)
    text = re.sub(r"[ \t]+\x02", '"', text)
    text = re.sub(r"\x03[ \t]+", "'", text)
    text = re.sub(r"[ \t]+\x04", "'", text)
    text = (
        text.replace("\x01", '"')
        .replace("\x02", '"')
        .replace("\x03", "'")
        .replace("\x04", "'")
    )

    # 4. Clean up spacing around punctuation/control characters.
    text = re.sub(r"[ \t]*([\r\n\t\x08])[ \t]*", r"\1", text)
    text = re.sub(r"[ \t]+([.,;:!?%])", r"\1", text)
    text = re.sub(r"([(\[{])[ \t]+", r"\1", text)
    text = re.sub(r"[ \t]+([)\]}])", r"\1", text)
    # "e hyphen mail" / "well-hyphen-known" -> joined hyphenated word.
    text = re.sub(r"(?<=\w)[ \t]*-[ \t]*(?=\w)", "-", text)
    # "it apostrophe s" / "they apostrophe re" -> "it's" / "they're".
    text = re.sub(r"[ \t]+('(?:s|t|re|ve|ll|d|m)\b)", r"\1", text, flags=re.IGNORECASE)
    # "50 percent" -> "50%".
    text = re.sub(r"(?<=\d)[ \t]*%", "%", text)
    text = re.sub(r" {2,}", " ", text).strip(" \t")

    # 5. Capitalize sentence starts (including after punctuation or newline).
    text = SENTENCE_START_RE.sub(_capitalize_sentence, text)

    # 6. Apply conservative word/acronym capitalization fixes.
    text = WORD_FIXES_RE.sub(_fix_word, text)
    return text
