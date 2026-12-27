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


async def exercise_player(page, shot_prefix: str, shot_dir: Path, mode: str, check) -> None:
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
    await page.wait_for_function("document.querySelector('[data-copilot=\"output\"]')?.dataset.kind === 'chat_summary'", timeout=9000)
    copilot_summary = (await page.text_content('[data-copilot="output"]')).strip()
    check("[host] clicking 总结最近聊天 returns a chat summary with participants/topics",
          "聊天摘要" in copilot_summary and "访客" in copilot_summary and "不执行" in copilot_summary,
          copilot_summary[:110].replace("\n", " | "))
    await page.locator('[data-copilot="intent"]').fill("想找个座位坐下")
    await page.locator('[data-copilot="recommend"]').click()
    await page.wait_for_function("document.querySelector('[data-copilot=\"output\"]')?.dataset.kind === 'interaction_recommend'", timeout=9000)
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
    await page_b.wait_for_selector("#sessionBanner:not(.hidden)", timeout=10000)
    await page_b.wait_for_function("window.__wvDebug.role() === 'standby'", timeout=10000)
    b_text = (await page_b.text_content("#sessionBanner")).strip()
    b_badge = (await page_b.text_content("#badgeSession")).strip()
    check("[multi] second device joins as standby with switch notice + 接管 button",
          await page_b.evaluate("window.__wvDebug.role()") == "standby" and "另一台设备" in b_text and
          await page_b.is_visible("#btnTakeover") and "待接管" in b_badge, f"{b_badge} | {b_text}")
    check("[multi] standby device hides play prompt and touch controls",
          await page_b.is_hidden("#prompt") and await page_b.is_hidden("#touchUi") and
          await page_b.is_hidden("#crosshair"))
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
    await page_a.wait_for_selector("#sessionBanner:not(.hidden)", timeout=6000)
    await page_a.wait_for_function("window.__wvDebug.role() === 'standby'", timeout=6000)
    a_text = (await page_a.text_content("#sessionBanner")).strip()
    check("[multi] takeover promotes second device; old device shows standby banner",
          await page_b.is_hidden("#sessionBanner") and await page_a.is_visible("#btnTakeover") and
          "另一台设备" in a_text and (await page_a.text_content("#badgeSession")).strip() == "待接管 · 只读",
          a_text)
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
    await page_c.wait_for_selector("#sessionBanner:not(.hidden)", timeout=10000)
    await page_c.wait_for_function("window.__wvDebug.role() === 'spectate'", timeout=10000)
    c_text = (await page_c.text_content("#sessionBanner")).strip()
    check("[multi] ?spectate=1 opens as read-only spectator (banner + badge)",
          await page_c.evaluate("window.__wvDebug.role()") == "spectate" and "只读观战" in c_text and
          (await page_c.text_content("#badgeSession")).strip() == "只读观战", c_text)
    check("[multi] spectator sees no play prompt, takeover button, touch UI or crosshair",
          await page_c.is_hidden("#prompt") and await page_c.is_hidden("#btnTakeover") and
          await page_c.is_hidden("#touchUi") and await page_c.is_hidden("#crosshair"))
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
            host_proc = subprocess.Popen(
                [str(host_bin), "--pack", str(ROOT / "demo" / "coastal-demo.inrealm"),
                 "--web-root", str(ROOT / "web"), "--library", str(lib_dir), "--port", str(port),
                 "--extensions", str(ROOT / "extensions"), "--ext-log-dir", str(ext_log_dir),
                 "--ext-data-dir", str(ext_data_dir)],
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
                                      shot_dir, mode, check)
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
            await mobile.screenshot(path=str(shot_dir / "player-mobile.png"))
            await mobile.close()

            await browser.close()
    finally:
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