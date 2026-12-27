#!/usr/bin/env python3
"""inventory extension — process entrypoint (webviewer-ext/1).

Thin bootstrap: locates the shared SDK, opens the SQLite-backed InventoryService
under WV_EXT_DATA_DIR, wires the HTTP routes and hands control to wv_ext.
All SL inventory rules live in the `wv_inventory` package next to this file.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SDK = os.path.join(os.path.dirname(HERE), "_sdk")
if os.path.isdir(SDK):
    sys.path.insert(0, SDK)

from wv_inventory.api import build_app  # noqa: E402
from wv_inventory.service import InventoryService, default_data_dir  # noqa: E402

EXT_ID = "inventory"
VERSION = os.environ.get("WV_EXT_VERSION", "0.3.0")


def main():
    service = InventoryService(os.environ.get("WV_EXT_DATA_DIR") or default_data_dir(EXT_ID))
    build_app(service, VERSION, EXT_ID).run()


if __name__ == "__main__":
    main()