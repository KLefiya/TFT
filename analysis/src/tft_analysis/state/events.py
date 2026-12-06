"""事件 Schema：Overwolf 客户端发给 Python 服务的所有消息类型。

设计取舍：用「快照式」事件，而不是「增量式」事件。
Overwolf 的 TFT 接口给的是 board_pieces、bench_pieces、store_pieces 这类「当前完整内容」，
而不是「买了一张卡」这样的动作。所以 BoardUpdated 携带整个棋盘和备战席，Reducer 直接替换。
快照式的好处是丢一条消息也能被下一条纠正，不会越积越错；坏处是消息体略大，但单机本地通信可以忽略。

每个事件都有一个 type 字段做「区分字段」（discriminator），pydantic 根据它自动选对应的类解析。
TypeScript 客户端那边的类型由 `tft export-schema` 导出的 JSON Schema 保持同步。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class _Base(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    ts: float | None = Field(default=None, description="事件发生时间（Unix 秒），回放时用于还原节奏")


class UnitPiece(BaseModel):
    """棋盘或备战席上的一个弈子。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    character_id: str = Field(description="弈子 ID，如 TFT16_Ahri，与静态数据和 Riot API 一致")
    star: int = Field(default=1, ge=1, le=4)
    items: tuple[str, ...] = ()
    position: str | None = Field(default=None, description="棋盘格坐标，备战席为 None")


class MatchStarted(_Base):
    type: Literal["match_started"] = "match_started"
    match_id: str | None = None


class RoundChanged(_Base):
    type: Literal["round_changed"] = "round_changed"
    stage: int = Field(ge=1)
    round: int = Field(ge=1)
    round_type: str | None = Field(default=None, description="PVP / PVE / carousel / augment 等")


class GoldChanged(_Base):
    type: Literal["gold_changed"] = "gold_changed"
    gold: int = Field(ge=0)


class LevelChanged(_Base):
    type: Literal["level_changed"] = "level_changed"
    level: int = Field(ge=1, le=10)
    xp: int = Field(default=0, ge=0)


class HealthChanged(_Base):
    type: Literal["health_changed"] = "health_changed"
    hp: int


class ShopUpdated(_Base):
    type: Literal["shop_updated"] = "shop_updated"
    slots: tuple[str | None, ...] = Field(description="商店 5 个格子，已买走的格子为 null")


class BoardUpdated(_Base):
    type: Literal["board_updated"] = "board_updated"
    board: tuple[UnitPiece, ...] = ()
    bench: tuple[UnitPiece, ...] = ()


class ItemBenchUpdated(_Base):
    type: Literal["item_bench_updated"] = "item_bench_updated"
    items: tuple[str, ...] = ()


class AugmentOptionsShown(_Base):
    type: Literal["augment_options_shown"] = "augment_options_shown"
    options: tuple[str, ...]
    # 海克斯选项有三条输入路径（见设计文档），下游排序引擎不关心来源，但记下来便于评估
    source: Literal["overwolf", "manual", "ocr"] = "manual"


class AugmentPicked(_Base):
    type: Literal["augment_picked"] = "augment_picked"
    augment: str


class OpponentUpdated(_Base):
    type: Literal["opponent_updated"] = "opponent_updated"
    name: str
    hp: int | None = None
    board: tuple[UnitPiece, ...] | None = None


class MatchEnded(_Base):
    type: Literal["match_ended"] = "match_ended"
    placement: int = Field(ge=1, le=8)


Event = Annotated[
    MatchStarted
    | RoundChanged
    | GoldChanged
    | LevelChanged
    | HealthChanged
    | ShopUpdated
    | BoardUpdated
    | ItemBenchUpdated
    | AugmentOptionsShown
    | AugmentPicked
    | OpponentUpdated
    | MatchEnded,
    Field(discriminator="type"),
]

EventAdapter: TypeAdapter[Event] = TypeAdapter(Event)


def parse_event(data: dict | str | bytes) -> Event:
    if isinstance(data, dict):
        return EventAdapter.validate_python(data)
    return EventAdapter.validate_json(data)
