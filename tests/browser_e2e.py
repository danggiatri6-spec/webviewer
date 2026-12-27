#!/usr/bin/env python3
"""Headless-browser end-to-end check for InRealm WebViewer Player Mode.

Covers the five Player-mode features (walk / chat / touch / sit / pay) in both
delivery modes:
  * host       — C++ `webviewer-host` on loopback serves REST + WS (PC host);
  * standalone — `web/` served by a plain static HTTP server, no C++ process:
                 the front-end falls back to scenes/coastal/scene.json and the
                 in-browser LocalHost simulation.

Env:
  CHROME_PATH     path to a Chromium binary (default: auto-detect /usr/local/bin/chromium)
  SCREENSHOT_DIR  where to write screenshots (default: docs/screenshots)

Usage: browser_e2e.py [--build-dir build] [--mode host|standalone|both]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def chrome_path() -> str | None:
    env = os.environ.get("CHROME_PATH")
    if env and Path(env).exists():
        return env
    for cand in ("/usr/local/bin/chromium", "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome"):
        if Path(cand).exists():
            return cand
    return None


def parse_pos(text: str) -> tuple[float, float, float]:
    nums = [float(tok) for tok in text.replace("x", " ").replace("y", " ").replace("z", " ").split()]
    return nums[0], nums[1], nums[2]


async def _wait_app_drawer(page, open_: bool) -> None:
    """Wait for the sliding app drawer to finish its transform transition."""
    await page.wait_for_function(
        """(o) => {
            const d = document.getElementById('appDrawer');
            if (!d) return false;
            const cs = getComputedStyle(d);
            const r = d.getBoundingClientRect();
            const open = d.classList.contains('open');
            if (o) {
                return open && cs.visibility === 'visible' && Number(cs.opacity) >= 0.99 &&
                    r.right <= window.innerWidth + 1 && r.left >= -1 &&
                    Math.abs(r.left - (window.innerWidth - d.offsetWidth)) <= 3;
            }
            return !open && cs.visibility === 'hidden';
        }""", arg=open_, timeout=10000)


async def _wait_dock_anim(page) -> None:
    await page.wait_for_function(
        """() => !document.getAnimations().some(a =>
            a.playState === 'running' && a.effect &&
            a.effect.target && a.effect.target.classList &&
            a.effect.target.classList.contains('dock-item'))""", timeout=10000)


async def _mouse_drag(page, x1: float, y1: float, x2: float, y2: float, mid_pause: int = 90) -> None:
    await page.mouse.move(x1, y1)
    await page.mouse.down()
    await page.mouse.move((x1 + x2) / 2, (y1 + y2) / 2, steps=4)
    await page.wait_for_timeout(mid_pause)
    await page.mouse.move(x2, y2, steps=12)
    await page.wait_for_timeout(110)
    await page.mouse.up()


async def _dock_metrics(page) -> dict:
    return await page.evaluate("""() => {
        const dock = document.getElementById('appDock').getBoundingClientRect();
        const items = [...document.querySelectorAll('#appDock .dock-item')].map((b) => {
            const r = b.getBoundingClientRect();
            return { id: b.dataset.appId, x: r.x, y: r.y, w: r.width, h: r.height, bottom: r.bottom };
        });
        return { dock: { x: dock.x, y: dock.y, w: dock.width, h: dock.height }, items };
    }""")


def _dock_snapped(metrics: dict) -> tuple[bool, str]:
    items = metrics["items"]
    if not items:
        return True, "empty"
    ys = [round(it["y"], 1) for it in items]
    bs = [round(it["bottom"], 1) for it in items]
    gaps = [round(items[i + 1]["x"] - (items[i]["x"] + items[i]["w"]), 1) for i in range(len(items) - 1)]
    ok = (max(ys) - min(ys) <= 1.2) and (max(bs) - min(bs) <= 1.2) and (not gaps or max(gaps) - min(gaps) <= 1.2)
    return ok, f"y={ys} bottom={bs} gaps={gaps}"


async def exercise_app_drawer(page, mode: str, shot_dir: Path, shot_prefix: str, check, mobile: bool = False) -> None:
    """Phone-style side app drawer + drag-to-dock shortcuts + magnetic snapping.

    Covers: sliding drawer open/close (click + swipe), dragging modules out to
    the dock (with live insertion marker), snapping alignment, reorder, drag-out
    removal, localStorage persistence across reload, and legacy HUD id compat.
    """
    if not mobile:
        await _release_pointer_lock(page)
    tag = f"[{mode}/app-drawer]" if not mobile else f"[mobile-app-drawer/{mode}]"
    check(f"{tag} side tab + bottom dock visible", await page.is_visible("#appDrawerTab") and await page.is_visible("#appDock"))
    legacy = await page.evaluate("""() => ['btnSlLogin','btnExtensions','btnPocket','extCount','slBadge','pocketLabel','pocketState']
        .map(id => !!document.getElementById(id))""")
    check(f"{tag} default dock keeps legacy shortcut ids (#btnSlLogin/#btnExtensions/#btnPocket + badges)", all(legacy), str(legacy))
    default_state = await page.evaluate("window.__wvDebug.appDrawer()")
    check(f"{tag} default dock order sl_login/chat/pocket/extensions",
          default_state["items"] == ["sl_login", "chat", "pocket", "extensions"] and not default_state["open"],
          str(default_state["items"]))

    await page.tap("#appDrawerTab") if mobile else await page.click("#appDrawerTab")
    await _wait_app_drawer(page, True)
    st_open = await page.evaluate("window.__wvDebug.appDrawer()")
    check(f"{tag} tab opens sliding drawer with 12 app modules",
          st_open["open"] is True and await page.locator("#appGrid .app-item").count() == 12 and
          await page.locator("#appGrid .app-item.pinned").count() == 4, str(st_open["items"]))
    names = [t.strip() for t in await page.locator("#appGrid .app-name").all_text_contents()]
    check(f"{tag} drawer lists SL/chat/pocket/ext + snapshot/coords/inventory/AI copilot",
          all(n in names for n in ["SL 登录", "聊天", "挂机模式", "扩展管理", "拍照快照", "坐标显示", "库存", "AI 副驾"]), str(names))
    if not mobile:
        await page.screenshot(path=str(shot_dir / f"{shot_prefix}-app-drawer.png"))

    dock_box = await page.locator("#appDock").bounding_box()
    if mobile:
        joy = await page.locator(".joy-base").bounding_box()
        acts = await page.locator(".touch-actions").bounding_box()
        drw = await page.locator("#appDrawer").bounding_box()
        check(f"{tag} mobile dock sits above joystick/touch buttons",
              dock_box["y"] + dock_box["height"] <= min(joy["y"], acts["y"]) + 2,
              f"dockBottom={dock_box['y'] + dock_box['height']:.1f} joyTop={joy['y']:.1f} actsTop={acts['y']:.1f}")
        check(f"{tag} mobile drawer stops above dock (dock stays visible as drop target)",
              drw["y"] + drw["height"] <= dock_box["y"] + 2,
              f"drawerBottom={drw['y'] + drw['height']:.1f} dockTop={dock_box['y']:.1f}")

    # ---- drag a module out of the drawer onto the dock ----
    src = await page.locator('.app-item[data-app-id="snapshot"]').bounding_box()
    drop_x = dock_box["x"] + dock_box["width"] + 10
    drop_y = dock_box["y"] + dock_box["height"] / 2
    await page.mouse.move(src["x"] + src["width"] / 2, src["y"] + src["height"] / 2)
    await page.mouse.down()
    await page.mouse.move(src["x"] + src["width"] / 2 - 24, src["y"] + src["height"] / 2 + 12, steps=5)
    await page.wait_for_timeout(90)
    dragging = await page.evaluate("window.__wvDebug.appDrawer().dragging")
    ghost_visible = await page.locator(".app-drag-ghost").count() == 1
    await page.mouse.move(drop_x, drop_y, steps=12)
    await page.wait_for_timeout(120)
    marker_visible = await page.is_visible("#dockInsertMarker")
    dock_active = await page.evaluate("document.getElementById('appDock').classList.contains('drop-active')")
    check(f"{tag} dragging module shows floating ghost + dock indicator + insertion marker",
          dragging and ghost_visible and marker_visible and dock_active,
          f"dragging={dragging} ghost={ghost_visible} marker={marker_visible} active={dock_active}")
    await page.mouse.up()
    await _wait_dock_anim(page)
    st_add = await page.evaluate("window.__wvDebug.appDrawer()")
    last = st_add.get("lastSnap") or {}
    check(f"{tag} drop onto dock pins shortcut + records snap animation",
          st_add["items"] == ["sl_login", "chat", "pocket", "extensions", "snapshot"] and
          last.get("action") == "add" and last.get("moduleId") == "snapshot" and last.get("index") == 4,
          str(last))
    pinned = await page.evaluate("document.querySelector('.app-item[data-app-id=\"snapshot\"]').classList.contains('pinned')")
    check(f"{tag} pinned module shows check badge in drawer", pinned is True)
    m1 = await _dock_metrics(page)
    snapped, m1_detail = _dock_snapped(m1)
    check(f"{tag} shortcuts snap to a uniform aligned dock row", snapped and len(m1["items"]) == 5, m1_detail)
    stored = json.loads(await page.evaluate("localStorage.getItem('wv_dock_shortcuts_v1')") or "[]")
    check(f"{tag} pinned order persisted to localStorage", stored == st_add["items"], str(stored))

    # ---- reorder: drag snapshot shortcut to first slot ----
    before = await _dock_metrics(page)
    snap_rect = next(it for it in before["items"] if it["id"] == "snapshot")
    first_rect = before["items"][0]
    await _mouse_drag(page, snap_rect["x"] + snap_rect["w"] / 2, snap_rect["y"] + snap_rect["h"] / 2,
                      first_rect["x"] + 6, first_rect["y"] + first_rect["h"] / 2)
    await _wait_dock_anim(page)
    st_reorder = await page.evaluate("window.__wvDebug.appDrawer()")
    last_re = st_reorder.get("lastSnap") or {}
    after = await _dock_metrics(page)
    snapped2, m2_detail = _dock_snapped(after)
    xs = {it["id"]: it["x"] for it in after["items"]}
    check(f"{tag} dragging shortcut left reorders and auto-snaps into slot 0",
          st_reorder["items"][0] == "snapshot" and last_re.get("action") == "reorder" and last_re.get("index") == 0 and
          xs["snapshot"] < xs["sl_login"] and snapped2,
          f"order={st_reorder['items']} {m2_detail}")
    if not mobile:
        await page.screenshot(path=str(shot_dir / f"{shot_prefix}-app-dock.png"))

    # ---- drag a non-pinned module out but not onto the dock -> cancels ----
    vp = page.viewport_size
    coords = await page.locator('.app-item[data-app-id="coords"]').bounding_box()
    await _mouse_drag(page, coords["x"] + coords["width"] / 2, coords["y"] + coords["height"] / 2,
                      vp["width"] * 0.35, vp["height"] * 0.35)
    await page.wait_for_timeout(420)
    st_cancel = await page.evaluate("window.__wvDebug.appDrawer()")
    check(f"{tag} dropping a module outside the dock cancels (not pinned, ghost removed)",
          "coords" not in st_cancel["items"] and await page.locator(".app-drag-ghost").count() == 0,
          str(st_cancel["items"]))

    # ---- drag a dock shortcut upward out of the dock -> remove ----
    m3 = await _dock_metrics(page)
    chat_rect = next(it for it in m3["items"] if it["id"] == "chat")
    await page.mouse.move(chat_rect["x"] + chat_rect["w"] / 2, chat_rect["y"] + chat_rect["h"] / 2)
    await page.mouse.down()
    await page.mouse.move(chat_rect["x"] + chat_rect["w"] / 2, m3["dock"]["y"] - 40, steps=6)
    await page.wait_for_timeout(100)
    await page.mouse.move(chat_rect["x"] + chat_rect["w"] / 2, m3["dock"]["y"] - 104, steps=5)
    await page.wait_for_timeout(100)
    remove_hint = await page.is_visible("#dockRemoveHint")
    await page.mouse.up()
    await page.wait_for_timeout(380)
    st_remove = await page.evaluate("window.__wvDebug.appDrawer()")
    last_rm = st_remove.get("lastSnap") or {}
    chat_pinned = await page.evaluate("document.querySelector('.app-item[data-app-id=\"chat\"]').classList.contains('pinned')")
    check(f"{tag} dragging shortcut far above dock removes it (remove hint shown)",
          remove_hint and last_rm.get("action") == "remove" and "chat" not in st_remove["items"] and chat_pinned is False,
          f"hint={remove_hint} last={last_rm}")
    stored2 = json.loads(await page.evaluate("localStorage.getItem('wv_dock_shortcuts_v1')") or "[]")
    check(f"{tag} removal persisted", stored2 == st_remove["items"], str(stored2))

    # ---- click a drawer module executes it; drawer closes ----
    await page.click('.app-item[data-app-id="coords"]')
    await _wait_app_drawer(page, False)
    coords_off = await page.evaluate("getComputedStyle(document.getElementById('hudPos')).display")
    if not mobile:
        await _release_pointer_lock(page)
        await page.click("#appDrawerTab")
        await _wait_app_drawer(page, True)
        await page.click('.app-item[data-app-id="coords"]')
        await _wait_app_drawer(page, False)
        coords_on = await page.evaluate("getComputedStyle(document.getElementById('hudPos')).display")
        check(f"{tag} clicking drawer app executes action (coords toggle) and closes drawer",
              coords_off == "none" and coords_on != "none", f"{coords_off} -> {coords_on}")
    else:
        check(f"{tag} tapping drawer app executes action (coords toggle) and closes drawer", coords_off == "none", coords_off)
        await page.tap("#appDrawerTab")
        await _wait_app_drawer(page, True)
        await page.tap('.app-item[data-app-id="coords"]')
        await _wait_app_drawer(page, False)

    if not mobile:
        # ---- swipe gestures: header drag right closes, tab drag left opens ----
        await _release_pointer_lock(page)
        await page.click("#appDrawerTab")
        await _wait_app_drawer(page, True)
        head = await page.locator(".app-drawer-head").bounding_box()
        await _mouse_drag(page, head["x"] + 40, head["y"] + head["height"] / 2,
                          head["x"] + 240, head["y"] + head["height"] / 2)
        await _wait_app_drawer(page, False)
        closed_by_swipe = not (await page.evaluate("window.__wvDebug.appDrawer().open"))
        await _release_pointer_lock(page)  # closeDrawer re-locks the mouse for first-person play
        tab = await page.locator("#appDrawerTab").bounding_box()
        await _mouse_drag(page, tab["x"] + tab["width"] / 2, tab["y"] + tab["height"] / 2,
                          tab["x"] - 190, tab["y"] + tab["height"] / 2)
        await _wait_app_drawer(page, True)
        opened_by_swipe = await page.evaluate("window.__wvDebug.appDrawer().open")
        check(f"{tag} sliding drawer supports swipe: drag header right closes, drag tab left opens",
              closed_by_swipe and opened_by_swipe, f"closed={closed_by_swipe} opened={opened_by_swipe}")
        # ---- Esc closes the drawer ----
        await page.keyboard.press("Escape")
        await _wait_app_drawer(page, False)
        check(f"{tag} Esc closes app drawer", not (await page.evaluate("window.__wvDebug.appDrawer().open")))

        # ---- persistence across reload + restore defaults ----
        expected_persist = st_remove["items"]
        await page.reload(wait_until="load")
        await page.wait_for_selector("#hud:not(.hidden)", timeout=40000)
        await page.wait_for_timeout(700)
        st_reload = await page.evaluate("window.__wvDebug.appDrawer()")
        pinned_reload = await page.evaluate("[...document.querySelectorAll('#appGrid .app-item.pinned')].map(e => e.dataset.appId)")
        check(f"{tag} dock shortcuts persist across page reload; removed chat stays gone",
              st_reload["items"] == expected_persist and set(pinned_reload) == set(expected_persist),
              f"items={st_reload['items']} pinned={pinned_reload}")
        await page.evaluate("localStorage.removeItem('wv_dock_shortcuts_v1')")
        await page.reload(wait_until="load")
        await page.wait_for_selector("#hud:not(.hidden)", timeout=40000)
        await page.wait_for_timeout(650)
        st_reset = await page.evaluate("window.__wvDebug.appDrawer()")
        check(f"{tag} clearing storage restores default dock for normal use",
              st_reset["items"] == ["sl_login", "chat", "pocket", "extensions"], str(st_reset["items"]))
    else:
        # drawer is already closed after the second coords toggle; capture the
        # mobile dock row with the newly pinned/snapped snapshot shortcut.
        await _wait_app_drawer(page, False)
        await page.wait_for_timeout(250)
        await page.screenshot(path=str(shot_dir / f"{shot_prefix}-app-dock.png"))


async def exercise_player(page, shot_prefix: str, shot_dir: Path, mode: str, check, sl_mock=None) -> None:
    """Drive the five Player-mode features on an already-loaded page."""
    await page.wait_for_selector("#hud:not(.hidden)", timeout=40000)
    await page.wait_for_timeout(900)

    check(f"[{mode}] title shown", (await page.text_content("#sceneTitle")) == "WebViewer Coastal Demo")
    expect_host = "本地 Web" if mode == "standalone" else "C++ Host"
    badge = (await page.text_content("#badgeHost")).strip()
    check(f"[{mode}] host badge", expect_host in badge, badge)
    if mode == "standalone":
        check("[standalone] WASM shared core active (not JS fallback)", "WASM" in badge, badge)
    check(f"[{mode}] net connected", "已连接" in (await page.text_content("#badgeNet")))
    check(f"[{mode}] player name", (await page.text_content("#hudPlayer")).strip() == "访客")
    check(f"[{mode}] wallet initial 1000 L$", "1000 L$" in (await page.text_content("#hudWallet")))
    check(f"[{mode}] no fatal overlay", await page.is_hidden("#fatal"))
    state0 = await page.text_content("#hudState")
    check(f"[{mode}] initial state on ground", "地面行走" in state0, state0)

    # ---- walk ----
    await page.click("#playBtn")
    await page.wait_for_timeout(250)
    pos0 = await page.text_content("#hudPos")
    await page.keyboard.down("w")
    await page.wait_for_timeout(1100)
    await page.keyboard.up("w")
    await page.wait_for_timeout(600)
    pos1 = await page.text_content("#hudPos")
    check(f"[{mode}] W walks (state changed)", pos1 != pos0, f"{pos0} -> {pos1}")

    # Walk back to the spawn area (close to the bench) before sitting.
    await page.keyboard.down("s")
    await page.wait_for_timeout(1100)
    await page.keyboard.up("s")
    await page.wait_for_timeout(600)

    # ---- touch (E): at the spawn the crosshair ray may or may not hit a model;
    # either an object line or a toast must come back. ----
    await page.keyboard.press("e")
    await page.wait_for_timeout(500)
    touch_ok = await page.evaluate("""() => {
        const log = document.getElementById('chatLog').textContent;
        const toast = document.getElementById('toast');
        return log.includes('灯塔') || (!toast.classList.contains('hidden') && toast.textContent.length > 0);
    }""")
    check(f"[{mode}] E touch returns a result (object line or toast)", touch_ok)

    # ---- sit / stand (X) ----
    await page.keyboard.press("x")
    await page.wait_for_timeout(700)
    state_sit = await page.text_content("#hudState")
    check(f"[{mode}] X sits on the bench seat", "坐下" in state_sit and "bench_seat" in state_sit, state_sit)
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-sit.png"))
    await page.keyboard.press("x")
    await page.wait_for_timeout(700)
    state_stand = await page.text_content("#hudState")
    check(f"[{mode}] X again stands up", "地面行走" in state_stand, state_stand)

    # ---- chat (Enter → input → Enter) ----
    await page.keyboard.press("Enter")
    await page.wait_for_selector("#chatForm:not(.hidden)", timeout=5000)
    await page.fill("#chatInput", "你好 InRealm 轻量模式")
    await page.keyboard.press("Enter")
    await page.wait_for_timeout(700)
    log_text = await page.evaluate("document.getElementById('chatLog').textContent")
    check(f"[{mode}] chat message appears in log", "你好 InRealm 轻量模式" in log_text and "访客" in log_text)

    # ---- pay (P → modal → preset → confirm) ----
    await page.keyboard.press("p")
    await page.wait_for_selector("#payModal:not(.hidden)", timeout=5000)
    check(f"[{mode}] pay modal opened for tip jar", "小费箱" in (await page.text_content("#payTitle")))
    presets = await page.locator("#payPresets button").all_text_contents()
    check(f"[{mode}] pay presets shown", presets == ["L$5", "L$10", "L$25"], str(presets))
    await page.locator("#payPresets button", has_text="L$10").click()
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-pay.png"))
    await page.click("#payConfirm")
    await page.wait_for_timeout(900)
    wallet = await page.text_content("#hudWallet")
    check(f"[{mode}] wallet decreases 1000 → 990 L$", "990 L$" in wallet, wallet)
    check(f"[{mode}] pay modal closed after success", await page.is_hidden("#payModal"))
    log_text2 = await page.evaluate("document.getElementById('chatLog').textContent")
    check(f"[{mode}] tip jar thanks the player with amount", "小费箱" in log_text2 and "L$10" in log_text2)

    # ---- over-limit amount is rejected with a visible error, wallet unchanged ----
    await page.keyboard.press("p")
    await page.wait_for_selector("#payModal:not(.hidden)", timeout=5000)
    await page.fill("#payAmount", "999")
    await page.click("#payConfirm")
    await page.wait_for_timeout(500)
    err_visible = await page.is_visible("#payError")
    err_text = (await page.text_content("#payError")) if err_visible else ""
    check(f"[{mode}] over-limit amount rejected with visible error", err_visible and len(err_text) > 0, err_text)
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(300)
    check(f"[{mode}] Esc closes pay modal, wallet unchanged",
          await page.is_hidden("#payModal") and "990 L$" in (await page.text_content("#hudWallet")))

    await exercise_extensions(page, mode, shot_dir, shot_prefix, check)
    await exercise_native_menu(page, mode, shot_dir, shot_prefix, check)
    if mode == "host" and sl_mock is not None:
        await exercise_sl_login(page, shot_dir, shot_prefix, check, sl_mock)
    await exercise_app_drawer(page, mode, shot_dir, shot_prefix, check)

    # ---- Pocket Mode (#4): stop 3D rendering, keep connection/chat alive ----
    await page.evaluate("document.getElementById('view').focus?.()")
    frames0 = await page.evaluate("window.__wvDebug.frames()")
    check(f"[{mode}] render loop is running before Pocket Mode", frames0 > 0, f"{frames0} frames")
    await page.keyboard.press("h")
    await page.wait_for_selector("#pocketOverlay:not(.hidden)", timeout=5000)
    pocket_state = (await page.text_content("#pocketState")).strip()
    pocket_label = (await page.text_content("#pocketLabel")).strip()
    check(f"[{mode}] H enters Pocket Mode (overlay + HUD state)", pocket_state == "省电中" and pocket_label == "恢复画面",
          f"{pocket_label} / {pocket_state}")
    await page.wait_for_timeout(250)
    f1 = await page.evaluate("window.__wvDebug.frames()")
    await page.wait_for_timeout(650)
    f2 = await page.evaluate("window.__wvDebug.frames()")
    check(f"[{mode}] Pocket Mode stops the render loop (GPU idle, frames frozen)", f2 == f1, f"{f1} -> {f2}")
    net_text = (await page.text_content("#badgeNet")).strip()
    pocket_info = (await page.text_content("#pocketInfo")).strip()
    check(f"[{mode}] Pocket Mode keeps the connection alive and updates info",
          "已连接" in net_text and "连接保持" in pocket_info and await page.is_hidden("#reconnect"),
          f"{net_text} | {pocket_info[:40]}")
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-pocket.png"))
    await page.click("#pocketResume")
    await page.wait_for_function("document.getElementById('pocketOverlay').classList.contains('hidden')", timeout=5000)
    await page.wait_for_function(f"window.__wvDebug.frames() > {f2}", timeout=5000)
    check(f"[{mode}] tapping resume restarts 3D rendering within a moment",
          (await page.evaluate("window.__wvDebug.pocket()")) is False and
          (await page.text_content("#pocketLabel")).strip() == "挂机模式")
    await page.wait_for_timeout(700)
    fps_text = (await page.text_content("#hudFps")).strip()
    check(f"[{mode}] FPS HUD resumes after Pocket Mode", fps_text.endswith("fps") and not fps_text.startswith("0 "), fps_text)
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}.png"))


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


async def exercise_extensions(page, mode: str, shot_dir: Path, shot_prefix: str, check) -> None:
    """Edge-extension-style module manager: core modules locked, toggling off kills the sidecar."""
    if mode == "standalone":
        check("[standalone] extension badge shows — (no host)", (await page.text_content("#extCount")).strip() == "—")
        await page.keyboard.press("g")  # G opens the panel even while the pointer is locked
        await page.wait_for_selector("#extPanel:not(.hidden)", timeout=5000)
        await page.wait_for_selector(".ext-notice", timeout=5000)
        notice = await page.text_content(".ext-notice")
        check("[standalone] panel explains extensions need C++ Host", "需要 C++ Host" in notice, notice[:40])
        check("[standalone] core modules still listed as locked", await page.locator(".ext-core-row").count() == 7 and
              await page.locator(".ext-core-row input").count() == 0)
        check("[standalone] no sidecar cards shown", await page.locator(".ext-card").count() == 0)
        await page.screenshot(path=str(shot_dir / f"{shot_prefix}-extensions.png"))
        await page.click("#extClose")
        await page.wait_for_timeout(250)
        check("[standalone] close button hides extension panel", await page.is_hidden("#extPanel"))
        return

    # ---- host mode ----
    await page.wait_for_function("document.getElementById('extCount').textContent.trim() === '1/5'", timeout=8000)
    check("[host] HUD extension badge shows 1/5 running", True)
    await page.keyboard.press("g")  # G opens the panel even while the pointer is locked
    await page.wait_for_selector("#extPanel:not(.hidden)", timeout=5000)
    await page.wait_for_selector('.ext-card[data-ext-id="inventory"]', timeout=5000)

    check("[host] 7 core modules listed and locked (no toggle)", await page.locator(".ext-core-row").count() == 7 and
          await page.locator(".ext-core-row input").count() == 0 and
          "必需" in (await page.locator(".ext-core-row").first.text_content()))
    check("[host] 5 optional extension cards", await page.locator(".ext-card").count() == 5)
    social_state = (await page.text_content('.ext-card[data-ext-id="social"] .ext-state')).strip()
    check("[host] autostart extension social is running", social_state == "运行中", social_state)
    await page.wait_for_function(
        "document.querySelector('.ext-card[data-ext-id=\"social\"] .ext-detail')?.textContent.includes('接口已连通')",
        timeout=8000)
    social_detail = await page.text_content('.ext-card[data-ext-id="social"] .ext-detail')
    check("[host] running extension summary fetched through host proxy", "好友" in social_detail, social_detail)
    inv_state = (await page.text_content('.ext-card[data-ext-id="inventory"] .ext-state')).strip()
    check("[host] stopped extension inventory shows 未启用", inv_state == "未启用", inv_state)

    # toggle ON -> process spawned, PID alive, summary via /ext proxy
    await page.locator('.ext-card[data-ext-id="inventory"] input[data-role="toggle"]').click()
    await page.wait_for_selector('.ext-card[data-ext-id="inventory"][data-state="running"]', timeout=9000)
    await page.wait_for_function(
        "document.querySelector('.ext-card[data-ext-id=\"inventory\"] .ext-detail')?.textContent.includes('接口已连通')",
        timeout=8000)
    inv_pid_text = await page.text_content('.ext-card[data-ext-id="inventory"] .ext-state-detail')
    inv_pid = int(inv_pid_text.split("PID ")[1].split(" ")[0])
    inv_detail = await page.text_content('.ext-card[data-ext-id="inventory"] .ext-detail')
    check("[host] toggle ON spawns inventory sidecar (PID alive)", pid_alive(inv_pid), f"pid {inv_pid} ({inv_pid_text})")
    check("[host] spawned sidecar summary via host proxy", "件物品" in inv_detail, inv_detail)
    await page.wait_for_function("document.getElementById('extCount').textContent.trim() === '2/5'", timeout=5000)
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-extensions.png"))

    # toggle OFF -> process group killed, PID gone, card records the killed PID
    await page.locator('.ext-card[data-ext-id="inventory"] input[data-role="toggle"]').click()
    await page.wait_for_selector('.ext-card[data-ext-id="inventory"][data-state="stopped"]', timeout=9000)
    await page.wait_for_timeout(300)
    inv_state_after = (await page.text_content('.ext-card[data-ext-id="inventory"] .ext-state')).strip()
    inv_detail_after = await page.text_content('.ext-card[data-ext-id="inventory"] .ext-state-detail')
    check("[host] toggle OFF shows 已关闭 + killed PID", inv_state_after == "已关闭" and f"原 PID {inv_pid} 已终止" in inv_detail_after,
          f"{inv_state_after} | {inv_detail_after}")
    check("[host] sidecar process is really dead after toggle OFF", not pid_alive(inv_pid), f"pid {inv_pid}")
    await page.wait_for_function("document.getElementById('extCount').textContent.trim() === '1/5'", timeout=5000)
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-extensions-off.png"))

    # ---- marketplace: toggle ON -> mini shop (listings, buy, deliver) ----
    await page.locator('.ext-card[data-ext-id="marketplace"] input[data-role="toggle"]').click()
    await page.wait_for_selector('.ext-card[data-ext-id="marketplace"][data-state="running"]', timeout=9000)
    mkt_pid_text = await page.text_content('.ext-card[data-ext-id="marketplace"] .ext-state-detail')
    mkt_pid = int(mkt_pid_text.split("PID ")[1].split(" ")[0])
    check("[host] toggle ON spawns marketplace sidecar (PID alive)", pid_alive(mkt_pid), f"pid {mkt_pid}")
    lipstick = '.mkt-row[data-listing-id="b2000000-0000-4000-8000-000000000004"]'
    await page.wait_for_selector(lipstick, timeout=9000)
    check("[host] marketplace card mounts mini shop with all 5 active listings",
          await page.locator(".mkt-row").count() == 5)
    wallet_before = (await page.text_content(".mkt-wallet")).strip()
    check("[host] shop shows sandbox wallet L$5000", "L$5000" in wallet_before, wallet_before)
    await page.wait_for_function(
        "document.querySelector('.ext-card[data-ext-id=\"marketplace\"] .ext-detail')?.textContent.includes('接口已连通')",
        timeout=8000)
    await page.locator(f'{lipstick} button[data-action="buy"]').click()
    await page.wait_for_function("document.querySelector('.mkt-wallet')?.textContent.includes('4820')", timeout=9000)
    toast_buy = (await page.text_content("#toast")).strip()
    check("[host] clicking 购买 posts sandbox order, debits wallet and delivers",
          "已购买「Matte Lipstick Set」" in toast_buy and "扣款 L$180" in toast_buy and "库存已同步" in toast_buy, toast_buy[:80])
    check("[host] shop wallet updated to L$4820 after purchase",
          "L$4820" in (await page.text_content(".mkt-wallet")), (await page.text_content(".mkt-wallet")))
    # seed paid order #3 has a 投递 button; clicking it runs Direct Delivery into inventory
    seed_order = '.mkt-order[data-order-id="0d000000-0000-4000-8000-000000000003"]'
    await page.wait_for_selector(f'{seed_order} button[data-action="deliver"]', timeout=9000)
    await page.locator(f'{seed_order} button[data-action="deliver"]').click()
    await page.wait_for_selector(f'{seed_order}[data-status="delivered"]', timeout=9000)
    seed_text = await page.text_content(seed_order)
    check("[host] clicking 投递 delivers the paid order and syncs inventory",
          "已投递" in seed_text and "库存已同步" in seed_text, seed_text[:90])
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-marketplace.png"))

    await page.locator('.ext-card[data-ext-id="marketplace"] input[data-role="toggle"]').click()
    await page.wait_for_selector('.ext-card[data-ext-id="marketplace"][data-state="stopped"]', timeout=9000)
    await page.wait_for_timeout(300)
    check("[host] toggling marketplace OFF really kills its sidecar", not pid_alive(mkt_pid), f"pid {mkt_pid}")
    await page.wait_for_function("document.getElementById('extCount').textContent.trim() === '1/5'", timeout=5000)

    # ---- ai-copilot: read-only assistant (summarize recent chat / recommend nearby interactions) ----
    await page.locator('.ext-card[data-ext-id="ai-copilot"] input[data-role="toggle"]').click()
    await page.wait_for_selector('.ext-card[data-ext-id="ai-copilot"][data-state="running"]', timeout=9000)
    copilot_pid_text = await page.text_content('.ext-card[data-ext-id="ai-copilot"] .ext-state-detail')
    copilot_pid = int(copilot_pid_text.split("PID ")[1].split(" ")[0])
    check("[host] toggle ON spawns ai-copilot sidecar (PID alive)", pid_alive(copilot_pid), f"pid {copilot_pid} ({copilot_pid_text})")
    await page.wait_for_selector('[data-copilot="ai-copilot"]', timeout=9000)
    await page.wait_for_function(
        "document.querySelector('.ext-card[data-ext-id=\"ai-copilot\"] .ext-detail')?.textContent.includes('接口已连通')",
        timeout=8000)
    copilot_detail = await page.text_content('.ext-card[data-ext-id="ai-copilot"] .ext-detail')
    check("[host] ai-copilot summary fetched through proxy (read-only)", "只读副驾" in copilot_detail, copilot_detail)
    copilot_note = await page.text_content('.copilot-note')
    check("[host] copilot card states it only analyzes and never executes", "只分析，不执行" in copilot_note, copilot_note[:50])
    await page.locator('[data-copilot="summary"]').click()
    await page.wait_for_function("document.querySelector('[data-copilot=\"output\"]')?.dataset.kind === 'chat_summary'", timeout=15000)
    copilot_summary = (await page.text_content('[data-copilot="output"]')).strip()
    check("[host] clicking 总结最近聊天 returns a chat summary with participants/topics",
          "聊天摘要" in copilot_summary and "访客" in copilot_summary and "不执行" in copilot_summary,
          copilot_summary[:110].replace("\n", " | "))
    await page.locator('[data-copilot="intent"]').fill("想找个座位坐下")
    await page.wait_for_timeout(120)
    await page.locator('[data-copilot="recommend"]').click()
    await page.wait_for_function("document.querySelector('[data-copilot=\"output\"]')?.dataset.kind === 'interaction_recommend'", timeout=15000)
    copilot_rec = (await page.text_content('[data-copilot="output"]')).strip()
    sit_rows = await page.locator('[data-copilot="output"] [data-suggestion-action="sit"]').count()
    check("[host] clicking 推荐附近交互 lists nearest suggestions with distance (intent 坐下 ranks seat)",
          "交互推荐" in copilot_rec and " m" in copilot_rec and sit_rows >= 1 and "不执行" in copilot_rec,
          copilot_rec[:130].replace("\n", " | "))
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-copilot.png"))
    await page.locator('.ext-card[data-ext-id="ai-copilot"] input[data-role="toggle"]').click()
    await page.wait_for_selector('.ext-card[data-ext-id="ai-copilot"][data-state="stopped"]', timeout=9000)
    await page.wait_for_timeout(300)
    check("[host] toggling ai-copilot OFF really kills its sidecar", not pid_alive(copilot_pid), f"pid {copilot_pid}")
    await page.wait_for_function("document.getElementById('extCount').textContent.trim() === '1/5'", timeout=5000)

    await page.click("#extClose")
    await page.wait_for_timeout(250)
    check("[host] close button hides extension panel", await page.is_hidden("#extPanel"))
    # gameplay still works after closing the panel (Esc/pay handled elsewhere; just confirm state visible)
    check("[host] HUD remains visible after closing panel", await page.is_visible("#hud"))


async def _open_native_top(page, top: str) -> None:
    """Open one native top-level menu (closes any other open dropdown).

    `top` may be the native manifest name (e.g. BuildTools) or the displayed
    label (e.g. Build)."""
    await _release_pointer_lock(page)
    sel = f'#nativeMenu .nm-top[data-menu="{top}"]'
    if await page.locator(sel).count() == 0:
        sel = f'#nativeMenu .nm-top:text-is("{top}")'
    await page.click(sel)
    await page.wait_for_function(
        "(top) => [...document.querySelectorAll('#nativeMenu .nm-top-wrap.open > .nm-top')]"
        ".some(b => b.dataset.menu === top || b.textContent.trim() === top)",
        arg=top, timeout=4000)


async def _release_pointer_lock(page) -> None:
    """Like pressing Esc in the real browser: free the cursor before using the top menu bar."""
    await page.evaluate("document.pointerLockElement && document.exitPointerLock()")
    await page.wait_for_timeout(180)


async def exercise_native_menu(page, mode: str, shot_dir: Path, shot_prefix: str, check) -> None:
    """Native SL/Firestorm menu reuse (sl-hybrid-viewer menu_viewer.xml → web/native-menu.json)."""
    await _release_pointer_lock(page)
    check(f"[{mode}] native menu bar visible for controller", await page.is_visible("#nativeMenu"))
    labels = [t.strip() for t in await page.locator("#nativeMenu .nm-top").all_text_contents()]
    check(f"[{mode}] native top-level menus reused (Me/Avatar/Communicate/World/Build/Help)",
          labels == ["Me", "Avatar", "Communicate", "World", "Build", "Help"], str(labels))
    hidden_tops = await page.locator(
        '#nativeMenu .nm-top[data-menu="Advanced"], #nativeMenu .nm-top[data-menu="Develop"], '
        '#nativeMenu .nm-top[data-menu="Admin"], #nativeMenu .nm-top[data-menu="Deprecated"]').count()
    check(f"[{mode}] hidden native menus (Advanced/Develop/Admin/Deprecated) stay hidden",
          hidden_tops == 0, str(hidden_tops))
    stats = await page.evaluate("document.body.dataset.nativeMenuStats")
    check(f"[{mode}] native menu manifest stats (6 visible / 10 top / 462 leaves)",
          stats == "6/10/462", str(stats))
    native_meta = await page.evaluate("window.__wvNativeMenu ? window.__wvNativeMenu.stats() : null")
    check(f"[{mode}] native menu source recorded (sl-hybrid-viewer menu_viewer.xml)",
          bool(native_meta) and native_meta.get("leaves") == 462 and native_meta.get("visibleTopLevel") == 6,
          str(native_meta))

    # ---- Me → Inventory… : Host capability (enable inventory extension) ----
    await _open_native_top(page, "Me")
    inv_sel = '#nativeMenu [data-native-command="Floater.Toggle:inventory"]'
    inv = page.locator(inv_sel)
    check(f"[{mode}] native Me → Inventory… item present", await inv.is_visible())
    inv_label = (await inv.text_content() or "").strip()
    check(f"[{mode}] native Me → Inventory… keeps native label", "Inventory" in inv_label, inv_label)
    if mode == "host":
        check("[host] Inventory… is enabled in host mode", (await inv.get_attribute("data-enabled")) == "true")
        await inv.click()
        await page.wait_for_selector("#extPanel:not(.hidden)", timeout=5000)
        await page.wait_for_selector('.ext-card[data-ext-id="inventory"][data-state="running"]', timeout=10000)
        check("[host] native Me → Inventory… runs Host capability (opens extension panel, inventory sidecar running)",
              await page.is_visible("#extPanel") and
              await page.locator('.ext-card[data-ext-id="inventory"][data-state="running"]').count() == 1)
        await page.click("#extClose")
        await page.wait_for_timeout(250)
        check("[host] extension panel closed after native Inventory… command", await page.is_hidden("#extPanel"))
    else:
        reason = await inv.get_attribute("data-reason") or ""
        check("[standalone] Inventory… greyed with C++ Host requirement reason",
              (await inv.get_attribute("data-enabled")) == "false" and "C++ Host" in reason, reason)
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(120)

    # ---- Build menu entries are visible but disabled with a concrete reason ----
    await _open_native_top(page, "Build")
    build_item = page.locator('#nativeMenu .nm-top-wrap.open .nm-drop button.nm-item[data-enabled="false"]').first
    build_reason = (await build_item.get_attribute("data-reason")) or ""
    check(f"[{mode}] Build menu preserved but disabled with Creator-mode reason",
          await build_item.is_visible() and "Build / Creator" in build_reason, build_reason)
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(120)

    # ---- Help → About Second Life: local about toast ----
    await _open_native_top(page, "Help")
    await page.click('#nativeMenu [data-native-command="Floater.Show:sl_about"]')
    await page.wait_for_function(
        "!document.getElementById('toast').classList.contains('hidden') && "
        "document.getElementById('toast').textContent.includes('InRealm WebViewer')", timeout=5000)
    about_toast = (await page.text_content("#toast")).strip()
    check(f"[{mode}] native Help → About Second Life shows InRealm about info",
          "非 Linden Lab 官方客户端" in about_toast and "sl-hybrid-viewer" in about_toast, about_toast[:90])

    # ---- World → Sign In to InRealm…: Host mode opens real SL login panel ----
    await _open_native_top(page, "World")
    signin = page.locator('#nativeMenu [data-native-command="HybridWorld.InRealmLogin"]')
    signin_visible = await signin.is_visible()
    if mode == "host":
        check("[host] native World → Sign In to InRealm… is enabled", signin_visible and (await signin.get_attribute("data-enabled")) == "true")
    else:
        signin_reason = ((await signin.get_attribute("data-reason")) or "") if signin_visible else ""
        check("[standalone] Sign In to InRealm… disabled with C++ Host requirement reason",
              signin_visible and (await signin.get_attribute("data-enabled")) == "false" and "C++ Host" in signin_reason,
              signin_reason)
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(120)

    # ---- World → Take Snapshot: renders one PNG frame and downloads it ----
    before_snap = await page.evaluate("window.__wvDebug.snapshotCount()")
    await _open_native_top(page, "World")
    snap = page.locator('#nativeMenu [data-native-command="Floater.Show:snapshot"]')
    check(f"[{mode}] native World → Snapshot enabled", (await snap.get_attribute("data-enabled")) == "true")
    await snap.click()
    await page.wait_for_function(f"window.__wvDebug.snapshotCount() === {before_snap + 1}", timeout=6000)
    snap_toast = (await page.text_content("#toast")).strip()
    check(f"[{mode}] native World → Snapshot captures current WebGL frame as PNG",
          "已保存快照" in snap_toast and "PNG" in snap_toast, snap_toast[:70])

    # ---- World → Performance: maps to Pocket Mode (stop GPU rendering) ----
    await _open_native_top(page, "World")
    await page.click('#nativeMenu [data-native-command="Floater.Toggle:performance"]')
    await page.wait_for_selector("#pocketOverlay:not(.hidden)", timeout=5000)
    check(f"[{mode}] native World → Performance toggles Pocket Mode (render loop paused, GPU 0)",
          (await page.evaluate("window.__wvDebug.pocket()")) is True)
    await page.click("#pocketResume")
    await page.wait_for_function("document.getElementById('pocketOverlay').classList.contains('hidden')", timeout=5000)
    await page.wait_for_timeout(350)
    check(f"[{mode}] leaving Pocket Mode returns to native menu with 3D resumed",
          (await page.evaluate("window.__wvDebug.pocket()")) is False and await page.is_visible("#nativeMenu"))
    await _release_pointer_lock(page)  # exitPocket re-locks the pointer; Esc frees the cursor

    # ---- World → Show → Coordinates: checkable submenu toggles HUD position row ----
    await _open_native_top(page, "World")
    await page.click('#nativeMenu .nm-drop .nm-sub-wrap:has(button[data-item-name="LandShow"]) > button.nm-parent')
    await page.wait_for_timeout(120)
    coord = page.locator('#nativeMenu [data-native-command="ToggleControl:NavBarShowCoordinates"]')
    check(f"[{mode}] native World → Show → Coordinates submenu reachable", await coord.is_visible())
    await coord.click()
    await page.wait_for_timeout(180)
    check(f"[{mode}] Coordinates off hides HUD position row", await page.evaluate("document.body.classList.contains('hud-hide-coords')") and await page.is_hidden("#hudPos"))
    await _open_native_top(page, "World")
    await page.click('#nativeMenu .nm-drop .nm-sub-wrap:has(button[data-item-name="LandShow"]) > button.nm-parent')
    await page.wait_for_timeout(120)
    await page.click('#nativeMenu [data-native-command="ToggleControl:NavBarShowCoordinates"]')
    await page.wait_for_timeout(180)
    check(f"[{mode}] Coordinates on restores HUD position row",
          (await page.evaluate("document.body.classList.contains('hud-hide-coords')")) is False and await page.is_visible("#hudPos"))

    # ---- Me → Hide UI: hides HUD but keeps native menu; Alt+H restores ----
    await _open_native_top(page, "Me")
    await page.click('#nativeMenu [data-native-command="View.ToggleUI"]')
    await page.wait_for_timeout(200)
    check(f"[{mode}] native Me → Hide UI hides HUD while native menu stays available",
          await page.evaluate("document.body.classList.contains('hud-ui-hidden')") and
          await page.is_hidden("#hud") and await page.is_visible("#nativeMenu"))
    await page.keyboard.press("Alt+h")
    await page.wait_for_timeout(220)
    check(f"[{mode}] Alt+H restores HUD after Hide UI",
          (await page.evaluate("document.body.classList.contains('hud-ui-hidden')")) is False and
          await page.is_visible("#hud"))

    # ---- Native external link entry (Help → Wiki) rewrites on click path only; verify mapping enabled ----
    await _open_native_top(page, "Help")
    wiki = page.locator('#nativeMenu .nm-top-wrap.open [data-native-command^="Advanced.ShowURL:"]').first
    wiki_href = (await wiki.get_attribute("data-native-command")) if await wiki.count() else ""
    check(f"[{mode}] native Help external links mapped (Advanced.ShowURL → new tab)",
          await wiki.is_visible() and (await wiki.get_attribute("data-enabled")) == "true", str(wiki_href))
    await page.keyboard.press("Escape")

    # Screenshot with World menu open (native menu + dropdown).
    await _open_native_top(page, "World")
    await page.wait_for_timeout(200)
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-native-menu.png"))
    await page.keyboard.press("Escape")
    await page.wait_for_timeout(120)


def make_mock_sl_gateway():
    """Tiny in-process stand-in for gateway/sl_login_gateway.py (no real SL traffic)."""
    state = {
        "sessions": 0, "logged_out": False, "logged_in": False, "entered": False,
        "polls": 0, "secret": "mock-sl-web-session-secret", "login_bodies": [],
    }

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # keep e2e output clean
            pass

        def _send(self, code, obj):
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            path, _, query = self.path.partition("?")
            if path == "/health":
                self._send(200, {"ok": True, "service": "mock-sl-gateway", "version": "e2e",
                                 "grids": ["agni"], "sessions": state["sessions"]})
                return
            if path == "/sl/session/status":
                if "webSession=" + state["secret"] not in query:
                    self._send(404, {"ok": False, "error": "unknown_session"})
                    return
                self._send(200, {
                    "ok": True, "agentId": "11111111-2222-3333-4444-555555555555",
                    "displayName": "E2E Resident",
                    "region": {"x": 1000, "y": 2000, "name": "Halosaur" if state["entered"] else "", "access": "M"},
                    "hasSeedCapability": True, "entered": state["entered"], "createdAt": 1700000000,
                })
                return
            if path == "/sl/region/status":
                if "webSession=" + state["secret"] not in query:
                    self._send(404, {"ok": False, "error": "unknown_session"})
                    return
                if not state["entered"]:
                    self._send(200, {"ok": True, "entered": False, "connected": False, "status": "not_entered"})
                    return
                state["polls"] += 1
                self._send(200, {
                    "ok": True, "connected": True, "status": "connected", "entered": True,
                    "region": {"name": "Halosaur", "id": "ef342838-f1c1-4a45-896d-7fe26f288354",
                               "handle": 1243547651288064, "x": 289536, "y": 273408, "simPort": 13024},
                    "position": [116.19, 201.50, 53.05], "lookAt": [0.0, 1.0, 0.0],
                    "channelVersion": "Second Life Server (mock)",
                    "circuit": {"acked": True, "handshakeReceived": True, "handshakeReplied": True,
                                "movementComplete": True},
                    "packetsIn": 218 + state["polls"], "packetsOut": 15 + state["polls"],
                    "lastPing": 3, "events": {"ObjectUpdate": 12}, "chats": [], "lastError": None,
                    "capabilities": {"names": ["AgentState", "AvatarRenderInfo", "EventQueueGet",
                                               "FetchInventoryDescendents2", "GetDisplayNames", "GetMesh",
                                               "GetMesh2", "GetTexture", "SimulatorFeatures", "SimStats"],
                                     "count": 10, "error": None},
                })
                return
            self._send(404, {"ok": False, "error": "not_found"})

        def do_POST(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            length = int(self.headers.get("Content-Length") or "0")
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            except Exception:
                self._send(400, {"ok": False, "error": "invalid_body"})
                return
            if path == "/sl/login":
                state["login_bodies"].append({k: body.get(k) for k in ("username", "grid", "accept_tos")})
                if body.get("username") != "e2e_resident" or body.get("password") != "e2e-correct-pass":
                    self._send(200, {"ok": False, "status": "failed", "reason": "invalid_credentials",
                                     "message": "用户名或密码错误"})
                    return
                state["sessions"] = 1
                state["logged_in"] = True
                state["entered"] = False
                state["logged_out"] = False
                state["polls"] = 0
                self._send(200, {
                    "ok": True, "status": "online", "agentId": "11111111-2222-3333-4444-555555555555",
                    "displayName": "E2E Resident",
                    "region": {"x": 1000, "y": 2000, "name": "", "access": "M", "simIp": "203.0.113.10", "simPort": 13000},
                    "startLocation": "last", "lookAt": "", "home": {},
                    "circuitCode": 123456, "capabilities": {"seedPresent": True, "sessionPresent": True},
                    "webSession": state["secret"],
                })
                return
            if path == "/sl/enter":
                if body.get("webSession") != state["secret"]:
                    self._send(404, {"ok": False, "error": "unknown_session"})
                    return
                state["entered"] = True
                self._send(200, {
                    "ok": True, "connected": True, "status": "connected", "entered": True,
                    "region": {"name": "Halosaur", "id": "ef342838-f1c1-4a45-896d-7fe26f288354",
                               "handle": 1243547651288064, "x": 289536, "y": 273408, "simPort": 13024},
                    "position": [116.19, 201.50, 53.05], "lookAt": [0.0, 1.0, 0.0],
                    "channelVersion": "Second Life Server (mock)",
                    "circuit": {"acked": True, "handshakeReceived": True, "handshakeReplied": True,
                                "movementComplete": True},
                    "packetsIn": 218, "packetsOut": 15, "lastPing": 3, "events": {}, "chats": [], "lastError": None,
                    "capabilities": {"names": ["AgentState", "AvatarRenderInfo", "EventQueueGet",
                                               "FetchInventoryDescendents2", "GetDisplayNames", "GetMesh",
                                               "GetMesh2", "GetTexture", "SimulatorFeatures", "SimStats"],
                                     "count": 10, "error": None},
                })
                return
            if path == "/sl/logout":
                if body.get("webSession") == state["secret"]:
                    state["sessions"] = 0
                    state["logged_in"] = False
                    state["entered"] = False
                    state["logged_out"] = True
                    self._send(200, {"ok": True, "removed": True})
                else:
                    self._send(404, {"ok": False, "error": "unknown_session"})
                return
            self._send(404, {"ok": False, "error": "not_found"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state


async def exercise_sl_login(page, shot_dir: Path, shot_prefix: str, check, mock) -> None:
    """Real SL login panel via Host /sl-api reverse proxy → mock SL gateway.

    Verifies: native World → Sign In opens the panel; wrong credentials show an
    error; correct login reaches online, clears the password input; entering
    the region shows Halosaur/position/circuit/CAPS and live polling; the
    gateway webSession token never appears in the DOM or browser storage;
    logout clears state.
    """
    check("[host] HUD SL login button visible with 未登录 badge",
          await page.is_visible("#btnSlLogin") and (await page.text_content("#slBadge")).strip() == "未登录")
    # Open through the reused native menu (World → Sign In to InRealm...)
    await _open_native_top(page, "World")
    await page.click('#nativeMenu [data-native-command="HybridWorld.InRealmLogin"]')
    await page.wait_for_selector("#slLoginPanel:not(.hidden)", timeout=5000)
    check("[host] native World → Sign In opens SL login panel",
          await page.is_visible("#slLoginPanel") and (await page.evaluate("window.__wvDebug.slPanelOpen()")) is True)
    await page.wait_for_function("document.getElementById('slGateway').textContent.includes('网关在线')", timeout=5000)
    check("[host] SL panel detects local gateway through Host /sl-api proxy",
          "网关在线" in (await page.text_content("#slGateway")))

    # Wrong credentials path
    await page.fill("#slUser", "bad_user")
    await page.fill("#slPass", "wrong-secret")
    await page.click("#slLoginBtn")
    await page.wait_for_selector("#slError:not(.hidden)", timeout=5000)
    err = (await page.text_content("#slError")).strip()
    check("[host] wrong SL credentials show visible error and stay logged out",
          len(err) > 0 and await page.evaluate("window.__wvDebug.slState()") == "logged_out", err[:80])

    # Successful login
    await page.fill("#slUser", "e2e_resident")
    await page.fill("#slPass", "e2e-correct-pass")
    await page.click("#slLoginBtn")
    await page.wait_for_function("window.__wvDebug.slState() === 'online'", timeout=8000)
    check("[host] SL login online through /sl-api shows account and 已登录 state",
          "已登录" in (await page.text_content("#slState")) and
          "E2E Resident" in (await page.text_content("#slAccount")) and
          (await page.text_content("#slBadge")).strip() == "已登录")
    check("[host] password input cleared after SL login (not kept in DOM)",
          (await page.input_value("#slPass")) == "")
    check("[host] enter-region enabled and logout enabled after SL login",
          await page.is_enabled("#slEnterBtn") and await page.is_enabled("#slLogoutBtn"))
    check("[host] login hides region until entered (未入区)",
          "未入区" in (await page.text_content("#slRegion")))

    # Enter region (UDP handshake + CAPS on gateway)
    await page.click("#slEnterBtn")
    await page.wait_for_function("window.__wvDebug.slState() === 'in_region'", timeout=8000)
    region_text = (await page.text_content("#slRegion")).strip()
    pos_text = (await page.text_content("#slPos")).strip()
    circuit_text = (await page.text_content("#slCircuit")).strip()
    caps_text = (await page.text_content("#slCaps")).strip()
    check("[host] SL enter region shows real region name + coordinates",
          "Halosaur" in region_text and "116.19" in pos_text and "53.05" in pos_text,
          f"{region_text} / {pos_text}")
    check("[host] SL enter region shows UDP circuit handshake + CAPS names/count",
          "Handshake" in circuit_text and "Replied" in circuit_text and "Movement" in circuit_text and
          "10 项" in caps_text and "AgentState" in caps_text, f"{circuit_text} / {caps_text}")
    check("[host] SL badge/state reflect 已入区 and enter disabled",
          (await page.text_content("#slBadge")).strip() == "已入区" and
          "已入区" in (await page.text_content("#slState")) and await page.is_disabled("#slEnterBtn"))
    await page.wait_for_function(
        "document.getElementById('slPackets').textContent.includes('219') && document.getElementById('slPackets').textContent.includes('16')",
        timeout=6000)
    check("[host] SL region status is polled while panel is open (packet counters update)",
          "219" in (await page.text_content("#slPackets")) and "16" in (await page.text_content("#slPackets")))
    await page.screenshot(path=str(shot_dir / f"{shot_prefix}-sl-login.png"))
    # Security: the browser-only webSession bearer token must never be rendered or persisted.
    leak = await page.evaluate("""() => {
        const secret = 'mock-sl-web-session-secret';
        const storage = [];
        try { storage.push(...Object.values(localStorage), ...Object.values(sessionStorage)); } catch (_) {}
        return {
            dom: document.body.innerHTML.includes(secret),
            storage: storage.some((v) => String(v).includes(secret)),
            text: document.body.innerText.includes(secret),
        };
    }""")
    check("[host] SL webSession token is not in DOM text or browser storage",
          not leak["dom"] and not leak["storage"] and not leak["text"], str(leak))

    # Closing the panel keeps the session alive; reopening restores the same state.
    await page.click("#slClose")
    await page.wait_for_timeout(250)
    check("[host] closing SL panel keeps live SL session in gateway memory",
          await page.is_hidden("#slLoginPanel") and await page.evaluate("window.__wvDebug.slState()") == "in_region")
    await _release_pointer_lock(page)
    await page.click("#btnSlLogin")
    await page.wait_for_selector("#slLoginPanel:not(.hidden)", timeout=5000)
    check("[host] reopening SL panel via HUD restores region state",
          "Halosaur" in (await page.text_content("#slRegion")) and
          await page.evaluate("window.__wvDebug.slState()") == "in_region")

    # Logout stops UDP region session and clears all UI state.
    await page.click("#slLogoutBtn")
    await page.wait_for_function("window.__wvDebug.slState() === 'logged_out'", timeout=8000)
    check("[host] SL logout clears panel, badge and disables logout",
          "未登录" in (await page.text_content("#slState")) and
          (await page.text_content("#slBadge")).strip() == "未登录" and
          (await page.text_content("#slRegion")).strip() == "—" and
          await page.is_disabled("#slLogoutBtn") and await page.is_enabled("#slLoginBtn"))
    check("[host] SL logout reached gateway and removed session",
          mock["logged_out"] is True and mock["sessions"] == 0, str({k: mock[k] for k in ("sessions", "logged_out")}))
    await page.click("#slClose")
    await page.wait_for_timeout(200)


async def exercise_multiclient(browser, host_url: str, shot_dir: Path, check) -> None:
    """#1 multi-client session: second device is standby → 一键接管; ?spectate=1 is read-only."""
    page_a = await browser.new_page(viewport={"width": 1280, "height": 760})
    errs_a: list[str] = []
    page_a.on("pageerror", lambda e: errs_a.append(str(e)))
    await page_a.goto(host_url, wait_until="load")
    await page_a.wait_for_selector("#hud:not(.hidden)", timeout=40000)
    await page_a.wait_for_function("window.__wvDebug.role() === 'controller'", timeout=10000)
    await page_a.wait_for_timeout(600)
    check("[multi] first device is controller and keeps the normal HUD",
          (await page_a.evaluate("window.__wvDebug.role()")) == "controller" and
          await page_a.is_hidden("#sessionBanner") and await page_a.is_hidden("#badgeSession"))

    # Second device connecting to the same host becomes standby (read-only).
    page_b = await browser.new_page(viewport={"width": 1280, "height": 760})
    errs_b: list[str] = []
    page_b.on("pageerror", lambda e: errs_b.append(str(e)))
    await page_b.goto(host_url, wait_until="load")
    await page_b.wait_for_selector("#hud:not(.hidden)", timeout=40000)
    await page_b.wait_for_function("() => { const e = document.getElementById('sessionBanner'); return e && !e.classList.contains('hidden') && e.textContent.trim().length > 0; }", timeout=10000)
    await page_b.wait_for_function("window.__wvDebug.role() === 'standby'", timeout=10000)
    b_text = (await page_b.text_content("#sessionBanner")).strip()
    b_badge = (await page_b.text_content("#badgeSession")).strip()
    check("[multi] second device joins as standby with switch notice + 接管 button",
          await page_b.evaluate("window.__wvDebug.role()") == "standby" and "另一台设备" in b_text and
          await page_b.is_visible("#btnTakeover") and "待接管" in b_badge, f"{b_badge} | {b_text}")
    check("[multi] standby device hides play prompt and touch controls",
          await page_b.is_hidden("#prompt") and await page_b.is_hidden("#touchUi") and
          await page_b.is_hidden("#crosshair"))
    check("[multi] standby device hides the native action menu", await page_b.is_hidden("#nativeMenu"))
    # Standby cannot move the shared avatar.
    pos_a0 = await page_a.evaluate("window.__wvDebug.state().pos")
    await page_b.keyboard.down("w")
    await page_b.wait_for_timeout(500)
    await page_b.keyboard.up("w")
    await page_b.wait_for_timeout(200)
    pos_after_standby = await page_a.evaluate("window.__wvDebug.state().pos")
    moved = max(abs(pos_after_standby[i] - pos_a0[i]) for i in range(2))
    check("[multi] standby keyboard input does not move the shared avatar", moved < 0.05, f"dx={moved:.3f}")
    await page_b.screenshot(path=str(shot_dir / "player-host-standby.png"))

    # 一键接管: second device takes control, first device is demoted with notice.
    await page_b.click("#btnTakeover")
    await page_b.wait_for_function("window.__wvDebug.role() === 'controller'", timeout=6000)
    await page_a.wait_for_function("() => { const e = document.getElementById('sessionBanner'); return e && !e.classList.contains('hidden') && e.textContent.trim().length > 0; }", timeout=6000)
    await page_a.wait_for_function("window.__wvDebug.role() === 'standby'", timeout=6000)
    a_text = (await page_a.text_content("#sessionBanner")).strip()
    check("[multi] takeover promotes second device; old device shows standby banner",
          await page_b.is_hidden("#sessionBanner") and await page_a.is_visible("#btnTakeover") and
          "另一台设备" in a_text and (await page_a.text_content("#badgeSession")).strip() == "待接管 · 只读",
          a_text)
    check("[multi] native menu follows control (new controller sees it, old controller hidden)",
          await page_b.is_visible("#nativeMenu") and await page_a.is_hidden("#nativeMenu"))
    await page_a.screenshot(path=str(shot_dir / "player-host-takeover-old.png"))

    # New controller can walk; old controller can no longer move the avatar.
    if await page_b.is_visible("#playBtn"):
        await page_b.click("#playBtn")
    await page_b.wait_for_timeout(250)
    pos_before_walk = await page_b.evaluate("window.__wvDebug.state().pos")
    await page_b.keyboard.down("w")
    await page_b.wait_for_timeout(900)
    await page_b.keyboard.up("w")
    await page_b.wait_for_timeout(300)
    pos_after_walk = await page_b.evaluate("window.__wvDebug.state().pos")
    moved_b = max(abs(pos_after_walk[i] - pos_before_walk[i]) for i in range(2))
    check("[multi] new controller walks after takeover", moved_b > 0.2,
          f"moved={moved_b:.2f}")
    pos_a_old = await page_a.evaluate("window.__wvDebug.state().pos")
    await page_a.keyboard.down("w")
    await page_a.wait_for_timeout(600)
    await page_a.keyboard.up("w")
    await page_a.wait_for_timeout(250)
    pos_a_old2 = await page_a.evaluate("window.__wvDebug.state().pos")
    moved_old = max(abs(pos_a_old2[i] - pos_a_old[i]) for i in range(2))
    check("[multi] demoted old controller input no longer moves the avatar", moved_old < 0.05,
          f"dx={moved_old:.3f}")

    # Spectator link ?spectate=1: read-only observer receiving live state.
    page_c = await browser.new_page(viewport={"width": 1280, "height": 760})
    errs_c: list[str] = []
    page_c.on("pageerror", lambda e: errs_c.append(str(e)))
    await page_c.goto(host_url + "?spectate=1", wait_until="load")
    await page_c.wait_for_selector("#hud:not(.hidden)", timeout=40000)
    await page_c.wait_for_function("() => { const e = document.getElementById('sessionBanner'); return e && !e.classList.contains('hidden') && e.textContent.trim().length > 0; }", timeout=10000)
    await page_c.wait_for_function("window.__wvDebug.role() === 'spectate'", timeout=10000)
    c_text = (await page_c.text_content("#sessionBanner")).strip()
    check("[multi] ?spectate=1 opens as read-only spectator (banner + badge)",
          await page_c.evaluate("window.__wvDebug.role()") == "spectate" and "只读观战" in c_text and
          (await page_c.text_content("#badgeSession")).strip() == "只读观战", c_text)
    check("[multi] spectator sees no play prompt, takeover button, touch UI, native menu or crosshair",
          await page_c.is_hidden("#prompt") and await page_c.is_hidden("#btnTakeover") and
          await page_c.is_hidden("#touchUi") and await page_c.is_hidden("#nativeMenu") and
          await page_c.is_hidden("#crosshair"))
    # Spectator rendering stays live and follows the controller's authoritative state.
    frames_c0 = await page_c.evaluate("window.__wvDebug.frames()")
    await page_b.keyboard.down("s")
    await page_b.wait_for_timeout(700)
    await page_b.keyboard.up("s")
    await page_b.wait_for_timeout(350)
    frames_c1 = await page_c.evaluate("window.__wvDebug.frames()")
    st_b = await page_b.evaluate("window.__wvDebug.state().pos")
    st_c = await page_c.evaluate("window.__wvDebug.state().pos")
    drift = max(abs(st_b[i] - st_c[i]) for i in range(2))
    check("[multi] spectator renders live frames and mirrors controller position",
          frames_c1 > frames_c0 and drift < 0.05, f"frames {frames_c0}->{frames_c1} drift={drift:.3f}")
    # Spectator keyboard input cannot move the avatar.
    pos_b_before = await page_b.evaluate("window.__wvDebug.state().pos")
    await page_c.keyboard.down("w")
    await page_c.wait_for_timeout(500)
    await page_c.keyboard.up("w")
    await page_c.wait_for_timeout(200)
    pos_b_after = await page_b.evaluate("window.__wvDebug.state().pos")
    moved_c = max(abs(pos_b_after[i] - pos_b_before[i]) for i in range(2))
    check("[multi] spectator keyboard input does not move the avatar", moved_c < 0.05, f"dx={moved_c:.3f}")
    await page_c.screenshot(path=str(shot_dir / "player-host-spectate.png"))
    check("[multi] no page errors in session pages", not (errs_a + errs_b + errs_c),
          "; ".join((errs_a + errs_b + errs_c)[:3]))

    for pg in (page_c, page_b, page_a):
        await pg.close()
    await asyncio.sleep(0.25)


async def run(args) -> int:
    build_dir = (ROOT / args.build_dir).resolve()
    host_bin = build_dir / "native" / "webviewer-host"
    shot_dir = Path(args.screenshot_dir)
    shot_dir.mkdir(parents=True, exist_ok=True)

    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
        if not cond:
            failures.append(name)

    modes = ["host", "standalone"] if args.mode == "both" else [args.mode]
    if "host" in modes and not host_bin.exists():
        print(f"webviewer-host not found at {host_bin}; build first", file=sys.stderr)
        return 2

    host_proc = None
    static_proc = None
    sl_mock_srv = None
    sl_mock_state = None
    urls: dict[str, str] = {}
    # Fresh throw-away dirs per run: extensions now persist SQLite state (inventory,
    # social, media, marketplace), so a shared library/ext-data dir would let a
    # previous run leak items, friends or playback state into this one.
    run_tmp = Path(tempfile.mkdtemp(prefix="wv-browser-e2e-"))
    try:
        if "host" in modes:
            port = free_port()
            lib_dir = run_tmp / "library"
            ext_log_dir = run_tmp / "ext-logs"
            ext_data_dir = run_tmp / "ext-data"
            sl_mock_srv, sl_mock_state = make_mock_sl_gateway()
            sl_port = sl_mock_srv.server_address[1]
            host_proc = subprocess.Popen(
                [str(host_bin), "--pack", str(ROOT / "demo" / "coastal-demo.inrealm"),
                 "--web-root", str(ROOT / "web"), "--library", str(lib_dir), "--port", str(port),
                 "--extensions", str(ROOT / "extensions"), "--ext-log-dir", str(ext_log_dir),
                 "--ext-data-dir", str(ext_data_dir), "--sl-gateway-port", str(sl_port)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            line = host_proc.stdout.readline()
            check("host started", "listening on http://127.0.0.1:" in line, line.strip())
            if failures:
                return 1
            urls["host"] = f"http://127.0.0.1:{port}/"
        if "standalone" in modes:
            port = free_port()
            static_proc = subprocess.Popen(
                [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1", "--directory", str(ROOT / "web")],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            await asyncio.sleep(0.8)
            urls["standalone"] = f"http://127.0.0.1:{port}/"

        async with async_playwright() as p:
            launch_kwargs = {"args": ["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                      "--ignore-gpu-blocklist", "--enable-webgl"]}
            exe = chrome_path()
            if exe:
                launch_kwargs["executable_path"] = exe
            browser = await p.chromium.launch(**launch_kwargs)

            for mode in modes:
                page = await browser.new_page(viewport={"width": 1280, "height": 760})
                console_errors: list[str] = []
                page.on("pageerror", lambda e: console_errors.append(f"pageerror: {e}"))
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                await page.goto(urls[mode], wait_until="load")
                await exercise_player(page, "player-host" if mode == "host" else "player-standalone",
                                      shot_dir, mode, check, sl_mock_state if mode == "host" else None)
                serious = [e for e in console_errors
                           if "favicon" not in e and "404" not in e and "Failed to load resource" not in e]
                check(f"[{mode}] no browser console errors", not serious, "; ".join(serious[:3]))
                await page.close()

            if "host" in modes:
                await exercise_multiclient(browser, urls["host"], shot_dir, check)

            # Mobile layout smoke (touch buttons incl. five-feature controls).
            mobile_mode = modes[-1]
            mobile = await browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True,
                                            device_scale_factor=3)
            await mobile.goto(urls[mobile_mode], wait_until="load")
            await mobile.wait_for_selector("#hud:not(.hidden)", timeout=40000)
            await mobile.wait_for_timeout(700)
            check(f"[{mobile_mode}] mobile shows touch controls", await mobile.is_visible("#touchUi"))
            for bid in ("btnTouch", "btnSit", "btnPay", "btnChat", "btnJump"):
                check(f"[{mobile_mode}] mobile button {bid} visible", await mobile.is_visible(f"#{bid}"))
            check(f"[{mobile_mode}] mobile hint mentions sit", "坐下" in (await mobile.text_content("#hint")))
            # Mobile render quality policy: 3x device DPR is capped (1.5 or 1.25 low-end),
            # draw distance 96m/64m; desktop page previously kept DPR<=2.
            mq = await mobile.evaluate("window.__wvDebug.quality()")
            check(f"[{mobile_mode}] mobile DPR capped at <=1.5 on a 3x screen",
                  mq["mobile"] is True and 1.0 <= mq["baseDpr"] <= 1.5 and abs(mq["pixelRatio"] - mq["baseDpr"]) < 1e-6,
                  str(mq))
            check(f"[{mobile_mode}] mobile draw distance tier applied (96m standard / 64m low-end) + DRS enabled",
                  mq["drawDistance"] in (64, 96) and mq["drsEnabled"] is True and mq["shadowMap"] == 1024, str(mq))
            body_quality = await mobile.evaluate("document.body.dataset.quality")
            check(f"[{mobile_mode}] body quality tag reflects mobile tier", body_quality in ("mobile", "mobile-low"), body_quality)
            # Pocket Mode on touch UI
            mf0 = await mobile.evaluate("window.__wvDebug.frames()")
            await mobile.click("#btnPocket")
            await mobile.wait_for_selector("#pocketOverlay:not(.hidden)", timeout=5000)
            await mobile.wait_for_timeout(250)
            mf1 = await mobile.evaluate("window.__wvDebug.frames()")
            await mobile.wait_for_timeout(600)
            mf2 = await mobile.evaluate("window.__wvDebug.frames()")
            check(f"[{mobile_mode}] mobile Pocket Mode stops 3D rendering", mf1 > 0 and mf2 == mf1, f"{mf1} -> {mf2}")
            await mobile.screenshot(path=str(shot_dir / "player-mobile-pocket.png"))
            await mobile.tap("#pocketResume")
            await mobile.wait_for_function(f"window.__wvDebug.frames() > {mf2}", timeout=5000)
            check(f"[{mobile_mode}] mobile tap resumes rendering", (await mobile.evaluate("window.__wvDebug.pocket()")) is False)
            await mobile.wait_for_timeout(300)
            await exercise_app_drawer(mobile, mobile_mode, shot_dir, "player-mobile", check, mobile=True)
            await mobile.screenshot(path=str(shot_dir / "player-mobile.png"))
            await mobile.close()

            await browser.close()
    finally:
        if sl_mock_srv is not None:
            sl_mock_srv.shutdown()
            sl_mock_srv.server_close()
        for proc in (host_proc, static_proc):
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                if proc.stdout is not None:
                    proc.stdout.close()
        shutil.rmtree(run_tmp, ignore_errors=True)

    print("RESULT:", "PASS" if not failures else f"FAIL ({', '.join(failures)})")
    return 0 if not failures else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-dir", default="build")
    ap.add_argument("--screenshot-dir", default=str(ROOT / "docs" / "screenshots"))
    ap.add_argument("--mode", choices=["host", "standalone", "both"], default="both")
    args = ap.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())