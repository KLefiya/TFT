"""海克斯效果建模测试：合成数据里埋入「装备、等级、羁绊」对名次的真实影响，检查能否估回来。"""

import random

from tft_analysis.analytics.comps import Archetype, Board, CoreUnit
from tft_analysis.augments.effects import AugmentTagBatch, AugmentTags, Effect
from tft_analysis.augments.ranker import augment_tier, comp_weights, prerank, rank_options, score_augment
from tft_analysis.augments.tagger import load_tags, tag_augments
from tft_analysis.augments.valuation import EffectValues, estimate_values
from tft_analysis.ranking.comp_ranker import CompScore

MAGE = ["M1", "M2", "M3", "M4", "M5", "M6"]
TANK = ["T1", "T2", "T3", "T4", "T5", "T6"]


def _comp(cid: int, units: list[str], trait: str) -> Archetype:
    return Archetype(
        comp_id=cid,
        name=trait,
        n=500,
        play_rate=0.5,
        avg_placement=4.5,
        shrunk_avg_placement=4.5,
        ci95=(4.0, 5.0),
        top4_rate=0.5,
        win_rate=0.1,
        avg_level=8,
        main_traits=[trait],
        flex_units=[],
        core_units=[CoreUnit(u, 1.0, 2, 1) for u in units],
    )


def synthetic_boards(n: int = 3000, seed: int = 1) -> list[Board]:
    """名次 = 基线 − 0.4×装备数 − 0.5×等级 − (法师阵容才有) 0.8×法师羁绊档位 + 噪声。"""
    rng = random.Random(seed)
    boards = []
    for i in range(n):
        is_mage = i % 2 == 0
        units = MAGE if is_mage else TANK
        items = rng.randint(2, 8)
        level = rng.randint(7, 9)
        mage_tier = rng.randint(1, 3) if is_mage else 0
        tank_tier = rng.randint(1, 3) if not is_mage else 0
        score = 12 - 0.4 * items - 0.5 * level - 0.8 * mage_tier + rng.gauss(0, 1)
        placement = max(1, min(8, round(score)))
        unit_items = [["X"] * (items // 6 + (1 if k < items % 6 else 0)) for k in range(6)]
        boards.append(
            Board(
                f"m{i}",
                "p",
                placement,
                level,
                [(u, 2, 0, it) for u, it in zip(units, unit_items, strict=True)],
                {},
                {"Mage": mage_tier} if is_mage else {"Tank": tank_tier},
            )
        )
    return boards


COMPS = [_comp(0, MAGE, "Mage"), _comp(1, TANK, "Tank")]


def test_valuation_recovers_planted_effects():
    v = estimate_values(synthetic_boards(), COMPS)
    assert -0.5 < v.per_item_global < -0.25  # 埋入 −0.4（四舍五入名次会让斜率略变小）
    assert -0.6 < v.per_level < -0.3  # 埋入 −0.5
    assert v.trait_value("Mage", 0) < -0.5  # 法师阵容里法师羁绊很值钱
    assert v.trait_value("Tank", 1) > -0.15  # 坦克羁绊对名次没有影响
    assert v.samples["assigned"] == 3000
    assert EffectValues.from_dict(v.to_dict()) == v


def _tags(api: str, *effects: Effect) -> AugmentTags:
    return AugmentTags(api_name=api, effects=list(effects), confidence=0.9)


def test_augment_value_depends_on_comp():
    v = estimate_values(synthetic_boards(), COMPS)
    crest = _tags("MageCrest_II", Effect(kind="trait_bonus", amount=1, target="Mage"))
    items = _tags("ItemPack_II", Effect(kind="completed_item", amount=1))
    mage_heavy = comp_weights([CompScore(0, "m", 3.0, 0.8, 0), CompScore(1, "t", 5.0, 0.0, 0)])
    tank_heavy = comp_weights([CompScore(0, "m", 5.0, 0.0, 0), CompScore(1, "t", 3.0, 0.8, 0)])
    # 走法师时，法师纹章比一件装备更好；走坦克时反过来
    assert (
        score_augment(crest, mage_heavy, v).delta_placement
        < score_augment(items, mage_heavy, v).delta_placement
    )
    assert (
        score_augment(crest, tank_heavy, v).delta_placement
        > score_augment(items, tank_heavy, v).delta_placement
    )


def test_overrides_and_unmodeled():
    v = EffectValues(per_item_global=-0.3)
    stat = _tags("Stats_I", Effect(kind="combat_stat", amount=10, target="AD"))
    assert score_augment(stat, [], v).unmodeled
    fixed = score_augment(stat, [], v, overrides={"Stats_I": {"delta": -0.2, "reason": "社区梯度表 A"}})
    assert fixed.delta_placement == -0.2 and not fixed.unmodeled
    # 3 选 1：未知海克斯排最后
    ranked = rank_options(
        ["Unknown", "Stats_I", "Items_II"],
        {"Stats_I": stat, "Items_II": _tags("Items_II", Effect(kind="completed_item", amount=2))},
        [],
        v,
    )
    assert [r.api_name for r in ranked][0] == "Items_II" and ranked[-1].api_name in {"Unknown", "Stats_I"}


def test_prerank_columns_by_tier():
    v = EffectValues(per_item_global=-0.3, per_level=-0.5)
    tags = {
        "A_I": _tags("A_I", Effect(kind="gold_now", amount=10)),
        "B_II": _tags("B_II", Effect(kind="completed_item", amount=1)),
        "C_III": _tags("C_III", Effect(kind="completed_item", amount=3)),
    }
    cols = prerank([{"api_name": k} for k in tags], tags, [], v)
    assert set(cols) == {"silver", "gold", "prismatic"}
    assert augment_tier("TFT_Augment_Foo_II") == 2 and augment_tier("TFT_Augment_Bar") is None


class FakeClient:
    """假的 Anthropic 客户端：记录请求，返回固定标签。"""

    def __init__(self):
        self.calls = 0
        self.messages = self

    def parse(self, **kw):
        self.calls += 1
        assert kw["model"] == "claude-opus-5-5" and kw["output_format"] is AugmentTagBatch

        class R:
            stop_reason = "end_turn"
            parsed_output = AugmentTagBatch(
                augments=[
                    _tags("A", Effect(kind="gold_now", amount=10)),
                    _tags("Hallucinated", Effect(kind="gold_now", amount=99)),  # 没问过的，必须丢弃
                ]
            )

        return R()


def test_tagger_caches_and_filters(tmp_path):
    catalog = [{"api_name": "A", "name": "A", "desc": "Gain 10 gold."}]
    client = FakeClient()
    tags = tag_augments(catalog, tmp_path / "t.json", client=client)
    assert set(tags) == {"A"} and client.calls == 1
    tag_augments(catalog, tmp_path / "t.json", client=client)  # 第二次全部命中缓存
    assert client.calls == 1 and set(load_tags(tmp_path / "t.json")) == {"A"}


def test_trait_display_names_normalized_to_api_names():
    from tft_analysis.augments.tagger import normalize_traits

    t = _tags("Crest_II", Effect(kind="trait_bonus", amount=1, target="Sorcerer"))
    out = normalize_traits(t, [{"api_name": "TFT19_Sorcerer", "name": "Sorcerer"}])
    assert out.effects[0].target == "TFT19_Sorcerer"


def test_components_count_as_half_items():
    boards = synthetic_boards(400)
    for b in boards:  # 把一半装备换成散件：估出的单件价值应该变大（同样的名次差由更少的「成装当量」解释）
        b.units[:] = [(u, s, r, ["TFT_Item_BFSword"] * len(it)) for u, s, r, it in b.units[:3]] + b.units[3:]
    with_components = estimate_values(boards, COMPS).per_item_global
    plain = estimate_values(synthetic_boards(400), COMPS).per_item_global
    assert with_components < plain < 0


def test_gemini_backend_parses_structured_output(tmp_path):
    import json

    import httpx

    from tft_analysis.augments.tagger import gemini_backend

    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["key"] = req.headers.get("x-goog-api-key")
        seen["url"] = str(req.url)
        body = json.loads(req.content)
        assert body["generationConfig"]["responseMimeType"] == "application/json"
        out = AugmentTagBatch(augments=[_tags("A", Effect(kind="gold_now", amount=10))]).model_dump_json()
        return httpx.Response(
            200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": out}]}}]}
        )

    backend = gemini_backend("secret", "gemini-test", transport=httpx.MockTransport(handler))
    catalog = [{"api_name": "A", "name": "A", "desc": "Gain 10 gold."}]
    tags = tag_augments(catalog, tmp_path / "t.json", backend=backend)
    assert tags["A"].effects[0].amount == 10
    assert seen["key"] == "secret" and "secret" not in seen["url"]  # Key 只在请求头里
    assert "gemini-test:generateContent" in seen["url"]


def test_gemini_backend_retries_busy_then_skips():
    import httpx

    from tft_analysis.augments.tagger import RETRIES, gemini_backend

    codes = iter([503, "drop", 429])
    ok = AugmentTagBatch(augments=[_tags("A", Effect(kind="gold_now", amount=1))]).model_dump_json()

    def handler(req):
        code = next(codes, 200)
        if code == "drop":
            raise httpx.RemoteProtocolError("Server disconnected without sending a response")
        if code != 200:
            return httpx.Response(code)
        return httpx.Response(
            200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": ok}]}}]}
        )

    waits = []
    call = gemini_backend("k", transport=httpx.MockTransport(handler), backoff=1, sleep=waits.append)
    assert call("p").augments[0].api_name == "A" and waits == [1, 2, 4]

    # 一直繁忙：重试完返回 None（跳过这一批），不抛异常
    waits.clear()
    busy = gemini_backend(
        "k", transport=httpx.MockTransport(lambda r: httpx.Response(503)), sleep=waits.append
    )
    assert busy("p") is None and len(waits) == RETRIES


def test_large_gold_over_time_without_rounds_counts_once():
    from tft_analysis.augments.ranker import effect_value

    v = EffectValues(per_level=-1.0)
    per_round = effect_value(Effect(kind="gold_over_time", amount=3), None, v)
    lump = effect_value(Effect(kind="gold_over_time", amount=27), None, v)
    assert lump == effect_value(Effect(kind="gold_now", amount=27), None, v)
    assert abs(per_round) > abs(lump)  # 每回合 3 金 × 10 回合 > 一次 27 金


def test_xp_over_time_scales_with_rounds():
    from tft_analysis.augments.ranker import effect_value

    v = EffectValues(per_level=-1.0)
    once = effect_value(Effect(kind="xp_now", amount=2), None, v)
    assert effect_value(Effect(kind="xp_over_time", amount=2, rounds=5), None, v) == 5 * once


def test_delayed_reward_is_discounted_by_half_life():
    from tft_analysis.augments.ranker import effect_value

    v = EffectValues(per_level=-1.0, delay_half_life=6)
    now = effect_value(Effect(kind="gold_now", amount=40), None, v)
    later = effect_value(Effect(kind="gold_now", amount=40, delay_rounds=12), None, v)
    assert abs(later - now / 4) < 1e-12
    assert EffectValues.from_dict(v.to_dict()).delay_half_life == 6


def test_tagger_retries_failed_batches_in_later_rounds(tmp_path):
    import httpx

    catalog = [{"api_name": n, "name": n, "desc": "Gain 1 gold."} for n in ("A", "B")]
    results = iter([httpx.RemoteProtocolError("drop"), None])  # 第一轮断线，第二轮返回空，第三轮成功

    def backend(prompt):
        r = next(results, "ok")
        if isinstance(r, Exception):
            raise r
        if r is None:
            return None
        return AugmentTagBatch(augments=[_tags(n, Effect(kind="gold_now", amount=1)) for n in ("A", "B")])

    tags = tag_augments(catalog, tmp_path / "t.json", backend=backend)
    assert set(tags) == {"A", "B"}


def test_fill_overrides_borrows_same_tier_median_and_keeps_manual_rows():
    from tft_analysis.analytics.augment_check import check_augments
    from tft_analysis.augments.overrides import fill_overrides

    v = EffectValues(per_level=-3.6)  # 1 金 = −0.1 名
    tags = {
        f"G{i}": AugmentTags(api_name=f"G{i}", effects=[Effect(kind="gold_now", amount=i)], confidence=1)
        for i in (2, 4, 6)
    }
    tags["Glass"] = AugmentTags(
        api_name="Glass", effects=[Effect(kind="combat_stat", amount=1)], confidence=1
    )
    tags["Ticket"] = AugmentTags(api_name="Ticket", effects=[Effect(kind="other", amount=1)], confidence=1)
    catalog = [{"api_name": k, "name": k, "tier": 2} for k in tags]
    consensus = {"G2": 2.0, "G4": 2.2, "G6": 1.8, "Glass": 2.1, "Ticket": 5.0}
    manual = {"Ticket": {"delta": 0.5, "reason": "手写"}}
    out = fill_overrides(tags, v, catalog, consensus, manual)
    assert out["Glass"]["auto"] and abs(out["Glass"]["delta"] - (-0.4)) < 1e-9
    assert out["Ticket"] == manual["Ticket"]
    assert "G2" not in out
    table = {"a": consensus, "b": consensus}
    r = check_augments(tags, v, catalog, table, out)
    assert r["auto_filled"] == 1 and r["vs_source"]["consensus"]["n"] == 4


def test_emblem_value_without_comp_is_share_weighted_and_random_emblem_is_averaged():
    v = EffectValues(
        trait_global={"Jazz": -1.4, "Tank": -0.4, "DA_Teemo19_UniqueTrait": -3.5},
        trait_by_comp={0: {"Jazz": -1.0}, 1: {"Tank": -0.4}},
        comp_share={0: 0.2, 1: 0.8},
    )
    assert abs(v.trait_value("Jazz", None) - (-0.2)) < 1e-12  # 只有 20% 的人走 Jazz
    assert v.trait_value("Jazz", 1) == 0.0
    # 随机纹章：在 Jazz / Tank 两个能出纹章的羁绊里平均，专属羁绊不算
    assert abs(v.trait_value(None, 0) - (-0.5)) < 1e-12
    assert abs(v.trait_value(None, None) - (0.2 * -0.5 + 0.8 * -0.2)) < 1e-12


def test_fill_overrides_uses_sign_of_unpriced_part():
    from tft_analysis.augments.overrides import fill_overrides

    v = EffectValues(per_level=-3.6)  # 1 金 = −0.1 名
    tags = {
        f"G{i}": AugmentTags(api_name=f"G{i}", effects=[Effect(kind="gold_now", amount=i)], confidence=1)
        for i in (2, 4, 6)
    }
    up = [Effect(kind="gold_now", amount=1), Effect(kind="other", amount=1)]
    down = [Effect(kind="gold_now", amount=20), Effect(kind="other", amount=-1)]
    tags["Up"] = AugmentTags(api_name="Up", effects=up, confidence=1)
    tags["Down"] = AugmentTags(api_name="Down", effects=down, confidence=1)
    tags["UpStrong"] = AugmentTags(api_name="UpStrong", effects=[*down[:1], up[1]], confidence=1)
    catalog = [{"api_name": k, "name": k, "tier": 2} for k in tags]
    consensus = dict.fromkeys(tags, 2.0)
    out = fill_overrides(tags, v, catalog, consensus)
    # 好处没定价：−0.1 提到同档中位 −0.4；坏处没定价：−2.0 压到 −0.4；已经比同档好的好处型不动
    assert abs(out["Up"]["delta"] - (-0.3)) < 1e-9
    assert abs(out["Down"]["delta"] - 1.6) < 1e-9
    assert "UpStrong" not in out
