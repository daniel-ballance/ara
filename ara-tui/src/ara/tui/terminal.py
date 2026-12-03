"""Strip terminal control sequences from untrusted display strings."""

import re

_CONTROL_STRING = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c)"
)
_CSI = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")
_SGR = re.compile(r"\x1b\[[0-9;]*m")
_OTHER_ESC = re.compile(r"\x1b[ -/]*[0-Z\\-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_CONTROL_OR_SGR = re.compile(r"\x1b\[[0-9;]*m|[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def sanitize_terminal(text: str, *, allow_sgr: bool = False) -> str:
    """Preserve tabs and newlines, and allow basic color codes for ANSI decoding."""
    cleaned = _CONTROL_STRING.sub("", text)
    cleaned = _CSI.sub(
        lambda match: match[0] if allow_sgr and _SGR.fullmatch(match[0]) else "",
        cleaned,
    )
    cleaned = _OTHER_ESC.sub("", cleaned)
    if allow_sgr:
        return _CONTROL_OR_SGR.sub(lambda match: match[0] if len(match[0]) > 1 else "", cleaned)
    return _CONTROL.sub("", cleaned)
