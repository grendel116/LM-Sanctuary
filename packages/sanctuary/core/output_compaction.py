"""Neutral terminal-output compaction for bounded model context."""

_COMPRESS_GATE_LINES = 25
_MIN_REPEAT_RUN = 3
_HEX = frozenset("0123456789abcdefABCDEF")


def strip_ansi(text: str) -> str:
    if "\x1b[" not in text:
        return text
    out: list[str] = []
    i = 0
    while i < len(text):
        if text[i] == "\x1b" and i + 1 < len(text) and text[i + 1] == "[":
            j = i + 2
            while j < len(text) and (text[j].isdigit() or text[j] == ";"):
                j += 1
            if j < len(text) and text[j].isalpha():
                i = j + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _is_uuid(value: str) -> bool:
    parts = value.split("-")
    return (
        tuple(map(len, parts)) == (8, 4, 4, 4, 12)
        and all(part and all(ch in _HEX for ch in part) for part in parts)
    )


def _line_template(line: str) -> str:
    normalized: list[str] = []
    for token in line.split(" "):
        clean = token.strip(".,:;!?()[]{}\"'`")
        if _is_uuid(clean):
            normalized.append(token.replace(clean, "⟨uuid⟩"))
        elif clean.lower().startswith("0x") and all(
            ch in _HEX for ch in clean[2:]
        ):
            normalized.append(token.replace(clean, "⟨hex⟩"))
        else:
            normalized.append("".join("#" if ch.isdigit() else ch for ch in token))
    return " ".join(normalized)


def compress_terminal_output(text: str) -> tuple[str, int, int]:
    """Strip ANSI and collapse runs of structurally identical noisy lines."""
    if not text:
        return "", 0, 0
    stripped = strip_ansi(text).replace("\r\n", "\n")
    lines = stripped.split("\n")
    if len(lines) < _COMPRESS_GATE_LINES:
        return stripped, len(text) - len(stripped), 0

    templates = [_line_template(line) for line in lines]
    out: list[str] = []
    collapsed = 0
    i = 0
    while i < len(lines):
        j = i + 1
        while j < len(lines) and templates[j] == templates[i]:
            j += 1
        count = j - i
        if count >= _MIN_REPEAT_RUN:
            out.append(f"{lines[i]}  ⟨×{count}⟩")
            collapsed += count - 1
        else:
            out.extend(lines[i:j])
        i = j
    result = "\n".join(out)
    return result, len(text) - len(result), collapsed


def expand_compressed_output(view: str) -> str:
    """Expand `  ⟨×N⟩` markers for diagnostics/tests."""
    if "  ⟨×" not in view:
        return view
    out: list[str] = []
    for line in view.split("\n"):
        marker = line.rfind("  ⟨×")
        if marker >= 0 and line.endswith("⟩"):
            count_text = line[marker + 4 : -1]
            if count_text.isdigit() and int(count_text) >= 1:
                out.extend([line[:marker]] * int(count_text))
                continue
        out.append(line)
    return "\n".join(out)
