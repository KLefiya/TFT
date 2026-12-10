"""商店买卡提示和运营节奏测试。"""

from dataclasses import replace

from test_augments import COMPS

from tft_analysis.analytics.comps import CoreUnit
from tft_analysis.ranking.comp_ranker import CompScore
from tft_analysis.ranking.economy import advise_economy, comp_style, expected_level
from tft_analysis.ranking.shop import advise_shop
from tft_analysis.state.events import UnitPiece
from tft_analysis.state.game_state import GameState

MAGE_FIRST = [CompScore(0, "法师", 3.0, 0.8, 0), CompScore(1, "坦克", 5.5, 0.1, 0)]


def test_shop_marks_core_units_of_likely_comp():
    state = GameState(shop=("M1", "T1", "X9", None, "M2"), board=(UnitPiece(character_id="M2", star=2),))
    advice = {a.character_id: a for a in advise_shop(state, MAGE_FIRST, COMPS)}
    assert advice["M1"].action == "buy" and advice["M1"].for_comp == "Mage"
    assert advice["X9"].action == "skip"
    assert advice["T1"].value < advice["M1"].value
    # M2 已经 2 星（法师阵容常见 2 星）：不再提示为阵容买
    assert advice["M2"].value == 0 and advice["M2"].action == "skip"
    assert len(advice) == 4  # 空格子跳过


def test_shop_flags_upgrade():
    state = GameState(shop=("X9",), bench=(UnitPiece(character_id="X9"), UnitPiece(character_id="X9")))
    [a] = advise_shop(state, MAGE_FIRST, COMPS)
    assert a.upgrades and a.action == "buy"
    # 已有 1 个 2 星 + 2 个 1 星（共 5 张）：再买一张合成第二个 2 星
    two_star = UnitPiece(character_id="X9", star=2)
    state = GameState(shop=("X9",), board=(two_star,), bench=state.bench)
    [a] = advise_shop(state, MAGE_FIRST, COMPS)
    assert a.upgrades and a.action == "buy"


def _reroll_comp():
    core = [CoreUnit("R1", 1.0, 3, 1), CoreUnit("R2", 1.0, 3, 2), CoreUnit("R5", 0.9, 2, 4)]
    return replace(COMPS[0], comp_id=0, core_units=core, avg_level=7.2)


def test_comp_style_from_data():
    assert comp_style(_reroll_comp()) == ("reroll", 5)
    fast = replace(COMPS[1], core_units=[CoreUnit("T5", 1.0, 2, 4)], avg_level=8.4)
    assert comp_style(fast) == ("fast", 8)
    assert expected_level(3, 2) == 6 and expected_level(2, 3) == 4 and expected_level(None, None) == 1


def test_economy_actions():
    comps = [CompScore(0, "赌狗", 3.0, 0.8, 0)]
    lib = [_reroll_comp()]
    # 低血量：直接 D
    assert advise_economy(GameState(hp=20, gold=30, level=6), comps, lib).action == "roll_down"
    # 赌狗到了 5 级、主 C 没三星、钱超过 50：慢 D
    a = advise_economy(GameState(stage=3, round=1, hp=80, gold=62, level=5), comps, lib)
    assert a.action == "roll" and a.style == "reroll" and a.interest == 5
    # 钱不到 50：存钱
    assert advise_economy(GameState(stage=3, round=1, hp=80, gold=34, level=5), comps, lib).action == "save"
    # 还没到 5 级：升级
    assert advise_economy(GameState(stage=2, round=1, hp=90, gold=10, level=4), comps, lib).action == "level"
    assert advise_economy(GameState(), [], lib) is None


def test_reroll_below_interest_saves_instead_of_leveling():
    comps = [CompScore(0, "赌狗", 3.0, 0.8, 0)]
    lib = [_reroll_comp()]
    # 3-2 标准节奏该 6 级，但赌狗阵容主 C 没三星：不升级，存钱等慢 D
    st = GameState(stage=3, round=2, level=5, gold=34, hp=80)
    assert advise_economy(st, comps, lib).action == "save"
