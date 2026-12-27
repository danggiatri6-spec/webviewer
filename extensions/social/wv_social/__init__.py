"""wv_social — SL social graph domain model (friends / groups / IM sessions).

Aligned with the Second Life viewer modules:
  indra/newview/llimview.*            IM session list (LLIMModel)
  indra/newview/llfloaterfriends.*    friends floater
  indra/newview/llimviewheaderview    session header (peer, unread count)
  LLRelationship (llmodifyfriend / llgrant) buddy rights:
      can see online, can see on map, can modify objects
"""

__all__ = ["model", "seed", "store", "service", "api"]