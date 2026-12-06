"""GameState：某一时刻的完整对局状态（只描述「我」视角能看到的信息）。

frozen=True 表示不可变：任何修改都会产生一个新对象，旧对象保持原样。
这样做的理由：
- 推荐模块拿到的状态在计算过程中不会被别的协程改掉；
- 可以保留历史快照，方便调试「第 3-2 回合时状态是什么」；
- version 每次变化 +1，前端和日志可以用它判断推荐对应的是哪个状态。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from .events import UnitPiece


class OpponentState(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    hp: int | None = None
    board: tuple[UnitPiece, ...] = ()


class GameState(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: int = 0
    in_match: bool = False
    match_id: str | None = None

    stage: int | None = None
    round: int | None = None
    round_type: str | None = None

    gold: int = 0
    level: int = 1
    xp: int = 0
    hp: int = 100

    shop: tuple[str | None, ...] = ()
    board: tuple[UnitPiece, ...] = ()
    bench: tuple[UnitPiece, ...] = ()
    item_bench: tuple[str, ...] = ()

    augments: tuple[str, ...] = ()
    augment_options: tuple[str, ...] = ()

    opponents: tuple[OpponentState, ...] = ()
    placement: int | None = None

    @property
    def round_label(self) -> str | None:
        """'3-2' 这样的回合写法，和游戏内显示一致。"""
        return f"{self.stage}-{self.round}" if self.stage and self.round else None

    def owned_units(self) -> tuple[UnitPiece, ...]:
        return self.board + self.bench
