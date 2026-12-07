"""调用 Claude 把证据改写成一句话，并做数字校验。"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from . import templates
from .validator import invented_numbers

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """你是云顶之弈（TFT）的决策助手，负责把统计模型的结论说成一句中文。
规则：
- 只写一句话，不超过 60 个字，先说推荐什么，再说最主要的一个理由。
- 只能使用证据 JSON 里出现的数字，不要换算、不要估算、不要发明新数字；数字一律写阿拉伯数字。
- delta 是预计名次变化，负数表示名次提前（更好）。
- 如果第一名的 unmodeled 为 true，要提醒「有无法量化的效果」。
- 不要输出引号、序号或解释过程，只输出这句话。"""


@dataclass
class Explanation:
    text: str
    source: str  # "llm" | "template"
    rejected: list[str] = field(default_factory=list)  # 被校验拦下的数字，便于调试和评估


class Explainer:
    """client 需要是 anthropic.AsyncAnthropic（或测试用的假对象）。"""

    def __init__(self, client: Any | None = None, model: str = MODEL, max_attempts: int = 2) -> None:
        self.client = client
        self.model = model
        self.max_attempts = max_attempts

    async def explain(self, evidence: dict) -> Explanation:
        fallback = templates.render(evidence)
        if self.client is None or not evidence.get("options"):
            return Explanation(fallback, "template")
        user = f"证据：\n{json.dumps(evidence, ensure_ascii=False)}"
        messages: list[dict] = [{"role": "user", "content": user}]
        rejected: list[str] = []
        for _ in range(self.max_attempts):
            try:
                resp = await self.client.messages.create(
                    model=self.model,
                    max_tokens=400,
                    system=SYSTEM_PROMPT,
                    output_config={"effort": "low"},  # 一句话改写，不需要深度思考，越快越好
                    messages=messages,
                )
            except Exception as exc:  # 网络、凭据、限流：都退回模板，不影响推荐本身
                log.warning("LLM 解释失败，使用模板：%s", exc)
                return Explanation(fallback, "template", rejected)
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            bad = invented_numbers(text, evidence)
            if text and not bad:
                return Explanation(text, "llm", rejected)
            rejected.extend(bad)
            messages += [
                {"role": "assistant", "content": text or "（空）"},
                {
                    "role": "user",
                    "content": f"这些数字不在证据里：{', '.join(bad) or '无输出'}。请只用证据里的数字重写。",
                },
            ]
        return Explanation(fallback, "template", rejected)
