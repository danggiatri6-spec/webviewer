"""Minimal LLSD XML encoder/decoder (stdlib only).

Second Life's login.cgi speaks LLSD XML (Content-Type: application/llsd+xml).
Only the subset needed by the login handshake is implemented, but the parser
handles the common scalar/container tags so session responses can be inspected
generically.
"""
from __future__ import annotations

import base64
import xml.etree.ElementTree as ET
from typing import Any

_ALLOWED = set("\t\n\r") | {chr(c) for c in range(0x20, 0xD800)} | {chr(c) for c in range(0xE000, 0xFFFE)}


def _esc(text: str) -> str:
    out = []
    for ch in str(text):
        if ch not in _ALLOWED and ch not in "<>&'\"":
            continue
        if ch == "&":
            out.append("&amp;")
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif ch == '"':
            out.append("&quot;")
        elif ch == "'":
            out.append("&apos;")
        else:
            out.append(ch)
    return "".join(out)


def _dump(value: Any) -> str:
    if value is None:
        return "<undef/>"
    if isinstance(value, bool):
        return f"<boolean>{1 if value else 0}</boolean>"
    if isinstance(value, int):
        return f"<integer>{value}</integer>"
    if isinstance(value, float):
        return f"<real>{value!r}</real>"
    if isinstance(value, (bytes, bytearray)):
        return f"<binary>{base64.b64encode(bytes(value)).decode('ascii')}</binary>"
    if isinstance(value, str):
        return f"<string>{_esc(value)}</string>"
    if isinstance(value, dict):
        parts = ["<map>"]
        for k, v in value.items():
            parts.append(f"<key>{_esc(k)}</key>")
            parts.append(_dump(v))
        parts.append("</map>")
        return "".join(parts)
    if isinstance(value, (list, tuple)):
        return "<array>" + "".join(_dump(v) for v in value) + "</array>"
    return _dump(str(value))


def dumps(value: Any) -> bytes:
    """Serialize a Python value as LLSD XML bytes."""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<llsd>' + _dump(str(value) if not isinstance(value, (dict, list, tuple)) else value) + "</llsd>").encode("utf-8")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse(elem: ET.Element) -> Any:
    tag = _local(elem.tag)
    text = elem.text or ""
    if tag == "map":
        out: dict[str, Any] = {}
        children = list(elem)
        i = 0
        while i < len(children):
            key_el = children[i]
            if _local(key_el.tag) != "key":
                i += 1
                continue
            key = key_el.text or ""
            val = _parse(children[i + 1]) if i + 1 < len(children) else None
            out[key] = val
            i += 2
        return out
    if tag == "array":
        return [_parse(c) for c in elem]
    if tag == "string":
        if len(elem):
            return "".join(elem.itertext())
        return text
    if tag == "integer":
        try:
            return int(text.strip() or "0")
        except ValueError:
            return 0
    if tag == "real":
        try:
            return float(text.strip() or "0")
        except ValueError:
            return 0.0
    if tag == "boolean":
        return text.strip().lower() in ("1", "true")
    if tag == "undef":
        return None
    if tag == "uuid":
        return text.strip()
    if tag == "uri":
        return text.strip()
    if tag == "date":
        return text.strip()
    if tag == "binary":
        try:
            return base64.b64decode(text.strip() or "")
        except Exception:
            return b""
    # Unknown wrapper/container: parse children if present, else text.
    if len(elem):
        return [_parse(c) for c in elem]
    return text.strip()


def loads(data: str | bytes) -> Any:
    """Parse LLSD XML bytes/str into Python values."""
    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    text = data.strip()
    if not text:
        raise ValueError("empty LLSD payload")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid LLSD XML: {exc}") from exc
    if _local(root.tag) != "llsd":
        raise ValueError(f"unexpected LLSD root tag: {root.tag}")
    children = list(root)
    if not children:
        return None
    return _parse(children[0])
