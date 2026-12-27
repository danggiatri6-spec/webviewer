#!/usr/bin/env python3
"""Headless-browser end-to-end check for the webviewer Player Mode.

Starts `webviewer-host` with the demo Scene Pack, loads the three.js page in
Chromium (Playwright, software WebGL), verifies the HUD connects, walks
forward with the W key, toggles fly with F and captures screenshots.

Env:
  CHROME_PATH   path to a Chromium binary (default: auto-detect /usr/local/bin/chromium)
  SCREENSHOT_DIR where to write screenshots (default: docs/screenshots)

Usage: browser_e2e.py [--build-dir build]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import socket
import subprocess
import sys
import time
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


async def run(args) -> int:
    build_dir = (ROOT / args.build_dir).resolve()
    host_bin = build_dir / "native" / "webviewer-host"
    if not host_bin.exists():
        print(f"webviewer-host not found at {host_bin}; build first", file=sys.stderr)
        return 2

    shot_dir = (ROOT / args.screenshot_dir)
    shot_dir.mkdir(parents=True, exist_ok=True)
    port = free_port()
    lib_dir = ROOT / "build" / "e2e-library"
    proc = subprocess.Popen(
        [str(host_bin), "--pack", str(ROOT / "demo" / "coastal-demo.inrealm"),
         "--web-root", str(ROOT / "web"), "--library", str(lib_dir), "--port", str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
        if not cond:
            failures.append(name)

    try:
        line = proc.stdout.readline()
        check("host started", "listening on http://127.0.0.1:" in line, line.strip())
        if failures:
            return 1

        async with async_playwright() as p:
            launch_kwargs = {"args": ["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                      "--ignore-gpu-blocklist", "--enable-webgl"]}
            exe = chrome_path()
            if exe:
                launch_kwargs["executable_path"] = exe
            browser = await p.chromium.launch(**launch_kwargs)
            page = await browser.new_page(viewport={"width": 1280, "height": 760})
            console_errors: list[str] = []
            page.on("pageerror", lambda e: console_errors.append(f"pageerror: {e}"))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

            await page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
            await page.wait_for_selector("#hud:not(.hidden)", timeout=30000)
            await page.wait_for_timeout(800)

            check("title shown", (await page.text_content("#sceneTitle")) == "WebViewer Coastal Demo")
            check("net badge ok", "C++ Host" in (await page.text_content("#badgeNet")))
            check("player badge read-only", "PLAYER MODE" in (await page.text_content("#badgePlayer")))
            check("no fatal overlay", await page.is_hidden("#fatal"))

            def parse_pos(text: str) -> tuple[float, float, float]:
                nums = [float(tok) for tok in text.replace("x", " ").replace("y", " ").replace("z", " ").split()]
                return nums[0], nums[1], nums[2]

            pos0 = await page.text_content("#hudPos")
            state0 = await page.text_content("#hudState")
            check("initial state on ground", "地面行走" in state0, state0)

            # Hide the start prompt via the Play button (may or may not get pointer lock headless).
            await page.click("#playBtn")
            await page.wait_for_timeout(300)

            # Walk forward for ~1.6 s.
            await page.keyboard.down("w")
            await page.wait_for_timeout(1600)
            await page.keyboard.up("w")
            await page.wait_for_timeout(500)
            pos1 = await page.text_content("#hudPos")
            check("W moves the player (authoritative state changed)", pos1 != pos0, f"{pos0} -> {pos1}")

            # Jump: z should rise above the ground and then land back.
            _, _, z1 = parse_pos(pos1)
            await page.keyboard.press("Space")
            max_z = z1
            for _ in range(24):
                await page.wait_for_timeout(70)
                pz = parse_pos(await page.text_content("#hudPos"))[2]
                max_z = max(max_z, pz)
            await page.wait_for_timeout(700)
            pos2 = await page.text_content("#hudPos")
            _, _, z2 = parse_pos(pos2)
            check("jump rises then lands", max_z > z1 + 0.3 and abs(z2 - z1) < 0.25,
                  f"ground z={z1:.2f}, apex z={max_z:.2f}, landed z={z2:.2f}")

            await page.wait_for_timeout(700)
            await page.screenshot(path=str(shot_dir / "player-ground.png"))

            # Toggle fly and ascend.
            await page.keyboard.press("f")
            await page.keyboard.down("Space")
            await page.wait_for_timeout(2600)
            await page.keyboard.up("Space")
            await page.wait_for_timeout(600)
            state3 = await page.text_content("#hudState")
            pos3 = await page.text_content("#hudPos")
            check("F + Space enters flying and ascends", "飞行中" in state3 and pos3 != pos2, f"{state3} | {pos2} -> {pos3}")
            await page.screenshot(path=str(shot_dir / "player-fly.png"))

            serious = [e for e in console_errors if "favicon" not in e]
            check("no browser console errors", not serious, "; ".join(serious[:3]))

            # Touch layout smoke test (mobile viewport).
            mobile = await browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
            await mobile.goto(f"http://127.0.0.1:{port}/", wait_until="load")
            await mobile.wait_for_selector("#hud:not(.hidden)", timeout=30000)
            await mobile.wait_for_timeout(600)
            check("mobile shows touch controls", await mobile.is_visible("#touchUi"))
            await mobile.screenshot(path=str(shot_dir / "player-mobile.png"))
            await mobile.close()

            await browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    print("RESULT:", "PASS" if not failures else f"FAIL ({', '.join(failures)})")
    return 0 if not failures else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-dir", default="build")
    ap.add_argument("--screenshot-dir", default="docs/screenshots")
    args = ap.parse_args()
    if args.screenshot_dir == "docs/screenshots":
        args.screenshot_dir = str(ROOT / "docs" / "screenshots")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())