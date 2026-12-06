"""集中管理配置。

所有配置都从环境变量（前缀 TFT_）或 analysis/.env 读取，代码里不出现任何密钥。
用 pydantic-settings 的好处：类型自动校验（比如限额写错格式会在启动时就报错），
而且测试时可以直接构造 Settings(...) 传参，不依赖真实环境。
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TFT_", env_file=".env", extra="ignore")

    # SecretStr：打印或写日志时显示为 '**********'，防止 Key 意外泄漏到日志里。
    riot_api_key: SecretStr | None = None
    platform: str = "na1"
    # 形如 "20:1,100:120"：每 1 秒最多 20 次、每 120 秒最多 100 次（开发者 Key 默认值）。
    rate_limits: list[tuple[int, float]] = Field(default=[(20, 1.0), (100, 120.0)])
    db_path: Path = Path("../data/tft.duckdb")

    # 采集参数
    min_tier: str = "MASTER"  # 默认只采大师及以上
    diamond_fallback_min_players: int = 300  # 大师+ 玩家少于这个数时，放宽到钻石
    matches_per_player: int = 20
    ranked_queue_id: int = 1100  # 1100 = 标准排位

    @field_validator("rate_limits", mode="before")
    @classmethod
    def _parse_limits(cls, v: object) -> object:
        if isinstance(v, str):
            pairs = []
            for part in v.split(","):
                count, window = part.strip().split(":")
                pairs.append((int(count), float(window)))
            return pairs
        return v

    def require_api_key(self) -> str:
        if self.riot_api_key is None:
            raise RuntimeError(
                "没有找到 Riot API Key：请把 analysis/.env.example 复制为 analysis/.env，"
                "并填写 TFT_RIOT_API_KEY。"
            )
        return self.riot_api_key.get_secret_value()
