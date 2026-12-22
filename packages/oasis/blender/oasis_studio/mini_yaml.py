"""Zero-dependency pure-Python YAML subset loader & dumper for Blender's bundled Python.

Supports all Oasis YAML files (loadorder.yaml, plugin.yaml, core_bodyslide.yaml,
and Actor/Item/Animation records) without requiring PyYAML inside Blender.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _strip_comment(line: str) -> str:
    in_sq = False
    in_dq = False
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_dq:
            escaped = True
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            if i == 0 or line[i - 1].isspace():
                return line[:i]
    return line


def _split_top_level(s: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_sq = False
    in_dq = False
    esc = False
    for ch in s:
        if esc:
            buf.append(ch)
            esc = False
            continue
        if ch == "\\" and in_dq:
            buf.append(ch)
            esc = True
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            buf.append(ch)
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            buf.append(ch)
            continue
        if not in_sq and not in_dq:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == sep and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _find_colon(s: str) -> int:
    in_sq = False
    in_dq = False
    esc = False
    depth = 0
    for i, ch in enumerate(s):
        if esc:
            esc = False
            continue
        if ch == "\\" and in_dq:
            esc = True
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == ":" and depth == 0:
                if i + 1 == len(s) or s[i + 1].isspace():
                    return i
    return -1


def _parse_scalar(val: str) -> Any:
    s = val.strip()
    if not s:
        return None
    if s == "[]":
        return []
    if s == "{}":
        return {}
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in _split_top_level(inner, ",")]
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        for item in _split_top_level(inner, ","):
            ci = _find_colon(item)
            if ci >= 0:
                k = str(_parse_scalar(item[:ci]))
                out[k] = _parse_scalar(item[ci + 1 :])
        return out
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            return json.loads(s)
        except Exception:
            return s[1:-1]
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        if s.startswith(("0x", "0X")):
            return int(s, 16)
        if "." in s or "e" in low:
            return float(s)
        return int(s)
    except ValueError:
        return s


def loads(text: str) -> Any:
    """Parse a standard block/flow YAML document into Python dicts, lists, and scalars."""
    tokens: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        cleaned = _strip_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        if cleaned.strip() in ("---", "..."):
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        tokens.append((indent, cleaned[indent:]))

    if not tokens:
        return {}

    n = len(tokens)

    def _parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= n:
            return None, idx
        ind, content = tokens[idx]
        if content == "-" or content.startswith("- "):
            return _parse_list(idx, ind)
        if _find_colon(content) >= 0:
            return _parse_dict(idx, ind)
        return _parse_scalar(content), idx + 1

    def _parse_list(idx: int, list_indent: int) -> tuple[list[Any], int]:
        out: list[Any] = []
        while idx < n:
            ind, content = tokens[idx]
            if ind < list_indent:
                break
            if ind != list_indent or not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].lstrip(" ") if len(content) > 1 else ""
            if not rest:
                if idx + 1 < n and tokens[idx + 1][0] > list_indent:
                    val, idx = _parse_block(idx + 1, tokens[idx + 1][0])
                    out.append(val)
                else:
                    out.append(None)
                    idx += 1
                continue

            ci = _find_colon(rest)
            if ci >= 0 and not rest.startswith(("{", "[")):
                # Inline mapping item inside a list: `- key: val`
                item_indent = ind + (len(content) - len(rest))
                k = str(_parse_scalar(rest[:ci]))
                v_str = rest[ci + 1 :].strip()
                item: dict[str, Any] = {}
                if v_str:
                    item[k] = _parse_scalar(v_str)
                    idx += 1
                else:
                    if idx + 1 < n and tokens[idx + 1][0] > item_indent:
                        item[k], idx = _parse_block(idx + 1, tokens[idx + 1][0])
                    elif idx + 1 < n and tokens[idx + 1][0] == item_indent and (
                        tokens[idx + 1][1] == "-" or tokens[idx + 1][1].startswith("- ")
                    ):
                        item[k], idx = _parse_list(idx + 1, item_indent)
                    else:
                        item[k] = None
                        idx += 1
                # Parse subsequent keys belonging to this same list-item dict
                if idx < n and tokens[idx][0] >= item_indent:
                    extra, idx = _parse_dict(idx, item_indent)
                    item.update(extra)
                out.append(item)
            else:
                out.append(_parse_scalar(rest))
                idx += 1
        return out, idx

    def _parse_dict(idx: int, dict_indent: int) -> tuple[dict[str, Any], int]:
        out: dict[str, Any] = {}
        while idx < n:
            ind, content = tokens[idx]
            if ind < dict_indent:
                break
            if ind != dict_indent:
                break
            if content == "-" or content.startswith("- "):
                break
            ci = _find_colon(content)
            if ci < 0:
                break
            k = str(_parse_scalar(content[:ci]))
            v_str = content[ci + 1 :].strip()
            if v_str:
                out[k] = _parse_scalar(v_str)
                idx += 1
            else:
                if idx + 1 < n and tokens[idx + 1][0] > dict_indent:
                    out[k], idx = _parse_block(idx + 1, tokens[idx + 1][0])
                elif idx + 1 < n and tokens[idx + 1][0] == dict_indent and (
                    tokens[idx + 1][1] == "-" or tokens[idx + 1][1].startswith("- ")
                ):
                    out[k], idx = _parse_list(idx + 1, dict_indent)
                else:
                    out[k] = None
                    idx += 1
        return out, idx

    result, _ = _parse_block(0, tokens[0][0])
    return result


def load_file(path: Path) -> Any:
    return loads(Path(path).read_text(encoding="utf-8"))


def _fmt_scalar(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if (
        not s
        or s.lower() in ("true", "false", "null", "~")
        or any(ch in s for ch in (":", "#", "\n", '"', "'", "[", "]", "{", "}", ","))
        or s[0].isspace()
        or s[-1].isspace()
    ):
        return json.dumps(s)
    return s


def dumps(obj: Any, indent: int = 0) -> str:
    pad = " " * indent
    if isinstance(obj, dict):
        if not obj:
            return "{}"
        lines: list[str] = []
        for k, v in obj.items():
            ks = _fmt_scalar(str(k))
            if isinstance(v, dict) and v:
                lines.append(f"{pad}{ks}:")
                lines.append(dumps(v, indent + 2))
            elif isinstance(v, list) and v:
                lines.append(f"{pad}{ks}:")
                lines.append(dumps(v, indent + 2))
            else:
                lines.append(f"{pad}{ks}: {_fmt_scalar(v) if not isinstance(v, (dict, list)) else ('{}' if isinstance(v, dict) else '[]')}")
        return "\n".join(lines)
    if isinstance(obj, list):
        if not obj:
            return "[]"
        lines = []
        for item in obj:
            if isinstance(item, dict) and item:
                sub = dumps(item, indent + 2).splitlines()
                lines.append(f"{pad}- {sub[0].lstrip()}")
                lines.extend(sub[1:])
            elif isinstance(item, list) and item:
                lines.append(f"{pad}-")
                lines.append(dumps(item, indent + 2))
            else:
                lines.append(f"{pad}- {_fmt_scalar(item) if not isinstance(item, (dict, list)) else ('{}' if isinstance(item, dict) else '[]')}")
        return "\n".join(lines)
    return f"{pad}{_fmt_scalar(obj)}"
