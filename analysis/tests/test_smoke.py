"""端到端自检：合成知识库 + 演示对局，面板每一栏都应该有内容。"""

from synthetic import make_warehouse
from test_augments import _tags

from tft_analysis.analytics.knowledge import build_knowledge
from tft_analysis.augments.effects import Effect
from tft_analysis.augments.valuation import EffectValues
from tft_analysis.service.smoke import demo_events, run_smoke


def test_smoke_on_synthetic_knowledge():
    k = build_knowledge(make_warehouse())
    k.augment_catalog = [
        {"api_name": f"TFTX_Aug{t}{i}", "name": f"Aug {t}{i}", "tier": t} for t in (2, 3) for i in range(4)
    ]
    k.augment_tags = {
        a["api_name"]: _tags(a["api_name"], Effect(kind="completed_item", amount=1 + i % 3))
        for i, a in enumerate(k.augment_catalog)
    }
    k.effect_values = EffectValues(per_item_global=-0.3)
    events = demo_events(k)
    assert sum(e["type"] == "augment_options_shown" for e in events) == 3
    rep = run_smoke(k, events)
    assert "推荐阵容" in rep.sections and rep.sections["推荐阵容"]
    assert any(s.startswith("海克斯三选一") for s in rep.sections)
    # 合成知识库没有配方，装备一栏可能为空；其余都不该有问题
    assert [p for p in rep.problems if "装备" not in p] == [], rep.problems
