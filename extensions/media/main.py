#!/usr/bin/env python3
"""media extension — process entrypoint (webviewer-ext/1).

Parcel audio streams / media-on-a-prim entries + playback state, aligned with
SL llaudio / llprimitive/llmediaentry / LLStreamingAudio. Domain code lives in
`wv_media`.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SDK = os.path.join(os.path.dirname(HERE), "_sdk")
if os.path.isdir(SDK):
    sys.path.insert(0, SDK)

from wv_media.api import build_app  # noqa: E402
from wv_media.service import MediaService, default_data_dir  # noqa: E402

EXT_ID = "media"
VERSION = os.environ.get("WV_EXT_VERSION", "0.2.0")


def main():
    service = MediaService(os.environ.get("WV_EXT_DATA_DIR") or default_data_dir(EXT_ID))
    build_app(service, VERSION, EXT_ID).run()


if __name__ == "__main__":
    main()