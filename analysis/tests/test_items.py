"""装备统计与装备规划测试。"""

import random

from test_augments import COMPS, MAGE

from tft_analysis.analytics.comps import Board
from tft_analysis.analytics.items import item_stats, recipes_from_static, stats_from_json, stats_to_json
from tft_analysis.ranking.comp_ranker import CompScore
from tft_analysis.ranking.item_planner import plan_items
from tft_analysis.state.events import UnitPiece
from tft_analysis.state.game_state import GameState

RECIPES = {
    "IE": ("TFT_Item_BFSword", "TFT_Item_SparringGloves"),
    "BT": ("TFT_Item_BFSword", "TFT_Item_NegatronCloak"),
    "Warmog": ("TFT_Item_GiantsBelt", "TFT_Item_GiantsBelt"),
}


def _boards(n: int = 400, seed: int = 3) -> list[Board]:
    """法师阵容：M1 带 IE 平均好 1.5 名，带 BT 没有影响；M2 偶尔带 Warmog。"""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        m1 = rng.choice([["IE"], ["BT"], ["IE", "BT"], []])
        score = 4.5 - 1.5 * ("IE" in m1) + rng.gauss(0, 1)
        units = [(u, 2, 0, []) for u in MAGE]
        units[0] = ("M1", 2, 0, m1 + ["TFT_Item_BFSword"] * (i % 2))  # 偶尔挂一件散件，不应被推荐
        units[1] = ("M2", 2, 0, ["Warmog"] if i % 3 == 0 else [])
        out.append(Board(f"m{i}", "p", max(1, min(8, round(score))), 8, units, {}, {}))
    return out


def test_item_stats_find_best_in_slot():
    stats = item_stats(_boards(), COMPS)
    m1 = next(c for c in stats[0] if c.character_id == "M1")
    by_item = {s.item: s for s in m1.items}
    assert "TFT_Item_BFSword" not in by_item
    # 带 IE 的一半棋盘比阵容平均好约 0.75 名（阵容平均里本身也含一半 IE）
    assert by_item["IE"].delta < -0.5 < by_item["BT"].delta
    assert stats_from_json(stats_to_json(stats)) == stats


def test_core_unit_missing_from_all_boards():
    boards = [b for b in _boards(60)]
    for b in boards:  # M6 从没出场：不应除以 0
        b.units[:] = [u for u in b.units if u[0] != "M6"]
    stats = item_stats(boards, COMPS)
    assert "M6" not in {c.character_id for c in stats[0]}


def test_plan_prefers_best_item_and_respects_components():
    stats = item_stats(_boards(), COMPS)
    comps = [CompScore(0, "法师", 3.0, 0.8, 0)]
    state = GameState(
        board=(UnitPiece(character_id="M1"), UnitPiece(character_id="M2")),
        item_bench=("TFT_Item_BFSword", "TFT_Item_SparringGloves", "TFT_Item_NegatronCloak"),
    )
    plan = plan_items(state, comps, stats, RECIPES)
    # 只有一把大剑：只能合 IE 或 BT 其中一件，应该选 IE 给 M1
    assert [(a.item, a.character_id) for a in plan.actions] == [("IE", "M1")]
    assert plan.actions[0].components == RECIPES["IE"]
    assert plan.targets["M1"][0] in {"IE", "BT"}


def test_plan_uses_completed_items_on_bench():
    stats = item_stats(_boards(), COMPS)
    state = GameState(board=(UnitPiece(character_id="M1"),), item_bench=("IE",))
    plan = plan_items(state, [CompScore(0, "法师", 3.0, 0.8, 0)], stats, RECIPES)
    assert [(a.item, a.components) for a in plan.actions] == [("IE", ())]
    assert plan_items(state, [], stats, RECIPES).actions == []


def test_recipes_from_static():
    static = {
        "items": [
            {"api_name": "IE", "composition": ["TFT_Item_SparringGloves", "TFT_Item_BFSword"]},
            {"api_name": "TFT_Item_BFSword", "composition": []},
        ]
    }
    assert recipes_from_static(static) == {"IE": ("TFT_Item_BFSword", "TFT_Item_SparringGloves")}


def test_translate_recipes_by_item_name():
    from tft_analysis.analytics.items import translate_recipes

    old = {
        "items": [
            {"api_name": "TFT_Item_BFSword", "name": "B.F. Sword", "composition": []},
            {"api_name": "TFT_Item_NegatronCloak", "name": "Negatron Cloak", "composition": []},
            {
                "api_name": "TFT_Item_Bloodthirster",
                "name": "Bloodthirster",
                "composition": ["TFT_Item_BFSword", "TFT_Item_NegatronCloak"],
            },
            {
                "api_name": "TFT_Item_Removed",
                "name": "Removed Item",
                "composition": ["TFT_Item_BFSword", "TFT_Item_BFSword"],
            },
        ]
    }
    new = {
        "items": [
            {"api_name": "DA_Component_BFSword", "name": "B.F. Sword", "composition": []},
            {"api_name": "DA_Component_NegatronCloak", "name": "Negatron Cloak", "composition": []},
            {"api_name": "DA_Bloodthirster", "name": "Bloodthirster", "composition": []},
        ]
    }
    assert translate_recipes(old, new) == {
        "DA_Bloodthirster": ("DA_Component_BFSword", "DA_Component_NegatronCloak")
    }  # 新赛季没有的装备丢掉
