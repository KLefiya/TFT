"""推荐理由测试：数字校验、模板句、LLM 重试与兜底、服务端异步推送。"""

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from test_augments import COMPS, _tags

from tft_analysis.analytics.knowledge import Knowledge
from tft_analysis.augments.effects import Effect
from tft_analysis.augments.ranker import AugmentScore
from tft_analysis.augments.valuation import EffectValues
from tft_analysis.explain import templates
from tft_analysis.explain.evidence import augment_options_evidence
from tft_analysis.explain.explainer import Explainer
from tft_analysis.explain.validator import invented_numbers
from tft_analysis.ranking.comp_ranker import CompScore
from tft_analysis.ranking.pool import ShopRules
from tft_analysis.service.app import create_app


def _evidence() -> dict:
    options = [
        AugmentScore(
            "Items_II",
            "装备包",
            -0.42,
            False,
            [{"kind": "completed_item", "target": None, "amount": 1, "value": -0.42}],
        ),
        AugmentScore("Stats_I", "属性", 0.0, True, [{"kind": "combat_stat", "target": "AD", "value": 0.0}]),
    ]
    comps = [CompScore(0, "9 法", 3.0, 0.8, 20), CompScore(1, "坦克", 5.0, 0.0, 80)]
    return augment_options_evidence(options, comps)


def test_validator_accepts_evidence_numbers_and_rejects_invented():
    ev = _evidence()
    assert invented_numbers("选装备包，预计名次提前 0.42 名（约 0.4 名），按 9 法估算", ev) == []
    assert invented_numbers("选装备包，胜率提升 12%", ev) == ["12"]


def test_template_uses_only_evidence_numbers():
    ev = _evidence()
    text = templates.render(ev)
    assert "装备包" in text and "0.42" in text
    assert invented_numbers(text, ev) == []


class FakeAsyncClient:
    """依次返回预设的回复；元素是异常时抛出它。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.messages = self

    async def create(self, **kw):
        self.calls.append(kw)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=r)])


def test_explainer_retries_then_succeeds():
    client = FakeAsyncClient(["选装备包，名次提前 1.5 名", "选装备包，名次提前 0.42 名"])
    exp = asyncio.run(Explainer(client).explain(_evidence()))
    assert exp.source == "llm" and exp.text.endswith("0.42 名") and exp.rejected == ["1.5"]
    # 第二次请求带上了「这些数字不在证据里」的反馈
    assert "1.5" in client.calls[1]["messages"][-1]["content"]


def test_explainer_falls_back_to_template():
    ev = _evidence()
    always_bad = asyncio.run(Explainer(FakeAsyncClient(["提前 9.9 名", "提前 8.8 名"])).explain(ev))
    assert always_bad.source == "template" and always_bad.text == templates.render(ev)
    broken = asyncio.run(Explainer(FakeAsyncClient([RuntimeError("no credentials")])).explain(ev))
    assert broken.source == "template"
    assert asyncio.run(Explainer(None).explain(ev)).source == "template"


def test_service_sends_template_then_llm_explanation():
    v = EffectValues(per_item_global=-0.3)
    knowledge = Knowledge(
        comps=COMPS,
        rules=ShopRules(units_per_cost={2: 6}),
        effect_values=v,
        augment_catalog=[{"api_name": "Items_II", "name": "装备包"}, {"api_name": "Gold_I", "name": "金币"}],
        augment_tags={
            "Items_II": _tags("Items_II", Effect(kind="completed_item", amount=1)),
            "Gold_I": _tags("Gold_I", Effect(kind="gold_now", amount=1)),
        },
    )
    client = FakeAsyncClient(["选装备包，预计名次提前 0.3 名。"] * 2)
    app = create_app(knowledge=knowledge, explainer=Explainer(client))
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_text('{"type": "augment_options_shown", "options": ["Gold_I", "Items_II"]}')
        update = ws.receive_json()
        assert update["type"] == "update"
        assert update["recommendations"]["augment_options"][0]["api_name"] == "Items_II"
        assert update["recommendations"]["augment_explanation"]["source"] == "template"
        pushed = ws.receive_json()
        assert pushed == {
            "type": "explanation",
            "state_version": update["state"]["version"],
            "target": "augment_options",
            "text": "选装备包，预计名次提前 0.3 名。",
        }


def test_validator_rejects_chinese_numerals():
    ev = _evidence()
    assert invented_numbers("推荐装备包，胜率提高百分之二十。", ev) == ["百", "二十"]
    assert invented_numbers("推荐装备包，多一件成装，十分划算。", ev) == []


def test_stale_evidence_not_explained_after_pick():
    from tft_analysis.service.app import GameSession

    s = GameSession(explainer=Explainer(FakeAsyncClient([])))
    s.pending_evidence = (3, _evidence())  # 由版本 3 的棋盘更新产生，那次没有触发 LLM
    s.schedule_explanation(5)  # 版本 5 是选完海克斯：不应再解释旧选项
    assert not s.background and s.pending_evidence is None
