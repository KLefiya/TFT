"""Reducer：(旧状态, 事件) -> (新状态, 变化集)。

纯函数：不读时间、不读网络、不改入参，只根据输入算输出。所以单元测试就是「给事件，断言状态」。

「变化集」是下游增量计算的关键：Workflow 根据它决定哪些模块要重算。
例如只有金币变了，就不必重新做阵容召回；海克斯选项出现了，才触发海克斯排序。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .events import (
    AugmentOptionsShown,
    AugmentPicked,
    BoardUpdated,
    Event,
    GoldChanged,
    HealthChanged,
    ItemBenchUpdated,
    LevelChanged,
    MatchEnded,
    MatchStarted,
    OpponentUpdated,
    RoundChanged,
    ShopUpdated,
)
from .game_state import GameState, OpponentState


@dataclass(frozen=True)
class Transition:
    state: GameState
    changes: frozenset[str]
    event: Event


def _updates_for(state: GameState, event: Event) -> dict[str, Any]:
    match event:
        case MatchStarted():
            # 新的一局：除 version 外全部重置。version 继续递增，保证全局单调。
            fresh = GameState(in_match=True, match_id=event.match_id)
            return {k: getattr(fresh, k) for k in GameState.model_fields if k != "version"}
        case RoundChanged():
            upd: dict[str, Any] = {"stage": event.stage, "round": event.round, "round_type": event.round_type}
            # 进入新回合时，上一回合没选的海克斯选项作废
            if (event.stage, event.round) != (state.stage, state.round):
                upd["augment_options"] = ()
            return upd
        case GoldChanged():
            return {"gold": event.gold}
        case LevelChanged():
            return {"level": event.level, "xp": event.xp}
        case HealthChanged():
            return {"hp": event.hp}
        case ShopUpdated():
            return {"shop": event.slots}
        case BoardUpdated():
            return {"board": event.board, "bench": event.bench}
        case ItemBenchUpdated():
            return {"item_bench": event.items}
        case AugmentOptionsShown():
            return {"augment_options": event.options}
        case AugmentPicked():
            if event.augment in state.augments:  # 重复事件（客户端重发）幂等处理
                return {"augment_options": ()}
            return {"augments": state.augments + (event.augment,), "augment_options": ()}
        case OpponentUpdated():
            others = [o for o in state.opponents if o.name != event.name]
            prev = next((o for o in state.opponents if o.name == event.name), OpponentState(name=event.name))
            new = prev.model_copy(
                update={
                    "hp": event.hp if event.hp is not None else prev.hp,
                    "board": event.board if event.board is not None else prev.board,
                }
            )
            return {"opponents": tuple(sorted([*others, new], key=lambda o: o.name))}
        case MatchEnded():
            return {"in_match": False, "placement": event.placement}
    raise TypeError(f"未处理的事件类型：{type(event).__name__}")  # 新增事件忘了写分支时立刻发现


def reduce(state: GameState, event: Event) -> Transition:
    updates = _updates_for(state, event)
    changes = frozenset(k for k, v in updates.items() if getattr(state, k) != v)
    if not changes:
        return Transition(state, changes, event)  # 什么都没变：返回同一个对象，下游可直接跳过
    new_state = state.model_copy(update={**updates, "version": state.version + 1})
    return Transition(new_state, changes, event)
