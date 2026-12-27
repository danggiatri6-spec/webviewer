#!/usr/bin/env bash
# Build the WebAssembly shared core for the standalone (no PC) web mode.
#
# Compiles the SAME C++ modules the native host uses — SceneRuntime
# (local_scene_pack + visibility_policy + PNG heightmap), PlayerWorld and
# InteractionMap — with Emscripten into web/wasm/wvcore.{js,wasm}.
#
# Usage: tools/build_wasm.sh [emsdk_env.sh path]
# Requires emsdk (https://emscripten.org). Tested with emsdk "latest".
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EMSDK_ENV="${1:-$HOME/emsdk/emsdk_env.sh}"
if ! command -v em++ >/dev/null 2>&1; then
  if [ -f "$EMSDK_ENV" ]; then
    # shellcheck disable=SC1090
    source "$EMSDK_ENV" >/dev/null
  else
    echo "em++ not found; install emsdk or pass the path to emsdk_env.sh" >&2
    exit 1
  fi
fi

OUT_DIR="$ROOT/web/wasm"
mkdir -p "$OUT_DIR"

em++ -O2 -std=c++17 \
  -I "$ROOT/native/include" -I "$ROOT/native/third_party/inrealm" \
  "$ROOT/native/src/json.cpp" \
  "$ROOT/native/src/heightmap.cpp" \
  "$ROOT/native/src/scene.cpp" \
  "$ROOT/native/src/player_world.cpp" \
  "$ROOT/native/src/interactions.cpp" \
  "$ROOT/native/third_party/inrealm/local_scene_pack.cpp" \
  "$ROOT/native/third_party/inrealm/visibility_policy.cpp" \
  "$ROOT/native/wasm/wasm_api.cpp" \
  -sUSE_ZLIB=1 -sFORCE_FILESYSTEM=1 -sALLOW_MEMORY_GROWTH=1 -sINITIAL_MEMORY=64MB -sSTACK_SIZE=1MB \
  -sMODULARIZE=1 -sEXPORT_NAME=createWvCore -sENVIRONMENT=web \
  -sEXPORTED_RUNTIME_METHODS='ccall,cwrap,FS,HEAPU8,UTF8ToString' \
  -sFILESYSTEM=1 \
  -o "$OUT_DIR/wvcore.js"

echo "built: $OUT_DIR/wvcore.js $OUT_DIR/wvcore.wasm"
ls -la "$OUT_DIR"