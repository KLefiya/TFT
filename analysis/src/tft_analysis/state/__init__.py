"""实时对局状态：事件 -> Reducer -> 不可变 GameState。

这是「事件溯源（event sourcing）」的思路：状态不直接修改，而是由一串事件按顺序归约出来。
好处：
- 同样的事件序列一定得到同样的状态（确定性），所以录下事件文件就能完美复现一局；
- 开发时不用打游戏，回放文件即可调试；复盘模式也直接复用这条链路。
"""

from .events import Event, parse_event
from .game_state import GameState
from .reducer import Transition, reduce

__all__ = ["Event", "GameState", "Transition", "parse_event", "reduce"]
