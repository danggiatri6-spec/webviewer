"""Pure read-only analysis for the AI copilot: chat summary + interaction ranking.

No I/O, no network, no execution: inputs are plain dicts (from the browser
context), outputs are plain dicts. This module is deterministic so it can be
unit-tested without a model provider.
"""
from __future__ import annotations

import math
import re
from collections import Counter

MAX_MESSAGES = 60
MAX_MESSAGE_CHARS = 400
MAX_NAME_CHARS = 48
MAX_INTERACTIONS_PER_KIND = 64
MAX_SUMMARY_POINTS = 5

_STOP_WORDS = {
    "the", "and", "you", "that", "this", "with", "have", "for", "are", "was", "not", "but", "its", "it's",
    "你好", "谢谢", "我们", "你们", "他们", "什么", "怎么", "可以", "一下", "这个", "那个", "就是", "还是",
    "已经", "没有", "不是", "哈哈", "好的", "请问", "一个", "这里", "那里", "现在", "然后", "大家",
}
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_'-]{1,}|[\u4e00-\u9fff]+")
_QUESTION_RE = re.compile(r"[?？]")
_ACTION_ALIASES = {
    "sit": ("坐", "座位", "坐下", "sit", "seat"),
    "pay": ("付", "打赏", "小费", "商店", "售货", "pay", "tip", "shop", "vendor"),
    "greet": ("人", "化身", "玩家", "朋友", "打招呼", "谁", "avatar", "people", "who", "greet", "chat"),
    "touch": ("碰", "触摸", "看看", "看", "touch", "look"),
}
ACTION_LABELS = {"sit": "坐下", "touch": "触碰", "pay": "付款", "greet": "打招呼"}


class ValidationError(ValueError):
    """Bad copilot input (mapped to HTTP 400 by the service)."""


def _finite_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def normalize_messages(raw) -> list[dict]:
    """Validate + clamp chat messages (oldest → newest, last 60 kept)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValidationError("messages must be an array")
    out = []
    for item in raw[-240:]:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str):
            continue
        text = _clip(text.replace("\x00", ""), MAX_MESSAGE_CHARS)
        if not text:
            continue
        name = item.get("name")
        name = _clip(name, MAX_NAME_CHARS) if isinstance(name, str) and name.strip() else "访客"
        msg = {"name": name, "text": text}
        if item.get("from") in ("player", "object"):
            msg["from"] = item["from"]
        if _finite_number(item.get("timeMs")):
            msg["timeMs"] = int(item["timeMs"])
        out.append(msg)
    return out[-MAX_MESSAGES:]


def extract_topics(messages: list[dict], limit: int = 3) -> list[str]:
    counts: Counter = Counter()
    for m in messages:
        for match in _TOKEN_RE.finditer(m["text"]):
            token = match.group(0)
            if token[0].isascii():
                word = token.lower().strip("'-")
                if len(word) >= 2 and word not in _STOP_WORDS:
                    counts[word] += 1
                continue
            if 2 <= len(token) <= 4 and token not in _STOP_WORDS:
                counts[token] += 1
            for i in range(len(token) - 1):
                bg = token[i:i + 2]
                if bg not in _STOP_WORDS:
                    counts[bg] += 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [word for word, _count in ranked[: max(0, limit)]]


def analyze_chat(raw_messages, max_points: int = 3) -> dict:
    """Deterministic local summary: participants, topics, open questions."""
    messages = normalize_messages(raw_messages)
    max_points = max(1, min(MAX_SUMMARY_POINTS, int(max_points))) if _finite_number(max_points) else 3
    if not messages:
        text = "最近没有可总结的聊天。"
        return {
            "kind": "chat_summary", "messageCount": 0, "participants": [], "topics": [], "questions": [],
            "stats": {"messageCount": 0, "participantCount": 0, "questionCount": 0, "charCount": 0},
            "points": [text], "summary": text,
        }
    counts = Counter(m["name"] for m in messages)
    participants = [{"name": name, "count": n} for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    topics = extract_topics(messages)
    questions = [{"name": m["name"], "text": _clip(m["text"], 120)} for m in messages if _QUESTION_RE.search(m["text"])]
    names = "、".join(p["name"] for p in participants[:4]) + (" 等" if len(participants) > 4 else "")
    points = [f"最近 {len(messages)} 条聊天，{len(participants)} 人参与：{names}。"]
    if topics:
        points.append(f"高频话题：{'、'.join(topics)}。")
    if questions:
        latest = questions[-1]
        extra = f"（另有 {len(questions) - 1} 个提问）" if len(questions) > 1 else ""
        points.append(f"待回应：{latest['name']}「{_clip(latest['text'], 36)}」{extra}")
    if len(points) == 1:
        points.append("没有明显的高频话题或提问。")
    points = points[:max_points]
    return {
        "kind": "chat_summary",
        "messageCount": len(messages),
        "participants": participants,
        "topics": topics,
        "questions": questions,
        "stats": {
            "messageCount": len(messages), "participantCount": len(participants),
            "questionCount": len(questions), "charCount": sum(len(m["text"]) for m in messages),
        },
        "points": points,
        "summary": " ".join(points),
    }


def normalize_interactions(raw) -> dict:
    """Clamp the scene interaction lists (unknown / malformed entries are skipped)."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValidationError("interactions must be an object")
    out = {}
    for kind in ("touchables", "seats", "payTargets"):
        rows = raw.get(kind)
        if not isinstance(rows, list):
            rows = []
        kept = []
        for item in rows[:MAX_INTERACTIONS_PER_KIND]:
            if not isinstance(item, dict):
                continue
            entity = item.get("entity")
            seat_id = item.get("seatId")
            label = item.get("label")
            if kind == "seats":
                key = seat_id if isinstance(seat_id, str) and seat_id.strip() else entity
                if not (isinstance(key, str) and key.strip()):
                    continue
                entry = {"seatId": key[:64], "entity": (entity if isinstance(entity, str) and entity else key)[:64],
                         "label": (_clip(label, 64) if isinstance(label, str) and label.strip() else key[:64])}
            else:
                if not (isinstance(entity, str) and entity.strip()):
                    continue
                entry = {"entity": entity[:64],
                         "label": (_clip(label, 64) if isinstance(label, str) and label.strip() else entity[:64])}
            pos = item.get("pos")
            if isinstance(pos, list) and 2 <= len(pos) <= 3 and all(_finite_number(v) for v in pos):
                entry["pos"] = [float(v) for v in pos]
            kept.append(entry)
        out[kind] = kept
    return out


def _detect_preferred_action(intent: str):
    low = (intent or "").lower()
    for action, aliases in _ACTION_ALIASES.items():
        if any(alias in low for alias in aliases):
            return action
    return None


_SL_SIT_KEYWORDS = ("chair", "seat", "sofa", "bench", "stool", "couch", "sit", "椅", "凳", "沙发", "座")
_SL_PAY_KEYWORDS = ("tip", "pay", "vendor", "shop", "store", "buy", "donate", "小费", "打赏", "售货", "商店")


def _classify_sl_object(obj: dict) -> str:
    name = str(obj.get("name") or "").lower()
    if any(k in name for k in _SL_PAY_KEYWORDS):
        return "pay"
    if any(k in name for k in _SL_SIT_KEYWORDS):
        return "sit"
    return "touch"


def normalize_sl_world(raw_sl) -> dict | None:
    if not isinstance(raw_sl, dict):
        return None
    objects = raw_sl.get("objects") if isinstance(raw_sl.get("objects"), list) else []
    avatars = raw_sl.get("avatars") if isinstance(raw_sl.get("avatars"), list) else []
    pos = raw_sl.get("position")
    norm_pos = None
    if isinstance(pos, list) and 2 <= len(pos) <= 3 and all(_finite_number(v) for v in pos):
        norm_pos = [float(v) for v in pos]
    norm_objs = []
    for o in objects[:120]:
        if not isinstance(o, dict):
            continue
        opos = o.get("pos") or o.get("position")
        if not (isinstance(opos, list) and 2 <= len(opos) <= 3 and all(_finite_number(v) for v in opos)):
            continue
        oid = str(o.get("fullId") or o.get("id") or o.get("localId") or "").strip()
        if not oid:
            continue
        name = _clip(str(o.get("name") or f"SL 物体 #{o.get('localId', '')}"), 64)
        norm_objs.append({
            "entity": oid[:64],
            "label": name,
            "pos": [float(v) for v in opos],
            "interactive": bool(o.get("interactive", False)),
            "isAvatar": bool(o.get("isAvatar", False)),
            "action": "greet" if o.get("isAvatar") else _classify_sl_object(o),
        })
    norm_avs = []
    for a in avatars[:40]:
        if not isinstance(a, dict):
            continue
        apos = a.get("pos") or a.get("position")
        if not (isinstance(apos, list) and 2 <= len(apos) <= 3 and all(_finite_number(v) for v in apos)):
            continue
        aid = str(a.get("id") or a.get("fullId") or a.get("name") or "").strip()
        if not aid:
            continue
        norm_avs.append({
            "entity": aid[:64],
            "label": _clip(str(a.get("name") or f"化身 {aid[:8]}"), 64),
            "pos": [float(v) for v in apos],
        })
    bal = raw_sl.get("moneyBalance")
    return {
        "regionName": _clip(str(raw_sl.get("regionName") or ""), 64),
        "position": norm_pos,
        "moneyBalance": int(bal) if isinstance(bal, int) and not isinstance(bal, bool) else None,
        "objects": norm_objs,
        "avatars": norm_avs,
    }


def rank_interactions(player, raw_interactions, intent: str = "", limit: int = 5, sl_world=None) -> dict:
    """Rank nearby seats / touchables / pay targets by distance (intent-aware)."""
    if not isinstance(player, dict):
        raise ValidationError("player must be an object with pos")
    pos = player.get("pos")
    if not isinstance(pos, list) or not (2 <= len(pos) <= 3) or not all(_finite_number(v) for v in pos):
        raise ValidationError("player.pos must be an array of 2-3 finite numbers")
    inter = normalize_interactions(raw_interactions)
    limit = max(1, min(10, int(limit))) if _finite_number(limit) else 5
    intent = intent if isinstance(intent, str) else ""
    preferred = _detect_preferred_action(intent)
    px, py = float(pos[0]), float(pos[1])
    pz = float(pos[2]) if len(pos) == 3 else None
    candidates = []
    for kind, action in (("seats", "sit"), ("touchables", "touch"), ("payTargets", "pay")):
        for entry in inter[kind]:
            if "pos" not in entry:
                continue
            cpos = entry["pos"]
            dz = (cpos[2] - pz) if (pz is not None and len(cpos) == 3) else 0.0
            dist = math.sqrt((cpos[0] - px) ** 2 + (cpos[1] - py) ** 2 + dz * dz)
            item = {"action": action, "entity": entry["entity"], "label": entry["label"], "distance": round(dist, 2)}
            if action == "sit":
                item["seatId"] = entry["seatId"]
            candidates.append(item)
    sl_ctx = normalize_sl_world(sl_world)
    source = "sandbox"
    region_summary = ""
    if sl_ctx and (sl_ctx["objects"] or sl_ctx["avatars"] or sl_ctx["regionName"]):
        source = "sl_live"
        sl_pos = sl_ctx["position"] or [px, py, pz or 0.0]
        spx, spy = float(sl_pos[0]), float(sl_pos[1])
        spz = float(sl_pos[2]) if len(sl_pos) == 3 else None
        seen_ids = set()
        sl_candidates = []
        for a in sl_ctx["avatars"]:
            if a["entity"] in seen_ids:
                continue
            seen_ids.add(a["entity"])
            apos = a["pos"]
            dz = (apos[2] - spz) if (spz is not None and len(apos) == 3) else 0.0
            dist = math.sqrt((apos[0] - spx) ** 2 + (apos[1] - spy) ** 2 + dz * dz)
            sl_candidates.append({"action": "greet", "entity": a["entity"], "label": a["label"], "distance": round(dist, 2)})
        for o in sl_ctx["objects"]:
            if o["entity"] in seen_ids:
                continue
            seen_ids.add(o["entity"])
            opos = o["pos"]
            dz = (opos[2] - spz) if (spz is not None and len(opos) == 3) else 0.0
            dist = math.sqrt((opos[0] - spx) ** 2 + (opos[1] - spy) ** 2 + dz * dz)
            sl_candidates.append({"action": o["action"], "entity": o["entity"], "label": o["label"], "distance": round(dist, 2)})
        if sl_candidates:
            candidates = sl_candidates
        parts = []
        if sl_ctx["regionName"]:
            parts.append(f"区域 {sl_ctx['regionName']}")
        if sl_ctx["position"]:
            p3 = sl_ctx["position"]
            parts.append(f"坐标 ({p3[0]:.1f}, {p3[1]:.1f}, {p3[2] if len(p3) > 2 else 0:.1f})")
        if sl_ctx["moneyBalance"] is not None:
            parts.append(f"余额 L${sl_ctx['moneyBalance']}")
        region_summary = " · ".join(parts)
    candidates.sort(key=lambda c: (0 if preferred and c["action"] == preferred else 1, c["distance"], c["action"], c["entity"]))
    suggestions = []
    for rank, c in enumerate(candidates[:limit], start=1):
        reason = (f"匹配意图「{_clip(intent, 20)}」且距离 {c['distance']:.1f} m" if preferred and c["action"] == preferred
                  else f"距离 {c['distance']:.1f} m 的可交互点")
        suggestions.append({
            "rank": rank, "action": c["action"], "actionLabel": ACTION_LABELS[c["action"]],
            "entity": c["entity"], "label": c["label"], **({"seatId": c["seatId"]} if "seatId" in c else {}),
            "distance": c["distance"], "reason": reason,
            "executed": False, "hint": "副驾只给建议，不执行；需要你自己点击/按键确认",
        })
    if suggestions:
        top = suggestions[0]
        text = f"推荐：{top['label']}（{top['actionLabel']}，{top['distance']:.1f} m）"
        if len(suggestions) > 1:
            text += f"，其次 {suggestions[1]['label']}（{suggestions[1]['distance']:.1f} m）"
        text += "。"
    else:
        text = "当前位置附近没有可推荐的交互点。"
    out_res = {
        "kind": "interaction_recommend", "intent": _clip(intent, 60) if intent else "",
        "preferredAction": preferred or "", "suggestions": suggestions, "summaryText": text,
        "source": source,
    }
    if region_summary:
        out_res["regionSummary"] = region_summary
    return out_res
