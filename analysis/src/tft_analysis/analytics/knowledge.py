"""版本知识库：离线算好、实时链路开局时加载的全部数据。

目前包含：
- comps.json：阵容库（原型阵容及其统计）
- pool.json：每个费用有多少种不同的卡（用于卡池概率）

以后会加入：海克斯效果标签与估值、装备优先级表等。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..ranking.pool import ShopRules
from ..storage.db import Warehouse
from .comps import RARITY_TO_COST, Archetype, build_comp_library, latest_set, load_library, save_library


@dataclass
class Knowledge:
    comps: list[Archetype]
    rules: ShopRules

    @classmethod
    def load(cls, directory: Path) -> Knowledge:
        pool = json.loads((directory / "pool.json").read_text(encoding="utf-8"))
        rules = ShopRules(units_per_cost={int(k): v for k, v in pool["units_per_cost"].items()})
        return cls(load_library(directory / "comps.json"), rules)

    def save(self, directory: Path) -> None:
        save_library(self.comps, directory / "comps.json")
        (directory / "pool.json").write_text(
            json.dumps({"units_per_cost": self.rules.units_per_cost}, indent=1), encoding="utf-8"
        )


def units_per_cost(wh: Warehouse, set_number: int | None = None) -> dict[int, int]:
    """从对局数据里数出每个费用有多少种卡（静态数据缺失时也能用）。只数指定赛季（默认最新）。"""
    rows = wh.con.execute(
        "SELECT u.rarity, count(DISTINCT u.character_id) FROM units u JOIN matches m USING (match_id) "
        "WHERE u.rarity IS NOT NULL AND m.tft_set_number = ? GROUP BY u.rarity",
        [set_number or latest_set(wh)],
    ).fetchall()
    return {RARITY_TO_COST[r]: n for r, n in rows if r in RARITY_TO_COST}


def build_knowledge(
    wh: Warehouse, tiers: list[str] | None = None, patch: str | None = None, **kw
) -> Knowledge:
    set_number = latest_set(wh)
    comps = build_comp_library(wh, tiers, set_number, patch, **kw)
    return Knowledge(comps, ShopRules(units_per_cost=units_per_cost(wh, set_number)))
