"""搜卡模拟：和公式近似对照，并检查公式处理不了的情况方向是否正确。"""

from tft_analysis.ranking.pool import ShopRules, prob_within_budget
from tft_analysis.ranking.rolldown import Target, simulate_rolldown

RULES = ShopRules(units_per_cost={1: 14, 2: 13, 3: 14, 4: 13, 5: 8})


def test_matches_formula_when_pool_barely_changes():
    # 只要 1 张 3 费卡，卡池几乎不变：模拟和二项分布公式应该接近
    sim = simulate_rolldown(RULES, 7, 30, [Target("A", 3, 1)], n=4000).p_all
    formula = prob_within_budget(RULES, 3, 7, 0, 1, 30)
    assert abs(sim - formula) < 0.05


def test_contested_and_depleted_pools_are_harder():
    base = simulate_rolldown(RULES, 8, 50, [Target("A", 4, 6)], n=3000).p_all
    contested = simulate_rolldown(RULES, 8, 50, [Target("A", 4, 6, taken=3)], n=3000).p_all
    assert contested < base
    # 10 张里别人拿走 5 张、自己要 6 张：不可能
    assert simulate_rolldown(RULES, 8, 200, [Target("A", 4, 6, taken=5)], n=200).p_all == 0


def test_free_rolls_and_kept_gold():
    t = [Target("A", 4, 3)]
    plain = simulate_rolldown(RULES, 8, 30, t, n=3000)
    with_free = simulate_rolldown(RULES, 8, 30, t, free_rolls=10, n=3000)
    assert with_free.p_all > plain.p_all
    keep = simulate_rolldown(RULES, 8, 60, t, keep_gold=50, n=500)
    assert keep.gold_left >= 50


def test_shop_draws_without_replacement():
    # 两种 4 费卡各 10 张，目标卡只剩 1 张：五个 4 费格子里出现它的概率是 5/11
    rules = ShopRules(units_per_cost={4: 2}, odds={10: (0, 0, 0, 1.0, 0)}, refresh_cost=100)
    r = simulate_rolldown(rules, 10, 4, [Target("A", 4, 1, taken=9)], free_rolls=1, n=20000)
    assert abs(r.p_all - 5 / 11) < 0.02
