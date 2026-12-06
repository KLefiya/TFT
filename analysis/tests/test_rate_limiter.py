"""用假时钟测试限流器：不真的等待，只检查「该睡多久」算得对不对。"""

from tft_analysis.riot.rate_limiter import MultiWindowRateLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


async def test_short_window_blocks_after_burst():
    clock = FakeClock()
    rl = MultiWindowRateLimiter([(3, 1.0), (100, 120.0)], clock=clock, sleep=clock.sleep)
    for _ in range(3):
        await rl.acquire()
    assert clock.sleeps == []
    await rl.acquire()  # 第 4 次必须等第 1 次滑出 1 秒窗口
    assert clock.sleeps == [1.0]


async def test_long_window_is_respected():
    clock = FakeClock()
    rl = MultiWindowRateLimiter([(20, 1.0), (5, 120.0)], clock=clock, sleep=clock.sleep)
    for _ in range(5):
        await rl.acquire()
        clock.now += 1.0
    await rl.acquire()  # 已经过去 5 秒，长窗口要等到第 120 秒
    assert clock.now == 120.0


async def test_penalize_from_retry_after():
    clock = FakeClock()
    rl = MultiWindowRateLimiter([(100, 1.0)], clock=clock, sleep=clock.sleep)
    rl.penalize(7.0)
    await rl.acquire()
    assert clock.now == 7.0
