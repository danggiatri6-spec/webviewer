#!/usr/bin/env bash
# One-command launcher for InRealm WebViewer (PC Host + SL Gateway) for Mobile Browser play.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

HOST_PORT="${WV_PORT:-8080}"
GW_PORT="${SL_GW_PORT:-8788}"
HOST_BIN="${WV_HOST_BIN:-$REPO_ROOT/build/webviewer-host}"

if [[ ! -x "$HOST_BIN" ]]; then
  echo "[run-sl-mobile] Building webviewer-host..."
  mkdir -p "$REPO_ROOT/build"
  if command -v cmake >/dev/null 2>&1; then
    cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
    cmake --build build --target webviewer-host -j
    if [[ -x "$REPO_ROOT/build/native/webviewer-host" ]]; then
      cp -f "$REPO_ROOT/build/native/webviewer-host" "$HOST_BIN"
    elif [[ -x "$REPO_ROOT/build/bin/webviewer-host" ]]; then
      cp -f "$REPO_ROOT/build/bin/webviewer-host" "$HOST_BIN"
    fi
  else
    g++ -std=c++17 -O2 -Wall -Wextra \
      -DWEBVIEWER_SOURCE_DIR="\"$REPO_ROOT\"" \
      -Inative/include -Inative/third_party/inrealm \
      native/src/json.cpp native/src/heightmap.cpp native/src/ws.cpp \
      native/src/scene.cpp native/src/player_world.cpp native/src/interactions.cpp \
      native/src/module_manager.cpp native/src/host.cpp native/src/main.cpp \
      native/third_party/inrealm/local_scene_pack.cpp native/third_party/inrealm/visibility_policy.cpp \
      -lz -pthread -o "$HOST_BIN"
  fi
fi
if [[ ! -x "$HOST_BIN" ]]; then
  echo "[run-sl-mobile] ERROR: webviewer-host was not produced at $HOST_BIN" >&2
  exit 1
fi

echo "[run-sl-mobile] Starting SL Login/Region Gateway on 127.0.0.1:${GW_PORT}..."
python3 -m gateway.sl_login_gateway --host 127.0.0.1 --port "$GW_PORT" &
GW_PID=$!

cleanup() {
  echo ""
  echo "[run-sl-mobile] Stopping gateway (PID $GW_PID)..."
  kill "$GW_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

sleep 0.6

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
echo "============================================================"
echo " InRealm WebViewer (Real Second Life Mobile Mode)"
echo " PC Local : http://127.0.0.1:${HOST_PORT}"
if [[ -n "$LAN_IP" ]]; then
  echo " Mobile   : http://${LAN_IP}:${HOST_PORT}"
fi
echo "============================================================"

"$HOST_BIN" \
  --pack "$REPO_ROOT/demo/coastal-demo.inrealm" \
  --web-root "$REPO_ROOT/web" \
  --interactions "$REPO_ROOT/demo/coastal-demo.interactions.json" \
  --bind 0.0.0.0 --port "$HOST_PORT" \
  --sl-gateway-port "$GW_PORT" \
  --library "${WV_LIBRARY_DIR:-$REPO_ROOT/build/library}"
