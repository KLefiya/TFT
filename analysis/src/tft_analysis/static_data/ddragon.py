"""从 Riot 官方 Data Dragon 获取版本静态数据（CommunityDragon 还没更新新赛季时的备用来源）。

为什么需要第二个来源：CommunityDragon 是社区从客户端解包的，新赛季上线后要过一阵才更新；
Data Dragon 是 Riot 官方的，跟着补丁发布。2026-12 的实际情况：CommunityDragon 只有 Set 18，
Data Dragon 已经有 Set 19，而且 ID 和对局数据一致（DA_19_Ahri、DA_Alistar19）。

Data Dragon 的字段比 CommunityDragon 少：
- 弈子有费用，没有羁绊列表；羁绊只有名字，没有激活档位；装备没有合成配方。
- 海克斯有完整描述——这正是打标签需要的。
所以这里输出和 cdragon.normalize 一样的格式，缺的字段留空；下游只用得到的部分。

文件：https://ddragon.leagueoflegends.com/cdn/<版本>/data/<语言>/tft-{champion,trait,augments,item}.json
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import httpx

BASE = "https://ddragon.leagueoflegends.com"
FILES = ("champion", "trait", "augments", "item")


def _entries(raw: dict) -> list[dict]:
    return list((raw.get("data") or {}).values())


def guess_set_number(champions: list[dict]) -> int | None:
    """ID 里没有统一的赛季前缀（DA_19_Ahri、DA_Alistar19），取出现最多的两位数。"""
    nums = Counter(int(m) for c in champions for m in re.findall(r"(?<!\d)(\d{2})(?!\d)", c["id"]))
    return nums.most_common(1)[0][0] if nums else None


def normalize(raw: dict[str, dict]) -> dict:
    """raw：{"champion": ..., "trait": ..., "augments": ..., "item": ...}，各是 Data Dragon 的原始 JSON。"""
    champs = _entries(raw["champion"])
    return {
        "source": "ddragon",
        "set_number": guess_set_number(champs),
        "set_name": None,
        "champions": [
            {"api_name": c["id"], "name": c.get("name"), "cost": c.get("cost"), "traits": []}
            for c in champs
            if (c.get("cost") or 0) >= 1  # 7 费的特殊单位（大龙等）对局里会出现，要保留；排除 0 费召唤物
        ],
        "traits": [
            {"api_name": t["id"], "name": t.get("name"), "breakpoints": []} for t in _entries(raw["trait"])
        ],
        "augments": [
            {"api_name": a["id"], "name": a.get("name"), "desc": a.get("description")}
            for a in _entries(raw["augments"])
            if a.get("description")
        ],
        "items": [
            {"api_name": i["id"], "name": i.get("name"), "composition": []} for i in _entries(raw["item"])
        ],
    }


def download(out_dir: Path, *, locale: str = "en_US", client: httpx.Client | None = None) -> Path:
    http = client or httpx.Client(timeout=60.0, follow_redirects=True)
    version = http.get(f"{BASE}/api/versions.json").raise_for_status().json()[0]
    raw = {
        name: http.get(f"{BASE}/cdn/{version}/data/{locale}/tft-{name}.json").raise_for_status().json()
        for name in FILES
    }
    data = normalize(raw) | {"version": version}
    out_dir.mkdir(parents=True, exist_ok=True)
    path = (
        out_dir / f"set{data['set_number']}_{locale.lower()}.json"
    )  # 和 CommunityDragon 同名规则，流水线按时间取最新
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path
