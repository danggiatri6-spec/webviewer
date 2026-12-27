"""Default social graph seed: 5 friends (3 online), 2 groups, 3 IM sessions."""
from __future__ import annotations

from typing import List, Tuple

from .model import Friend, Group, IMSession

F_ID = [
    "f1000000-0000-4000-8000-000000000001",
    "f1000000-0000-4000-8000-000000000002",
    "f1000000-0000-4000-8000-000000000003",
    "f1000000-0000-4000-8000-000000000004",
    "f1000000-0000-4000-8000-000000000005",
]
G_ID = [
    "c1000000-0000-4000-8000-000000000001",
    "c1000000-0000-4000-8000-000000000002",
]
IM_ID = [
    "d1000000-0000-4000-8000-000000000001",
    "d1000000-0000-4000-8000-000000000002",
    "d1000000-0000-4000-8000-000000000003",
]

BASE_TIME = 1766950000


def default_friends() -> List[Friend]:
    return [
        Friend(id=F_ID[0], name="林檎", username="linqin.qin", online=True, region="Coastal Demo",
               status="在海边散步", see_online=True, see_on_map=True, modify_objects=True, last_seen=BASE_TIME),
        Friend(id=F_ID[1], name="阿澈", username="ache.che", online=True, region="Coastal Demo",
               status="搭场景中", see_online=True, see_on_map=True, modify_objects=True, last_seen=BASE_TIME),
        Friend(id=F_ID[2], name="小满", username="xiaoman.man", online=False, region="离线",
               status="", see_online=True, see_on_map=False, modify_objects=False, last_seen=BASE_TIME - 86400),
        Friend(id=F_ID[3], name="Mio", username="mio.mio", online=True, region="InRealm HQ",
               status="AFK", see_online=True, see_on_map=True, modify_objects=False, last_seen=BASE_TIME - 600),
        Friend(id=F_ID[4], name="老陈", username="laochen.chen", online=False, region="离线",
               status="", see_online=False, see_on_map=False, modify_objects=False, last_seen=BASE_TIME - 3 * 86400),
    ]


def default_groups() -> List[Group]:
    return [
        Group(id=G_ID[0], name="海边建造小组", members=12, role="officer", open_join=False,
              charter="一起搭 Coastal Demo 的海边场景。", fee=0),
        Group(id=G_ID[1], name="InRealm 测试群", members=34, role="member", open_join=True,
              charter="InRealm viewer 内测反馈群。", fee=0),
    ]


def default_ims() -> List[IMSession]:
    return [
        IMSession(id=IM_ID[0], kind="direct", title="林檎", peer_id=F_ID[0], unread=2, muted=False,
                  last_sender="林檎", last_text="灯塔那边的灯光我调好了，你来看看？", last_at=BASE_TIME - 120),
        IMSession(id=IM_ID[1], kind="group", title="海边建造小组", peer_id=G_ID[0], unread=1, muted=False,
                  last_sender="阿澈", last_text="长椅的坐姿脚本已经挂上去了。", last_at=BASE_TIME - 900),
        IMSession(id=IM_ID[2], kind="direct", title="Mio", peer_id=F_ID[3], unread=0, muted=True,
                  last_sender="我", last_text="AFK 一会儿，回来找你。", last_at=BASE_TIME - 7200),
    ]


def default_social() -> Tuple[List[Friend], List[Group], List[IMSession]]:
    return default_friends(), default_groups(), default_ims()