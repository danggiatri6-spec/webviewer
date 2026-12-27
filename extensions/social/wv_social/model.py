"""Social graph value objects + validation."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

NAME_MAX = 63
STATUS_MAX = 254          # SL profile "born/status" text limit
MSG_TEXT_MAX = 1024
ROLES = ("member", "officer", "owner")
IM_KINDS = ("direct", "group", "ad-hoc")


class ValidationError(ValueError):
    pass


def is_uuid(value: str) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.match(value))


def _uuid(value: str, name: str) -> None:
    if not is_uuid(value):
        raise ValidationError(f"{name} must be a UUID")


def _text(value: str, name: str, limit: int, allow_empty: bool) -> None:
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise ValidationError(f"{name} must not be empty")
    if len(value.encode("utf-8")) > limit:
        raise ValidationError(f"{name} exceeds {limit} bytes")


@dataclass
class Friend:
    """An SL friend with buddy rights (LLRelationship) and presence."""

    id: str
    name: str                     # display name / legacy name
    username: str = ""            # SL account name, e.g. "linqin.qin"
    online: bool = False
    region: str = "离线"
    status: str = ""
    see_online: bool = True       # LLRelationship: online status visible
    see_on_map: bool = True       # LLRelationship: map location visible
    modify_objects: bool = False  # LLRelationship: may edit my objects
    last_seen: int = 0

    def validate(self) -> None:
        _uuid(self.id, "friend.id")
        _text(self.name, "friend.name", NAME_MAX, allow_empty=False)
        _text(self.status, "friend.status", STATUS_MAX, allow_empty=True)
        _text(self.region, "friend.region", NAME_MAX, allow_empty=True)
        if self.username and not re.match(r"^[a-z0-9._-]{1,63}$", self.username):
            raise ValidationError("friend.username must be an SL account name")

    @property
    def rights(self) -> dict:
        return {
            "seeOnline": self.see_online,
            "seeOnMap": self.see_on_map,
            "modifyObjects": self.modify_objects,
        }

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "username": self.username,
            "online": self.online,
            "region": self.region,
            "status": self.status,
            "rights": self.rights,
            "lastSeen": self.last_seen,
        }


@dataclass
class Group:
    id: str
    name: str
    members: int = 1
    role: str = "member"
    open_join: bool = False
    charter: str = ""
    fee: int = 0  # L$ join fee

    def validate(self) -> None:
        _uuid(self.id, "group.id")
        _text(self.name, "group.name", NAME_MAX, allow_empty=False)
        if not isinstance(self.members, int) or self.members < 1:
            raise ValidationError("group.members must be >= 1")
        if self.role not in ROLES:
            raise ValidationError(f"group.role must be one of {ROLES}")
        if not isinstance(self.fee, int) or self.fee < 0:
            raise ValidationError("group.fee must be >= 0")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "members": self.members,
            "role": self.role,
            "openJoin": self.open_join,
            "charter": self.charter,
            "fee": self.fee,
        }


@dataclass
class IMSession:
    """One conversation row in LLIMModel: peer, unread count, last message."""

    id: str
    kind: str
    title: str
    peer_id: str
    unread: int = 0
    muted: bool = False
    last_sender: str = ""
    last_text: str = ""
    last_at: int = 0

    def validate(self) -> None:
        _uuid(self.id, "session.id")
        _uuid(self.peer_id, "session.peerId")
        if self.kind not in IM_KINDS:
            raise ValidationError(f"session.kind must be one of {IM_KINDS}")
        _text(self.title, "session.title", NAME_MAX, allow_empty=False)
        if not isinstance(self.unread, int) or self.unread < 0:
            raise ValidationError("session.unread must be >= 0")
        _text(self.last_text, "session.lastText", MSG_TEXT_MAX, allow_empty=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "peerId": self.peer_id,
            "unread": self.unread,
            "muted": self.muted,
            "lastMessage": {
                "from": self.last_sender,
                "text": self.last_text,
                "at": self.last_at,
            },
        }