"""把一局对局的原始 JSON 展开成几张表的行。

这是纯函数：输入 dict，输出 dataclass，不碰数据库也不碰网络，所以很好写单元测试。
Riot 的 JSON 字段偶尔会缺失（老版本没有某字段、某些模式字段不同），这里一律用 .get()，
缺失就记 None，不让一局坏数据拖垮整批采集。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

_RELEASE_RE = re.compile(r"<Releases/(\d+\.\d+)>")
_VERSION_RE = re.compile(r"Version (\d+\.\d+)")


def parse_patch(game_version: str | None) -> str | None:
    """'Version 16.23.712.1 (Nov 20 2026/...) [PUBLIC] <Releases/16.23>' -> '16.23'

    Riot 现在常返回被屏蔽的 'TFT Unreal Version ?.?.?.?'，这时返回 None，
    由数据库视图 matches_with_patch 按对局时间查版本日历推断。
    """
    if not game_version:
        return None
    m = _RELEASE_RE.search(game_version) or _VERSION_RE.search(game_version)
    return m.group(1) if m else None


@dataclass
class MatchRows:
    match: dict
    participants: list[dict] = field(default_factory=list)
    units: list[dict] = field(default_factory=list)
    traits: list[dict] = field(default_factory=list)


def flatten_match(raw: dict, region: str) -> MatchRows:
    meta = raw.get("metadata", {})
    info = raw.get("info", {})
    match_id = meta["match_id"]

    ts_ms = info.get("game_datetime")
    rows = MatchRows(
        match={
            "match_id": match_id,
            "region": region,
            "game_datetime": datetime.fromtimestamp(ts_ms / 1000, tz=UTC) if ts_ms else None,
            "game_length": info.get("game_length"),
            "game_version": info.get("game_version"),
            "patch": parse_patch(info.get("game_version")),
            "queue_id": info.get("queue_id") or info.get("queueId"),
            "tft_set_number": info.get("tft_set_number"),
            "tft_set_core_name": info.get("tft_set_core_name"),
        }
    )

    for p in info.get("participants", []):
        puuid = p["puuid"]
        rows.participants.append(
            {
                "match_id": match_id,
                "puuid": puuid,
                "placement": p["placement"],
                "level": p.get("level"),
                "gold_left": p.get("gold_left"),
                "last_round": p.get("last_round"),
                "time_eliminated": p.get("time_eliminated"),
                "total_damage_to_players": p.get("total_damage_to_players"),
                "players_eliminated": p.get("players_eliminated"),
                "augments": list(p.get("augments") or []),
            }
        )
        for slot, u in enumerate(p.get("units", [])):
            rows.units.append(
                {
                    "match_id": match_id,
                    "puuid": puuid,
                    "slot": slot,
                    "character_id": u["character_id"],
                    "star": u.get("tier"),
                    "rarity": u.get("rarity"),
                    # 新版字段叫 itemNames（字符串），老版本是 items（数字 ID）
                    "items": [str(i) for i in (u.get("itemNames") or u.get("items") or [])],
                }
            )
        for t in p.get("traits", []):
            rows.traits.append(
                {
                    "match_id": match_id,
                    "puuid": puuid,
                    "name": t["name"],
                    "num_units": t.get("num_units"),
                    "style": t.get("style"),
                    "tier_current": t.get("tier_current"),
                    "tier_total": t.get("tier_total"),
                }
            )
    return rows
