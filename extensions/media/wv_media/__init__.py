"""wv_media — SL audio / media domain model for the webviewer media extension.

Aligned with Second Life viewer sources:
  indra/llaudio/llaudioengine.h        master gain / streaming audio impl
  indra/llinventory/llparcel.h         LLParcel::getMusicURL / setMusicURL (parcel audio)
  indra/llprimitive/llmediaentry.h     LLMediaEntry: current URL, home URL,
                                       auto play / loop / scale / zoom, controls
"""

__all__ = ["model", "seed", "store", "service", "api"]