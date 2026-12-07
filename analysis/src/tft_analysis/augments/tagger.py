"""用 LLM 离线给海克斯打效果标签。

为什么用 LLM：海克斯有一百多个、每个赛季都换，描述是自由文本（"获得 2 个随机成装，
每过一个阶段再获得 1 个散件"）。人工写规则解析不现实，LLM 读这种说明书又快又准。
为什么离线：标签只依赖海克斯描述，一个版本只需打一次，结果缓存到文件；实时链路完全不调 LLM 打分。

用法：catalog（api_name、name、desc）-> 每批 20 个发给 Claude，要求按 AugmentTagBatch 结构返回
（结构化输出，SDK 用 pydantic 校验）。已经打过标签的海克斯会跳过，所以可以反复运行。
需要 Anthropic 凭据：`ant auth login`，或者设置环境变量 ANTHROPIC_API_KEY。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .effects import AugmentTagBatch, AugmentTags

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
BATCH_SIZE = 20

SYSTEM_PROMPT = """你是云顶之弈（TFT）的规则分析助手。你会收到一批海克斯（augment）的 API 名和英文描述，
请把每个海克斯的效果拆成结构化标签，供统计模型定价。

规则：
- 只描述海克斯本身写明的效果，不评价强弱，不猜测隐藏数值。
- 能归入 trait_bonus / completed_item / item_component / special_item / gold_now / gold_over_time /
  xp_now / free_rerolls / unit_grant 的就归入这些类别；纯战斗属性归 combat_stat；其余归 other。
- 一个海克斯可以有多个效果。随机给的东西按期望数量填写。
- trait_bonus 的 target 用描述中出现的羁绊 API 名（如果描述里只有显示名，就照抄显示名）。
- 效果复杂或者有条件触发时，降低 confidence。"""


def _batches(items: list[dict], size: int) -> list[list[dict]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def load_tags(path: Path) -> dict[str, AugmentTags]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {k: AugmentTags.model_validate(v) for k, v in raw.items()}


def save_tags(tags: dict[str, AugmentTags], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({k: v.model_dump() for k, v in sorted(tags.items())}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )


def tag_augments(catalog: list[dict], cache_path: Path, client: Any | None = None) -> dict[str, AugmentTags]:
    """给 catalog 里还没有标签的海克斯打标签，返回全部标签（含缓存）。

    client 可以注入（测试时用假的）；不传则创建默认的 Anthropic 客户端。
    """
    tags = load_tags(cache_path)
    todo = [a for a in catalog if a["api_name"] not in tags and a.get("desc")]
    if not todo:
        return tags
    if client is None:
        import anthropic

        client = anthropic.Anthropic()

    for batch in _batches(todo, BATCH_SIZE):
        listing = "\n".join(f"- {a['api_name']}（{a.get('name') or ''}）：{a['desc']}" for a in batch)
        response = client.messages.parse(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            output_config={"effort": "low"},  # 信息抽取任务，低 effort 足够
            messages=[{"role": "user", "content": f"请为以下海克斯打标签：\n{listing}"}],
            output_format=AugmentTagBatch,
        )
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            log.warning("这一批没有拿到有效结果（stop_reason=%s），跳过，下次重试", response.stop_reason)
            continue
        wanted = {a["api_name"] for a in batch}
        for t in response.parsed_output.augments:
            if t.api_name in wanted:  # 只收我们问的，防止模型编出不存在的海克斯
                tags[t.api_name] = t
        save_tags(tags, cache_path)  # 每批都落盘，中断后不浪费已经花的钱
        log.info("已打标签 %d/%d", len(tags), len(catalog))
    return tags
