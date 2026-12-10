"""离线评估测试：在合成数据上，正式排序器应该赢过「只看强度」的基线。"""

from synthetic import make_warehouse
from test_augments import _tags

from tft_analysis.analytics.comps import load_boards
from tft_analysis.analytics.evaluate import (
    evaluate_augments_vs_reference,
    evaluate_comp_ranking,
    midgame_state,
    split_by_match,
)
from tft_analysis.analytics.knowledge import units_per_cost
from tft_analysis.augments.effects import Effect
from tft_analysis.augments.valuation import EffectValues
from tft_analysis.ranking.pool import ShopRules


def test_split_keeps_matches_together():
    boards = load_boards(make_warehouse(60))
    train, test = split_by_match(boards)
    assert train and test
    assert not {b.match_id for b in train} & {b.match_id for b in test}


def test_midgame_state_takes_cheapest_units():
    b = load_boards(make_warehouse(5))[0]
    s = midgame_state(b, k=3)
    cheapest = sorted(b.units, key=lambda u: (u[2], u[0]))[:3]
    assert [u.character_id for u in s.board] == [u[0] for u in cheapest]
    assert all(u.star == 1 for u in s.board) and s.level == 6


def test_full_ranker_beats_strength_baseline():
    wh = make_warehouse(200)
    result = evaluate_comp_ranking(load_boards(wh), ShopRules(units_per_cost=units_per_cost(wh)))
    r = result["rankers"]
    assert r["strength"]["n"] > 50
    # 合成数据有 3 个阵容、强度差别很大：只看强度永远推荐法师，命中率约 1/3
    assert r["strength"]["recall_at_1"] < 0.45
    # 默认系数下强度压倒重合度（和只看强度一样）；从验证集学到的系数明显更好
    assert r["formula_tuned"]["recall_at_1"] > r["formula_default"]["recall_at_1"] + 0.3
    assert result["setup"]["tuned_weights"]["overlap_penalty"] > 1.5
    # 合成阵容之间没有共用卡，所以「有什么玩什么」在这里是满分（真实数据不会这样）
    assert r["overlap"]["recall_at_1"] == 1.0
    # 学习型排序：只看可达性时也能学到满分；选出的 λ 兼顾可达性和名次
    assert r["learned_reach_only"]["recall_at_1"] > 0.9
    assert r["learned"]["mrr"] >= r["formula_tuned"]["mrr"]
    # 合成阵容互不共用卡，学习型排序可能每个都猜中（此时没有「没照着走」的人，名次增益为 None），
    # 所以这里只检查验证集上的 λ 扫描确实算出了名次增益
    sweep = result["setup"]["lambda_sweep_valid"]
    assert any(m["placement_gain"] is not None for m in sweep.values())


def test_augment_reference_correlation():
    v = EffectValues(per_item_global=-0.3)
    tags = {f"A{i}": _tags(f"A{i}", Effect(kind="completed_item", amount=i)) for i in range(1, 5)}
    ref = {"A4": "S", "A3": "A", "A2": "B", "A1": "C", "Missing": "S"}
    out = evaluate_augments_vs_reference(tags, v, ref)
    assert out == {"n": 4, "spearman": 1.0}
