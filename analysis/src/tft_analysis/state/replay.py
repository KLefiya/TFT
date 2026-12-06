"""回放：读取录制的事件文件（JSON Lines，一行一个事件），按顺序归约。

用途：开发调试、压测（不 sleep 直接灌）、复盘模式、单元测试。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path

from .events import Event, parse_event
from .game_state import GameState
from .reducer import Transition, reduce


def load_events(path: Path) -> list[Event]:
    events = []
    with path.open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                events.append(parse_event(line))
            except ValueError as exc:
                raise ValueError(f"{path}:{lineno} 事件格式错误：{exc}") from exc
    return events


def replay(events: Iterable[Event], initial: GameState | None = None) -> Iterator[Transition]:
    state = initial or GameState()
    for ev in events:
        t = reduce(state, ev)
        state = t.state
        yield t


def final_state(events: Iterable[Event]) -> GameState:
    state = GameState()
    for t in replay(events):
        state = t.state
    return state
