"""离线评估测试：在合成数据上，正式排序器应该赢过「只看强度」的基线。"""

from synthetic import make_warehouse
from test_augments import _tags

from tft_analysis.analytics.augment_check import check_augments, load_strength_table, set_number_of
from tft_analysis.analytics.comps import load_boards
from tft_analysis.analytics.evaluate import (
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


def test_augment_check_vs_tier_lists():
    v = EffectValues(per_item_global=-0.3)
    catalog = [{"api_name": f"TFT19_A{i}", "name": f"Aug {i}", "tier": 2} for i in range(1, 7)]
    tags = {
        a["api_name"]: _tags(a["api_name"], Effect(kind="completed_item", amount=i + 1))
        for i, a in enumerate(catalog)
    }
    # 源 x 和我们完全一致；源 y 只评了一部分且完全相反
    x = {f"TFT19_A{i}": s for i, s in zip(range(1, 7), [6, 5, 4, 3, 2, 1], strict=True)}
    y = {f"TFT19_A{i}": 7 - x[f"TFT19_A{i}"] for i in range(1, 6)}
    out = check_augments(tags, v, catalog, {"x": x, "y": y}, top_disagreements=2)
    assert out["vs_source"]["x"]["spearman"] == 1.0
    assert out["vs_source"]["x"]["by_rarity"]["gold"]["n"] == 6
    assert out["vs_source"]["y"]["spearman"] == -1.0
    assert out["between_sources"]["x~y"]["spearman"] == -1.0
    assert out["vs_source"]["consensus"]["n"] == 5  # 只有两个源都评过的才进共识
    assert len(out["disagreements"]) == 2


def test_strength_table_matches_real_catalog_names():
    catalog = [
        {"api_name": "TFT19_Augment_EpicRolldown", "name": "Epic Rolldown"},
        {"api_name": "TFT19_Augment_CallToChaos", "name": "Call To Chaos"},
    ]
    assert set_number_of(catalog) == 19
    assert set_number_of([{"api_name": "DA_EpicRolldown", "set": 19}]) == 19
    assert set_number_of([{"api_name": "DA_EpicRolldown"}]) == 19  # 看不出赛季时用有参考表的最新赛季
    table = load_strength_table(catalog, 19)
    assert {"metasrc", "pivottft", "seemeta"} <= set(table)
    assert table["seemeta"]["TFT19_Augment_CallToChaos"] == 2  # 网页写 "Call to Chaos"，忽略大小写对上


def test_augment_details_match_by_name():
    from tft_analysis.static_data.reference import augment_details

    static = {"set_number": 19, "augments": [{"api_name": "DA_MagicRoll", "name": "Magic Roll"}]}
    assert "Roll 3 dice" in augment_details(static)["DA_MagicRoll"]


def test_metatft_notes(tmp_path):
    import json

    from tft_analysis.static_data.metatft import augment_notes

    p = tmp_path / "m.json"
    aug = {
        "apiName": "DA_Hustler",
        "rounds": ["2-1"],
        "curveTable": {"ReplacementInterest": [[1, 0]], "RoundStartBonusGold": [[1, 3]]},
    }
    tips = {
        "x": {"owner": "DA_MagicRoll", "desc": "<b>Tactician's Cape</b>"},
        "y": {
            "owner": "DA_MagicRoll",
            "desc": 'Gain <TFTCurveTable row="Gold"/> gold',
            "curveTable": {"Gold": [[1, 5]]},
        },
    }
    augments = [aug, aug, {"apiName": "DA_MagicRoll"}]
    p.write_text(json.dumps({"augments": augments, "extras": {"augmentTooltips": tips}}))
    notes = augment_notes(p)
    assert "ReplacementInterest=0" in notes["DA_Hustler"] and "2-1" in notes["DA_Hustler"]
    assert notes["DA_MagicRoll"] == "Possible rewards: Tactician's Cape | Gain 5 gold"
