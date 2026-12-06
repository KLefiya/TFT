"""用 httpx.MockTransport 模拟 Riot 服务器，测试路由与错误处理，不需要真实 Key。"""

import httpx
import pytest

from tft_analysis.riot.client import RiotAuthError, RiotClient


def make_client(handler, **kw) -> RiotClient:
    return RiotClient(
        "RGAPI-test",
        "na1",
        rate_limits=[(1000, 1.0)],
        transport=httpx.MockTransport(handler),
        backoff_base=0.0,
        **kw,
    )


async def test_routing_and_auth_header():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.host, req.url.path, req.headers["X-Riot-Token"]))
        if "league" in req.url.path:
            return httpx.Response(200, json={"entries": []})
        return httpx.Response(200, json=["NA1_1"])

    async with make_client(handler) as c:
        await c.apex_league("master")
        ids = await c.match_ids("p1", count=5, start_time=100)
    # 联赛走平台路由 na1，对局走区域路由 americas
    assert seen[0][:2] == ("na1.api.riotgames.com", "/tft/league/v1/master")
    assert seen[1][:2] == ("americas.api.riotgames.com", "/tft/match/v1/matches/by-puuid/p1/ids")
    assert seen[0][2] == "RGAPI-test"
    assert ids == ["NA1_1"]


async def test_retries_on_429_and_500():
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(503),
            httpx.Response(200, json={"metadata": {"match_id": "X"}}),
        ]
    )

    async with make_client(lambda req: next(responses)) as c:
        data = await c.match("X")
    assert data["metadata"]["match_id"] == "X"


async def test_404_returns_none():
    async with make_client(lambda req: httpx.Response(404)) as c:
        assert await c.match("missing") is None


async def test_401_raises_auth_error():
    async with make_client(lambda req: httpx.Response(401)) as c:
        with pytest.raises(RiotAuthError):
            await c.match("X")
