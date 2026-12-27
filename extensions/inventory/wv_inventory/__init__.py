"""wv_inventory — SL inventory domain model for the webviewer inventory extension.

Aligned with Second Life viewer headers (sl-hybrid-viewer):
  indra/llinventory/llinventory.h          LLInventoryObject/Item/Category
  indra/llinventory/llpermissionsflags.h   PERM_TRANSFER/MODIFY/COPY/MOVE
  indra/llinventory/llinventorytype.h      LLInventoryType::EType
  indra/llcommon/llassettype.h             LLAssetType::EType
  indra/llinventory/llfoldertype.h         LLFolderType::EType
  indra/llinventory/llinventorydefines.h   LLInventoryItemFlags
"""

__all__ = ["model", "seed", "store", "service", "api"]