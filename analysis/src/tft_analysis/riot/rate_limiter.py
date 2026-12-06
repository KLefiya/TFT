"""多时间窗口限流器。

Riot 的限额是「多个窗口同时生效」：开发者 Key 是每 1 秒 20 次 **并且** 每 120 秒 100 次。
只满足其中一个不够，超了就返回 429，频繁 429 还可能被临时封 Key。

实现选择：滑动日志（sliding log）。
- 记录最近每次请求的时间戳；发请求前检查每个窗口内的次数是否已满。
- 满了就算出「最早那条记录什么时候滑出窗口」，睡到那时再试。
- 和令牌桶相比，滑动日志对「固定窗口计数」的服务端更保守，不会因为桶里攒了令牌而瞬间爆发，
  代价是要存最多 max(count) 个时间戳，这里最多 100 个，可以忽略。

每个路由主机（na1、americas……）各用一个独立的限流器，因为 Riot 是按主机分别计数的。

时钟和睡眠函数可以注入，测试时用假时钟，不用真的等 120 秒。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable


class MultiWindowRateLimiter:
    def __init__(
        self,
        limits: list[tuple[int, float]],
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not limits:
            raise ValueError("至少需要一个限流窗口")
        self._limits = sorted(limits, key=lambda x: x[1])
        self._max_window = max(w for _, w in self._limits)
        self._clock = clock
        self._sleep = sleep
        self._history: deque[float] = deque()
        # 锁保证并发协程排队取「许可」，否则两个协程可能同时看到「还剩 1 次」然后都发出去。
        self._lock = asyncio.Lock()
        self._blocked_until = 0.0

    def _wait_time(self, now: float) -> float:
        """距离可以再发一个请求还要等多久（0 表示现在就可以）。"""
        while self._history and now - self._history[0] >= self._max_window:
            self._history.popleft()
        wait = max(0.0, self._blocked_until - now)
        for count, window in self._limits:
            in_window = [t for t in self._history if now - t < window]
            if len(in_window) >= count:
                # 第 (len - count) 条记录滑出窗口后，就空出一个名额
                oldest_blocking = in_window[len(in_window) - count]
                wait = max(wait, oldest_blocking + window - now)
        return wait

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self._clock()
                wait = self._wait_time(now)
                if wait <= 0:
                    self._history.append(now)
                    return
                await self._sleep(wait)

    def penalize(self, seconds: float) -> None:
        """收到 429 时调用：服务端通过 Retry-After 告诉我们要停多久，以它为准。"""
        self._blocked_until = max(self._blocked_until, self._clock() + seconds)
