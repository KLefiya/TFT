import random
from dataclasses import replace

from test_augments import _comp

from tft_analysis.analytics.comps import Board, CoreUnit
from tft_analysis.augments.gold_value import carry_of, gold_values, star_gap
from tft_analysis.augments.valuation import EffectValues
from tft_analysis.ranking.pool import ShopRules

RULES = ShopRules(units_per_cost={1: 14, 2: 13, 3: 14, 4: 13, 5: 8})


def _boards(n: int = 600, seed: int = 0) -> list[Board]:
    """4 费主 C：二星的平均名次比一星好 2 名；等级 < 8 的人（早死）一律第 8，不该算进名次差。"""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        level = rng.choice([7, 8, 8, 9])
        star = rng.choice([1, 2])
        place = 8 if level < 8 else (rng.choice([1, 2, 3, 4]) if star == 2 else rng.choice([3, 4, 5, 6]))
        units = [("Carry", star, 4, []), ("Tank", 2, 1, [])]
        out.append(Board(f"m{i}", f"p{i}", place, level, units, {}))
    return out


def test_carry_is_highest_cost_upgraded_core_unit():
    units = [CoreUnit("Tank", 1.0, 2, 1), CoreUnit("Carry", 0.9, 2, 4)]
    comp = replace(_comp(0, ["Tank"], "t"), core_units=units)
    assert carry_of(comp).character_id == "Carry"


def test_star_gap_ignores_boards_below_comp_level():
    gap, n = star_gap(_boards(), "Carry", 2, 8)
    assert abs(gap - (-2.0)) < 0.4
    assert n < 600


def test_gold_value_is_star_gap_over_upgrade_cost_and_used_by_effect_values():
    comp = replace(_comp(0, ["Carry"], "t"), core_units=[CoreUnit("Carry", 1.0, 2, 4)])
    boards = _boards()
    g, by_comp, detail = gold_values(boards, [0] * len(boards), [comp], RULES)
    d = detail[0]
    assert 20 < d["upgrade_gold"] < 200
    assert by_comp[0] == g < 0
    assert abs(g - d["star_gap"] / d["upgrade_gold"]) < 1e-3
    v = EffectValues(per_level=-2.0, gold_global=g, gold_by_comp=by_comp)
    assert v.per_gold == g and v.gold_value(0) == g and v.gold_value(5) == g
    assert EffectValues.from_dict(v.to_dict()).gold_by_comp == by_comp
    # 没有模拟结果时退回等级回归
    assert EffectValues(per_level=-3.6).per_gold == -3.6 / 36
