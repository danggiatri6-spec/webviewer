#!/usr/bin/env python3
"""social extension — process entrypoint (webviewer-ext/1).

Friends / groups / IM conversations, aligned with the SL viewer modules
llimview, llinstantmessage, llfloaterfriends and LLRelationship. Thin
bootstrap only; domain code lives in `wv_social`.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SDK = os.path.join(os.path.dirname(HERE), "_sdk")
if os.path.isdir(SDK):
    sys.path.insert(0, SDK)

from wv_social.api import build_app  # noqa: E402
from wv_social.service import SocialService, default_data_dir  # noqa: E402

EXT_ID = "social"
VERSION = os.environ.get("WV_EXT_VERSION", "0.2.0")


def main():
    service = SocialService(os.environ.get("WV_EXT_DATA_DIR") or default_data_dir(EXT_ID))
    build_app(service, VERSION, EXT_ID).run()


if __name__ == "__main__":
    main()