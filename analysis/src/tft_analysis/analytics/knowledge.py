"""版本知识库：离线算好、实时链路开局时加载的全部数据。

data/knowledge/ 下的文件：
- comps.json              阵容库（原型阵容及其统计）
- pool.json               每个费用有多少种不同的卡（用于卡池概率）
- effect_values.json      效果定价：多一件装备 / 高一级 / 羁绊多一档值多少名次
- augment_catalog.json    当前赛季海克斯列表（来自静态数据，可选）
- augment_tags.json       LLM 打的海克斯效果标签（tft tag-augments 生成，可选）
- augment_overrides.json  人工覆盖表（手写，可选）：{"海克斯API名": {"delta": -0.3, "reason": "..."}}
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..augments.effects import AugmentTags
from ..augments.tagger import load_tags
from ..augments.valuation import EffectValues, estimate_values
from ..ranking.learned import LearnedRanker, train_learned_ranker
from ..ranking.pool import ShopRules
from ..static_data.reference import locked_unit_keys
from ..storage.db import Warehouse
from .comps import (
    RARITY_TO_COST,
    Archetype,
    cluster_boards,
    latest_set,
    load_boards,
    load_library,
    merge_similar_clusters,
    save_library,
    summarize,
)
from .items import CarrierItems, stats_from_json, stats_to_json
from .items import item_stats as compute_item_stats
from .patch_mix import PatchMix, mix_patches


@dataclass
class Knowledge:
    comps: list[Archetype]
    rules: ShopRules
    effect_values: EffectValues | None = None
    augment_catalog: list[dict] = field(default_factory=list)
    augment_tags: dict[str, AugmentTags] = field(default_factory=dict)
    augment_overrides: dict[str, dict] = field(default_factory=dict)
    item_stats: dict[int, list[CarrierItems]] = field(default_factory=dict)
    item_recipes: dict[str, tuple[str, str]] = field(default_factory=dict)  # tft static 生成
    learned: LearnedRanker | None = None  # 阶段 2 的学习型阵容排序；没有时用公式排序
    patch_mix: PatchMix | None = None  # 这次用了哪些版本的数据（只在构建时有，不保存）

    @property
    def augment_names(self) -> dict[str, str]:
        return {a["api_name"]: a.get("name") or a["api_name"] for a in self.augment_catalog}

    @classmethod
    def load(cls, directory: Path) -> Knowledge:
        def opt_json(name: str, default):
            p = directory / name
            return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

        pool = json.loads((directory / "pool.json").read_text(encoding="utf-8"))
        ev = opt_json("effect_values.json", None)
        comps = load_library(directory / "comps.json")
        values = EffectValues.from_dict(ev) if ev else None
        if values and not values.comp_share and comps:  # 旧知识库没存占比：用阵容出场率
            total = sum(c.play_rate for c in comps) or 1.0
            values.comp_share = {c.comp_id: c.play_rate / total for c in comps}
        return cls(
            comps=comps,
            rules=ShopRules(units_per_cost={int(k): v for k, v in pool["units_per_cost"].items()}),
            effect_values=values,
            augment_catalog=opt_json("augment_catalog.json", []),
            augment_tags=load_tags(directory / "augment_tags.json"),
            augment_overrides=opt_json("augment_overrides.json", {}),
            item_stats=stats_from_json(opt_json("item_stats.json", {})),
            item_recipes={k: tuple(v) for k, v in opt_json("item_recipes.json", {}).items()},
            learned=LearnedRanker.load(directory),
        )

    def save(self, directory: Path) -> None:
        """只写离线计算的产物；海克斯标签和人工覆盖表由各自的命令 / 人工维护，这里不覆盖。"""
        save_library(self.comps, directory / "comps.json")
        (directory / "pool.json").write_text(
            json.dumps({"units_per_cost": self.rules.units_per_cost}, indent=1), encoding="utf-8"
        )
        if self.effect_values:
            (directory / "effect_values.json").write_text(
                json.dumps(self.effect_values.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
            )
        if self.learned:
            self.learned.save(directory)
        else:  # 删掉旧模型，否则下次加载会用上和新阵容库对不上的模型
            for name in ("model_meta.json", "model_reach.txt", "model_outcome.txt"):
                (directory / name).unlink(missing_ok=True)
        (directory / "item_stats.json").write_text(
            json.dumps(stats_to_json(self.item_stats), indent=1), encoding="utf-8"
        )


def units_per_cost(wh: Warehouse, set_number: int | None = None) -> dict[int, int]:
    """每个费用的商店里有多少种卡：从对局数据里数（静态数据缺失时也能用），再减掉需要解锁的弈子。

    对局里出现过的弈子包括别人解锁出来的，但没解锁时它们不在卡池里，算进去会把命中概率估低。
    只数指定赛季（默认最新）。"""
    set_number = set_number or latest_set(wh)
    rows = wh.con.execute(
        "SELECT DISTINCT u.rarity, u.character_id FROM units u JOIN matches m USING (match_id) "
        "WHERE u.rarity IS NOT NULL AND m.tft_set_number = ?",
        [set_number],
    ).fetchall()
    # 只排除对局里真的出现过的解锁弈子：按名字（只留字母）是否是 ID 的子串来认，比如 jinx ⊂ dajinx
    locked = locked_unit_keys(set_number)
    counts: dict[int, int] = {}
    for rarity, cid in rows:
        if rarity not in RARITY_TO_COST:
            continue
        key = re.sub(r"[^a-z]", "", cid.lower())
        if not any(name in key for name in locked):
            counts[RARITY_TO_COST[rarity]] = counts.get(RARITY_TO_COST[rarity], 0) + 1
    return counts


def build_knowledge(
    wh: Warehouse,
    tiers: list[str] | None = None,
    patch: str | None = None,
    lam: float | str | None = "ev",
    **kw,
) -> Knowledge:
    """lam=None 表示不训练学习型排序（只用公式）；数字 = λ 组合；"ev" = 预期多赢几名。
    一般用 `tft evaluate` 在验证集上选出来的方式。"""
    set_number = latest_set(wh)
    boards = load_boards(wh, tiers, set_number, patch)
    if not boards:
        raise ValueError("库里没有对局数据，先运行 `tft collect`")
    mix = None
    if patch is None:  # 没指定版本：用最新版本，数据不够时按比例借上个版本的
        boards, mix = mix_patches(boards)
    labels = merge_similar_clusters(boards, cluster_boards(boards, **kw))
    comps = summarize(boards, labels)
    rules = ShopRules(units_per_cost=units_per_cost(wh, set_number))
    return Knowledge(
        comps=comps,
        rules=rules,
        effect_values=estimate_values(boards, comps, rules),
        item_stats=compute_item_stats(boards, comps),
        learned=train_learned_ranker(boards, comps, lam=lam) if lam is not None else None,
        patch_mix=mix,
    )
