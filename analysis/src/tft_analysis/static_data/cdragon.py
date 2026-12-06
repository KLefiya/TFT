"""从 CommunityDragon 获取版本静态数据：弈子、羁绊、装备、海克斯。

为什么用 CommunityDragon 而不是 Riot 官方 Data Dragon：
Riot 官方的 TFT 静态数据更新慢、字段少（比如没有羁绊的激活层数）；
CommunityDragon 直接从游戏客户端解包，每个补丁都会更新，社区工具（MetaTFT 等）普遍用它。
代价是它是非官方的，格式偶尔会变，所以这里只取最少的字段，并把解析写成独立的纯函数，
格式变了只需要改这一个文件。

原始文件结构（简化）：
{
  "items":   [{"apiName": "TFT_Item_BFSword", "name": "B.F. Sword", "composition": [], ...}, ...],
  "setData": [{"number": 16, "mutator": "TFTSet16", "name": "...",
               "champions": [{"apiName", "name", "cost", "traits": [...]}],
               "traits":    [{"apiName", "name", "effects": [{"minUnits": 2}, ...]}],
               "augments":  ["TFT_Augment_xxx", ...]}, ...]
}
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

CDRAGON_URL = "https://raw.communitydragon.org/{version}/cdragon/tft/{locale}.json"


def pick_set(raw: dict, set_number: int | None = None) -> dict:
    """选出要用的赛季：默认取编号最大的标准赛季（mutator 形如 TFTSet16，排除 PVE/活动模式）。"""
    candidates = [s for s in raw.get("setData", []) if s.get("mutator") == f"TFTSet{s.get('number')}"]
    if set_number is not None:
        candidates = [s for s in candidates if s.get("number") == set_number]
    if not candidates:
        raise ValueError("静态数据里找不到匹配的赛季")
    return max(candidates, key=lambda s: s["number"])


def normalize(raw: dict, set_number: int | None = None) -> dict:
    """把 CommunityDragon 原始数据转成本项目用的精简格式。"""
    s = pick_set(raw, set_number)
    items_by_api = {i["apiName"]: i for i in raw.get("items", []) if i.get("apiName")}

    champions = [
        {
            "api_name": c["apiName"],
            "name": c.get("name"),
            "cost": c.get("cost"),
            "traits": c.get("traits", []),
        }
        for c in s.get("champions", [])
        # 召唤物、训练假人等没有羁绊或费用不在 1–5 之间，排除掉
        if c.get("traits") and 1 <= (c.get("cost") or 0) <= 5
    ]
    traits = [
        {
            "api_name": t["apiName"],
            "name": t.get("name"),
            "breakpoints": [e.get("minUnits") for e in t.get("effects", []) if e.get("minUnits")],
        }
        for t in s.get("traits", [])
    ]
    augment_ids = s.get("augments") or [k for k in items_by_api if "Augment" in k]
    augments = [
        {
            "api_name": a,
            "name": items_by_api.get(a, {}).get("name"),
            "desc": items_by_api.get(a, {}).get("desc"),
        }
        for a in augment_ids
    ]
    items = [
        {"api_name": i["apiName"], "name": i.get("name"), "composition": i.get("composition", [])}
        for i in items_by_api.values()
        if i["apiName"].startswith("TFT_Item_")
    ]
    return {
        "set_number": s["number"],
        "set_name": s.get("name"),
        "champions": champions,
        "traits": traits,
        "items": items,
        "augments": augments,
    }


def download(out_dir: Path, *, version: str = "latest", locale: str = "en_us") -> Path:
    url = CDRAGON_URL.format(version=version, locale=locale)
    resp = httpx.get(url, timeout=60.0, follow_redirects=True)
    resp.raise_for_status()
    data = normalize(resp.json())
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"set{data['set_number']}_{locale}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path
