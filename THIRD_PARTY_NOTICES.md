# Third-party notices

This repository contains or depends on the following third-party components.

## InRealm local scene modules (copied source)

- Location: `native/third_party/inrealm/`
- Origin: `https://github.com/danggiatri6-spec/sl-hybrid-viewer`, branch `feat/inrealm-dualmode-outfit-stream`, commit `aa689188a9`, paths `hybridworld/inrealm_mode/inrealm_local_scene_pack.{h,cpp}` and `hybridworld/inrealm_mode/inrealm_visibility_policy.{h,cpp}`.
- Modifications: `#include` paths only (same-directory headers).
- License: the upstream repository is a derivative of the Second Life viewer and is distributed under the **GNU Lesser General Public License, version 2.1** (see `LICENSE` in the upstream repository). These files retain that license.

## three.js (vendored, unmodified)

- Location: `web/vendor/three/`
- Version: r170 (`three.module.js`, `addons/loaders/GLTFLoader.js`, `addons/utils/BufferGeometryUtils.js`)
- License: **MIT**, full text in `web/vendor/three/LICENSE` (Copyright © 2010-2024 three.js authors).

## zlib (system library)

- Linked by the native host for PNG inflate and ZIP handling.
- License: zlib License (system package `zlib1g-dev` on Debian/Ubuntu).

## Development-only tools (not redistributed)

- **Node.js 22** — used by `tests/e2e_protocol.mjs` (built-in `fetch` and `WebSocket`).
- **Python 3 + Playwright + Chromium** — used by `tests/browser_e2e.py`.
- **CMake / Ninja / g++** — build tooling.

## License of this repository

The new code in this repository (`native/include`, `native/src`, `native/tests`, `web/index.html`,
`web/app.css`, `web/src`, `tools`, `tests`, `docs`) does not yet carry an explicit license file;
the repository owner should choose one before external reuse. Note that the combined binary
contains the LGPL-2.1 modules listed above.
