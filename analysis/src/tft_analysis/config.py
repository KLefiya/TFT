"""集中管理配置。

所有配置都从环境变量（前缀 TFT_）或 analysis/.env 读取，代码里不出现任何密钥。
用 pydantic-settings 的好处：类型自动校验（比如限额写错格式会在启动时就报错），
而且测试时可以直接构造 Settings(...) 传参，不依赖真实环境。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TFT_", env_file=".env", extra="ignore")

    # SecretStr：打印或写日志时显示为 '**********'，防止 Key 意外泄漏到日志里。
    riot_api_key: SecretStr | None = None
    platform: str = "na1"
    # 多服采集：逗号分隔，如 "euw1,na1,kr"；写 all 表示所有服。为空时只采 platform。
    platforms: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # 形如 "20:1,100:120"：每 1 秒最多 20 次、每 120 秒最多 100 次（开发者 Key 默认值）。
    # NoDecode：列表类型的字段，pydantic-settings 默认会先把环境变量当 JSON 解析，
    # 而 "20:1,100:120" 不是合法 JSON，会直接报错。加上 NoDecode 让原始字符串交给下面的校验器解析。
    rate_limits: Annotated[list[tuple[int, float]], NoDecode] = Field(default=[(20, 1.0), (100, 120.0)])
    db_path: Path = Path("../data/tft.duckdb")
    knowledge_dir: Path = Path("../data/knowledge")  # 版本知识库（tft build-knowledge 生成）
    # 推荐理由：开启时用 Claude 改写模板句（需要 ant auth login 或 ANTHROPIC_API_KEY）
    llm_explanations: bool = True
    explain_model: str = "claude-opus-5-5"
    # 海克斯打标签：设置了 Gemini Key 就用 Gemini，否则用 Claude
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-flash-latest"

    # 采集参数
    min_tier: str = "MASTER"  # 默认只采大师及以上
    diamond_fallback_min_players: int = 300  # 大师+ 玩家少于这个数时，放宽到钻石
    matches_per_player: int = 200  # 每个玩家每次增量同步最多拉多少个对局 ID（分页拉取）
    ranked_queue_id: int = 1100  # 1100 = 标准排位

    @field_validator("platforms", mode="before")
    @classmethod
    def _parse_platforms(cls, v: object) -> object:
        if isinstance(v, str):
            return [p.strip().lower() for p in v.split(",") if p.strip()]
        return v

    def platform_list(self) -> list[str]:
        from .riot.routing import PLATFORM_TO_REGION

        if self.platforms == ["all"]:
            return list(PLATFORM_TO_REGION)
        return self.platforms or [self.platform]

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
