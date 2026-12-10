"""转型提醒测试。"""

from tft_analysis.ranking.comp_ranker import CompScore
from tft_analysis.ranking.pivot import advise_pivot
from tft_analysis.state.game_state import GameState


def _c(cid, name, est, overlap):
    return CompScore(cid, name, est, overlap, expected_gold=40)


def test_pivot_when_clearly_better():
    comps = [_c(1, "坦克", 3.2, 0.4), _c(0, "法师", 4.1, 0.7)]
    p = advise_pivot(GameState(stage=3), comps)
    assert p.current == "法师" and p.target == "坦克" and p.gain == 0.9 and not p.late


def test_no_pivot_for_small_gain_or_uncommitted_or_already_on_best():
    assert advise_pivot(GameState(stage=3), [_c(1, "坦克", 3.8, 0.4), _c(0, "法师", 4.1, 0.7)]) is None
    assert advise_pivot(GameState(stage=3), [_c(1, "坦克", 3.0, 0.1), _c(0, "法师", 4.5, 0.2)]) is None
    assert advise_pivot(GameState(stage=3), [_c(0, "法师", 3.0, 0.7), _c(1, "坦克", 4.5, 0.2)]) is None


def test_late_stage_needs_bigger_gain():
    comps = [_c(1, "坦克", 3.2, 0.4), _c(0, "法师", 4.1, 0.7)]
    assert advise_pivot(GameState(stage=4), comps) is None
    comps = [_c(1, "坦克", 2.9, 0.4), _c(0, "法师", 4.1, 0.7)]
    assert advise_pivot(GameState(stage=4), comps).late


def test_pivot_hysteresis_keeps_advice_near_threshold():
    st = GameState(stage=3)
    shown = advise_pivot(st, [_c(1, "坦克", 3.59, 0.4), _c(0, "法师", 4.1, 0.7)])
    assert shown is not None
    jitter = [_c(1, "坦克", 3.61, 0.4), _c(0, "法师", 4.1, 0.7)]
    assert advise_pivot(st, jitter) is None  # 第一次出现需要过完整门槛
    assert advise_pivot(st, jitter, shown) is not None  # 已经在提醒：小幅回落不撤
    assert advise_pivot(st, [_c(1, "坦克", 3.9, 0.4), _c(0, "法师", 4.1, 0.7)], shown) is None
