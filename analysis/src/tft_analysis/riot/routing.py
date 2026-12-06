"""Riot API 的两级路由。

Riot 把接口分在两种主机上，这是新手最容易踩的坑：
- 平台路由（platform）：按具体服务器，如 na1、euw1、kr。天梯（league-v1）在这里。
- 区域路由（region）：按大区，如 americas、europe、asia、sea。对局（match-v1）在这里。

所以「从 na1 拉大师玩家」和「拉这些玩家的对局」要打到两台不同的主机上，
而且两台主机的限流是分开计数的。
"""

from __future__ import annotations

PLATFORM_TO_REGION: dict[str, str] = {
    "na1": "americas",
    "br1": "americas",
    "la1": "americas",
    "la2": "americas",
    "euw1": "europe",
    "eun1": "europe",
    "tr1": "europe",
    "ru": "europe",
    "me1": "europe",
    "kr": "asia",
    "jp1": "asia",
    "oc1": "sea",
    "sg2": "sea",
    "tw2": "sea",
    "vn2": "sea",
}


def region_for(platform: str) -> str:
    try:
        return PLATFORM_TO_REGION[platform.lower()]
    except KeyError as exc:  # 早失败：拼错平台名时立刻告诉你，而不是等到 404
        raise ValueError(f"未知平台 {platform!r}，可选：{sorted(PLATFORM_TO_REGION)}") from exc


def host(routing: str) -> str:
    return f"https://{routing}.api.riotgames.com"
