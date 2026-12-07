"""异步 Riot TFT API 客户端。

职责只有三件：拼 URL、限流、处理错误与重试。返回原始 JSON（dict / list），
不在这里做业务解析，这样采集层可以把原始数据原样存档，以后字段变了也能重新解析。

错误处理策略（面试常问「限流下怎么稳定采集」）：
- 429 Too Many Requests：读 Retry-After 头，让该主机的限流器整体暂停，然后重试。
- 5xx / 网络错误：指数退避（1s、2s、4s……）后重试，最多 max_retries 次。
- 404：资源不存在（例如对局已过期），返回 None，由调用方跳过。
- 401 / 403：Key 无效或过期（开发者 Key 24 小时过期），重试没有意义，直接抛错。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .rate_limiter import MultiWindowRateLimiter
from .routing import host, region_for

log = logging.getLogger(__name__)


class RiotAuthError(RuntimeError):
    """Key 无效或已过期。"""


class RiotClient:
    def __init__(
        self,
        api_key: str,
        platform: str,
        *,
        rate_limits: list[tuple[int, float]],
        max_retries: int = 5,
        transport: httpx.AsyncBaseTransport | None = None,
        backoff_base: float = 1.0,
        limiters: dict[str, MultiWindowRateLimiter] | None = None,
    ) -> None:
        self.platform = platform.lower()
        self.region = region_for(self.platform)
        self._limits = rate_limits
        # 多个服同时采集时要共用同一份限流器：euw1 和 eun1 的对局都打到 europe 主机，
        # 如果各算各的，加起来就会超限。传入同一个 dict 即可共享。
        self._limiters: dict[str, MultiWindowRateLimiter] = limiters if limiters is not None else {}
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        # Key 放在请求头里而不是 URL 参数里：URL 容易出现在日志和报错信息中。
        self._http = httpx.AsyncClient(headers={"X-Riot-Token": api_key}, timeout=15.0, transport=transport)

    async def __aenter__(self) -> RiotClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    def _limiter(self, routing: str) -> MultiWindowRateLimiter:
        if routing not in self._limiters:
            self._limiters[routing] = MultiWindowRateLimiter(self._limits)
        return self._limiters[routing]

    async def _get(self, routing: str, path: str, params: dict[str, Any] | None = None) -> Any:
        url = host(routing) + path
        limiter = self._limiter(routing)
        for attempt in range(self._max_retries + 1):
            await limiter.acquire()
            try:
                resp = await self._http.get(url, params=params)
            except httpx.TransportError as exc:
                delay = self._backoff_base * 2**attempt
                log.warning("网络错误 %s，%.1fs 后重试（%s）", path, delay, exc)
                await asyncio.sleep(delay)
                continue

            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 404:
                return None
            if resp.status_code in (401, 403):
                raise RiotAuthError(f"Riot API 拒绝访问（{resp.status_code}）：Key 无效或已过期")
            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", "1"))
                log.warning("429 限流 %s，暂停 %.1fs", routing, retry_after)
                limiter.penalize(retry_after)
                continue
            if resp.status_code >= 500:
                delay = self._backoff_base * 2**attempt
                log.warning("服务端错误 %s %s，%.1fs 后重试", resp.status_code, path, delay)
                await asyncio.sleep(delay)
                continue
            resp.raise_for_status()
        raise RuntimeError(f"请求 {path} 重试 {self._max_retries} 次后仍失败")

    # ---- tft-league-v1（平台路由）----
    # 注意：2025 年起联赛接口直接返回 puuid，不再需要先查 summonerId 再换 puuid。

    async def apex_league(self, tier: str) -> dict | None:
        """tier ∈ challenger / grandmaster / master，返回整个联赛（含所有玩家）。"""
        return await self._get(self.platform, f"/tft/league/v1/{tier.lower()}")

    async def league_entries(self, tier: str, division: str, page: int = 1) -> list[dict]:
        """钻石及以下按页拉取，tier 如 DIAMOND，division 如 I。"""
        data = await self._get(self.platform, f"/tft/league/v1/entries/{tier}/{division}", {"page": page})
        return data or []

    # ---- tft-match-v1（区域路由）----

    async def match_ids(
        self,
        puuid: str,
        *,
        count: int = 20,
        start: int = 0,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[str]:
        """返回对局 ID，新的在前。start 是分页偏移；时间都是秒级时间戳。"""
        params: dict[str, Any] = {"count": count, "start": start}
        if start_time is not None:
            params["startTime"] = start_time  # 只要这之后的对局（增量同步）
        if end_time is not None:
            params["endTime"] = end_time  # 只要这之前的对局（固定区间上界，避免翻页时新对局插进来）
        data = await self._get(self.region, f"/tft/match/v1/matches/by-puuid/{puuid}/ids", params)
        return data or []

    async def match(self, match_id: str) -> dict | None:
        return await self._get(self.region, f"/tft/match/v1/matches/{match_id}")
