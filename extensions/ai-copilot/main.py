#!/usr/bin/env python3
"""ai-copilot extension — process entrypoint (webviewer-ext/1).

Read-only AI copilot sidecar: summarizes recent local chat and recommends nearby
interaction points from scene `interactions`. Compute-only with respect to the
SL world/account: it never sends input/chat/touch/sit/pay and never mutates the
host, wallet or inventory. Only its own isolated SQLite audit log is written.
Domain code lives in `wv_copilot`.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SDK = os.path.join(os.path.dirname(HERE), "_sdk")
if os.path.isdir(SDK):
    sys.path.insert(0, SDK)

from wv_copilot.api import build_app  # noqa: E402
from wv_copilot.service import CopilotService, default_data_dir  # noqa: E402

EXT_ID = "ai-copilot"
VERSION = os.environ.get("WV_EXT_VERSION", "0.1.0")


def main():
    service = CopilotService(os.environ.get("WV_EXT_DATA_DIR") or default_data_dir(EXT_ID))
    build_app(service, VERSION, EXT_ID).run()


if __name__ == "__main__":
    main()
