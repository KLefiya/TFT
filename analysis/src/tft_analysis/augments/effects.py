"""海克斯效果标签的数据结构。

这个结构同时是 LLM 结构化输出的 Schema：LLM 必须按它返回 JSON，pydantic 负责校验。
效果种类刻意保持很少，每一种都要能用对局数据定价；定不了价的统一归为 combat_stat / other，
由人工覆盖表兜底。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

EffectKind = Literal[
    "trait_bonus",  # 某羁绊 +N（纹章、+1 羁绊层数）；target = 羁绊 API 名
    "completed_item",  # 直接给 N 件成装
    "item_component",  # 给 N 个散件
    "special_item",  # 神器 / 光明装备 / 辅助装等特殊装备 N 件
    "gold_now",  # 立刻获得 N 金币
    "gold_over_time",  # 每回合获得 N 金币（持续若干回合）
    "xp_now",  # 立刻获得 N 经验
    "xp_over_time",  # 每回合获得 N 经验（持续若干回合）
    "free_rerolls",  # N 次免费刷新
    "unit_grant",  # 获得 N 个弈子；target = 费用（"1"~"5"）
    "combat_stat",  # 纯战斗属性加成（攻击力、护甲、法强……），对局数据无法直接定价
    "other",  # 其他（规则改变、条件触发等）
]


class Effect(BaseModel):
    kind: EffectKind
    amount: float = Field(description="数量：件数、金币数、经验值、羁绊层数、刷新次数或弈子个数")
    target: str | None = Field(
        default=None, description="trait_bonus 填羁绊 API 名；unit_grant 填费用；其他可为空"
    )
    rounds: int | None = Field(
        default=None, description="gold_over_time / xp_over_time 持续的回合数，未知则为空"
    )
    delay_rounds: int | None = Field(
        default=None,
        description="拿到海克斯后要再过几个回合效果才到手（比如几回合后孵化、到某等级才给）；立刻生效为空",
    )
    note: str = Field(default="", description="一句话说明，便于人工核对")


class AugmentTags(BaseModel):
    api_name: str
    effects: list[Effect]
    confidence: float = Field(ge=0, le=1, description="对标签完整性的把握，效果复杂时给低分")


class AugmentTagBatch(BaseModel):
    """LLM 一次返回一批海克斯的标签。"""

    augments: list[AugmentTags]
