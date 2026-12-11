"""端到端自检：用真实知识库造一局演示对局，按面板收到的顺序逐条喂给服务，检查每个模块都有输出。

为什么要有：单元测试用的是合成 ID（TFTX_*），真实知识库换了赛季以后 ID、名字、品质、配方
任何一样对不上，面板就会某一栏空着，但不会报错。这里用知识库里真实的弈子、海克斯、装备 ID
造事件，跑完列出每一栏的内容和发现的问题。生成的事件也能写成文件，用 tft send-replay 发给
正在运行的服务，在浏览器面板上看效果。
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field

from ..analytics.knowledge import Knowledge
from ..augments.ranker import UNMODELED, augment_tier
from ..state import parse_event, reduce
from .app import GameSession
from .workflow import plan_for


def demo_events(k: Knowledge, seed: int = 0) -> list[dict]:
    """一局「顺着最强阵容走」的演示对局：2-1、3-2、4-2 各一次海克斯三选一。"""
    rng = random.Random(seed)
    comp = min(k.comps, key=lambda c: c.shrunk_avg_placement)
    core = sorted(comp.core_units, key=lambda u: -u.frequency)
    others = [u.character_id for c in k.comps if c is not comp for u in c.core_units]
    components = sorted({c for r in k.item_recipes.values() for c in r})

    def board(n: int, star: int) -> list[dict]:
        units = []
        for i, u in enumerate(core[:n]):
            items = list(u.top_items[:3]) if star >= 2 and i < 2 else []
            units.append(
                {
                    "character_id": u.character_id,
                    "star": star,
                    "items": items,
                    "position": f"r{i // 7}c{i % 7}",
                }
            )
        return units

    def options(tier: int) -> list[str]:
        pool = [
            a["api_name"]
            for a in k.augment_catalog
            if (a.get("tier") or augment_tier(a["api_name"])) == tier and a["api_name"] in k.augment_tags
        ]
        return rng.sample(sorted(pool), 3) if len(pool) >= 3 else pool

    shop = lambda: [rng.choice([u.character_id for u in core[:4]] + others[:6]) for _ in range(5)]  # noqa: E731
    ev: list[dict] = [{"type": "match_started", "match_id": "SMOKE"}]
    ev += [
        {"type": "round_changed", "stage": 1, "round": 2, "round_type": "PVE"},
        {"type": "gold_changed", "gold": 4},
        {"type": "shop_updated", "slots": shop()},
        {"type": "board_updated", "board": board(2, 1), "bench": []},
        {"type": "item_bench_updated", "items": components[:2]},
    ]
    for stage, rnd, tier, level, n_units, star, gold, hp in (
        (2, 1, 2, 4, 3, 1, 12, 90),
        (3, 2, 2, 6, 5, 2, 30, 70),
        (4, 2, 3, 8, 7, 2, 20, 45),
    ):
        opts = options(tier)
        ev += [
            {"type": "round_changed", "stage": stage, "round": rnd, "round_type": "augment"},
            {"type": "level_changed", "level": level, "xp": 0},
            {"type": "gold_changed", "gold": gold},
            {"type": "health_changed", "hp": hp},
            {"type": "board_updated", "board": board(n_units, star), "bench": []},
            {"type": "shop_updated", "slots": shop()},
            {"type": "item_bench_updated", "items": components[stage : stage + 2]},
            {"type": "augment_options_shown", "options": opts, "source": "manual"},
        ]
        if opts:
            ev.append({"type": "augment_picked", "augment": opts[0]})
    ev.append({"type": "match_ended", "placement": 3})
    return ev


@dataclass
class SmokeReport:
    sections: dict[str, str] = field(default_factory=dict)  # 面板每一栏最后一次的摘要
    problems: list[str] = field(default_factory=list)


def run_smoke(k: Knowledge, events: list[dict]) -> SmokeReport:
    session = GameSession(k)
    rep = SmokeReport()
    seen_options = 0
    for raw in events:
        t = reduce(session.state, parse_event(json.dumps(raw)))
        if not t.changes:
            continue
        session.state = t.state
        recs = session.recompute(t, plan_for(t))
        if "augment_options" in recs and raw["type"] == "augment_options_shown":
            seen_options += 1
            opts = recs["augment_options"]
            rep.sections[f"海克斯三选一 {t.state.stage}-{t.state.round}"] = "；".join(
                f"{o['name'] or o['api_name']} {o['delta_placement']:+.2f}"
                + ("（未建模）" if o["unmodeled"] else "")
                for o in opts
            )
            for o in opts:
                if not o["name"] or o["name"] == o["api_name"]:
                    rep.problems.append(f"海克斯没有显示名：{o['api_name']}")
            big = [o["name"] or o["api_name"] for o in opts if abs(o["delta_placement"]) > 1.0]
            if big:
                rep.problems.append(
                    f"{t.state.stage}-{t.state.round} 单个海克斯影响超过 1 名，量级可疑：{big}"
                )
            if all(o["delta_placement"] == 0 for o in opts):
                rep.problems.append(f"{t.state.stage}-{t.state.round} 三个海克斯分数全是 0，排序没有意义")
            exp = recs.get("augment_explanation", {}).get("text")
            if not exp:
                rep.problems.append(f"{t.state.stage}-{t.state.round} 没有海克斯理由")
            else:
                rep.sections[f"海克斯理由 {t.state.stage}-{t.state.round}"] = exp
    recs = session.recommendations
    comps = recs.get("comps") or []
    rep.sections["推荐阵容"] = "；".join(
        f"{c['name']} 预计 {c['est_placement']:.2f} 名（重合 {c['overlap']:.0%}）" for c in comps[:3]
    )
    pre = recs.get("augment_preranking") or {}
    rep.sections["海克斯预排序"] = "；".join(
        f"{col} {len(v)} 个，第一 {v[0]['name'] or v[0]['api_name']}" for col, v in pre.items() if v
    )
    items = recs.get("items") or {}
    rep.sections["装备"] = json.dumps(items, ensure_ascii=False)[:200]
    rep.sections["商店"] = json.dumps(recs.get("shop"), ensure_ascii=False)[:200]
    rep.sections["运营"] = json.dumps(recs.get("economy"), ensure_ascii=False)[:200]
    rep.sections["转型"] = json.dumps(recs.get("pivot"), ensure_ascii=False)[:200]
    for key, label in (
        ("comps", "推荐阵容"),
        ("augment_preranking", "海克斯预排序"),
        ("items", "装备"),
        ("shop", "商店"),
    ):
        # 装备计划对不上阵容时是 {comp_id: None, actions: [], targets: {}}，非空字典但没内容
        empty_plan = key == "items" and not (items.get("targets") or items.get("actions"))
        if not recs.get(key) or empty_plan:
            rep.problems.append(f"{label}一栏是空的")
    kinds = [{e.kind in UNMODELED for e in t.effects} for t in k.augment_tags.values()]
    full, partial = sum(ks == {False} for ks in kinds), sum(ks == {True, False} for ks in kinds)
    rest = len(kinds) - full - partial
    rep.sections["海克斯标签覆盖"] = (
        f"{len(kinds)} 个有标签：全部可定价 {full}，部分 {partial}，完全不可定价 {rest}"
    )
    if "unknown" in pre:
        rep.problems.append(f"{len(pre['unknown'])} 个海克斯品质未知（预排序里进了 unknown 列）")
    if seen_options < 3:
        rep.problems.append(
            f"只出了 {seen_options} 次海克斯三选一（应为 3 次），某个品质的海克斯可能没有标签"
        )
    return rep
