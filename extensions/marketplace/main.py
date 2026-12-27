#!/usr/bin/env python3
"""marketplace extension — process entrypoint (webviewer-ext/1).

Read-only SL Marketplace browser: listings, orders (place order -> charge) and
Direct Delivery records into the inventory "Received Items" folder, with an
explicit sandbox/live transaction mode. Domain code lives in `wv_marketplace`.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SDK = os.path.join(os.path.dirname(HERE), "_sdk")
if os.path.isdir(SDK):
    sys.path.insert(0, SDK)

from wv_marketplace.api import build_app  # noqa: E402
from wv_marketplace.service import MarketplaceService, default_data_dir  # noqa: E402

EXT_ID = "marketplace"
VERSION = os.environ.get("WV_EXT_VERSION", "0.2.0")


def main():
    service = MarketplaceService(os.environ.get("WV_EXT_DATA_DIR") or default_data_dir(EXT_ID))
    build_app(service, VERSION, EXT_ID).run()


if __name__ == "__main__":
    main()