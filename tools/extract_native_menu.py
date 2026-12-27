#!/usr/bin/env python3
"""Extract the native Second Life / Firestorm viewer menu tree from XUI XML.

WebViewer reuses the native viewer's menu structure instead of hand-writing a
look-alike menu: this script parses `menu_viewer.xml` (from sl-hybrid-viewer /
Firestorm `indra/newview/skins/default/xui/en/`) and emits a compact JSON
manifest consumed by `web/src/ui/native_menu.js`.

Usage:
  python3 tools/extract_native_menu.py \
      --source ../sl-hybrid-viewer/indra/newview/skins/default/xui/en/menu_viewer.xml \
      --out web/native-menu.json
"""
from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = Path.home() / "inrealm" / "sl-hybrid-viewer" / "indra" / "newview" / "skins" / "default" / "xui" / "en" / "menu_viewer.xml"
DEFAULT_OUT = ROOT / "web" / "native-menu.json"


def _on_click(elem):
    fn = ""
    param = ""
    for child in elem:
        tag = child.tag
        if tag in ("menu_item_call.on_click", "menu_item_check.on_click", "menu.on_click"):
            fn = child.attrib.get("function", "") or ""
            param = child.attrib.get("parameter", "") or ""
            break
    return fn, param


def _visible(elem) -> bool:
    return (elem.attrib.get("visible", "true") or "true").lower() != "false"


def parse_items(parent) -> list[dict]:
    out = []
    for child in parent:
        tag = child.tag
        if tag == "menu_item_separator":
            if out and out[-1].get("type") != "separator":
                out.append({"type": "separator"})
            continue
        if tag not in ("menu_item_call", "menu_item_check", "menu"):
            continue
        vis = _visible(child)
        if not vis:
            continue  # hidden native entries (e.g. New Inventory Window) stay hidden
        name = child.attrib.get("name", "") or ""
        label = child.attrib.get("label", "") or name
        shortcut = child.attrib.get("shortcut", "") or ""
        if tag == "menu":
            children = parse_items(child)
            out.append({"type": "submenu", "name": name, "label": label, "shortcut": shortcut, "items": children})
            continue
        fn, param = _on_click(child)
        item = {
            "type": "check" if tag == "menu_item_check" else "call",
            "name": name,
            "label": label,
            "function": fn,
            "parameter": param,
        }
        if shortcut:
            item["shortcut"] = shortcut
        out.append(item)
    # trim trailing separators
    while out and out[-1].get("type") == "separator":
        out.pop()
    return out


def _count(items: list[dict]) -> tuple[int, int]:
    """Return (leaves, submenus)."""
    leaves = subs = 0
    for it in items:
        if it.get("type") == "submenu":
            subs += 1
            l, s = _count(it.get("items", []))
            leaves += l
            subs += s
        elif it.get("type") != "separator":
            leaves += 1
    return leaves, subs


def extract(source: Path) -> dict:
    root = ET.parse(source).getroot()
    menus = []
    for menu in root:
        if menu.tag != "menu":
            continue
        name = menu.attrib.get("name", "") or ""
        label = menu.attrib.get("label", "") or name
        items = parse_items(menu)
        menus.append({
            "name": name,
            "label": label,
            "visible": _visible(menu),
            "items": items,
        })
    leaves = subs = 0
    for m in menus:
        l, s = _count(m["items"])
        leaves += l
        subs += s
    try:
        source_label = str(source.resolve().relative_to(Path.home())).replace(str(Path.home()) + "/", "~/")
        if source_label.startswith("~/"):
            source_label = str(source.resolve().relative_to(Path.home().parent)) if False else source_label
    except ValueError:
        source_label = source.name
    return {
        "schema": 1,
        "source": source_label,
        "generatedBy": "tools/extract_native_menu.py",
        "stats": {"topLevel": len(menus), "visibleTopLevel": sum(1 for m in menus if m["visible"]),
                  "leaves": leaves, "submenus": subs},
        "menus": menus,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=str(DEFAULT_SOURCE))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    src = Path(args.source)
    if not src.is_file():
        print(f"native menu source not found: {src}", file=sys.stderr)
        return 1
    doc = extract(src)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    st = doc["stats"]
    print(f"wrote {out}: {st['visibleTopLevel']} visible / {st['topLevel']} top-level menus, "
          f"{st['leaves']} leaf items, {st['submenus']} submenus")
    return 0


if __name__ == "__main__":
    sys.exit(main())
