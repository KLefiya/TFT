"""用 LLM 离线给海克斯打效果标签。

为什么用 LLM：海克斯有一百多个、每个赛季都换，描述是自由文本（"获得 2 个随机成装，
每过一个阶段再获得 1 个散件"）。人工写规则解析不现实，LLM 读这种说明书又快又准。
为什么离线：标签只依赖海克斯描述，一个版本只需打一次，结果缓存到文件；实时链路完全不调 LLM 打分。

用法：catalog（api_name、name、desc）-> 每批 20 个发给 LLM，要求按 AugmentTagBatch 结构返回
（结构化输出，再用 pydantic 校验）。已经打过标签的海克斯会跳过，所以可以反复运行。

两种后端，任务和提示词完全一样，只是调用方式不同：
- Claude（默认）：需要 `ant auth login` 或环境变量 ANTHROPIC_API_KEY。
- Gemini：在 .env 里设置 TFT_GEMINI_API_KEY（Google AI Studio 免费申请）。设置了就自动用它。
这是一个结构清楚的信息抽取任务，换模型不影响下游：标签格式由 AugmentTagBatch 固定，
不合格的输出会被 pydantic 拒掉，下次重试。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from .effects import AugmentTagBatch, AugmentTags

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
GEMINI_MODEL = "gemini-4-neon"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
BATCH_SIZE = 20
RETRIES = 5
RETRY_STATUS = {429, 500, 502, 503, 504}

SYSTEM_PROMPT = """你是云顶之弈（TFT）的规则分析助手。你会收到一批海克斯（augment）的 API 名和英文描述，
请把每个海克斯的效果拆成结构化标签，供统计模型定价。

游戏常识（用来判断效果属于哪一类、数量怎么折算）：
- 每回合基础收入 5 金；每存 10 金多 1 金利息，最多 +5；连胜或连败额外 +1~3 金。
- 4 金买 4 经验；升级所需经验越来越多（6→7 约 36，7→8 约 48，8→9 约 76）。等级越高商店越容易出高费卡。
- 刷新商店 2 金一次。弈子费用 1~5 金，3 张同星合成更高一星。
- 散件两两合成一件成装；纹章能让弈子多一个羁绊；神器、光明装备比普通成装更强。
- 一局约 30~40 回合，海克斯在 2-1、3-2、4-2 三次选择；越早拿到的持续效果收益越多。

规则：
- 只描述海克斯本身写明的效果，不评价强弱，不猜测隐藏数值。
- 能归入 trait_bonus / completed_item / item_component / special_item / gold_now / gold_over_time /
  xp_now / xp_over_time / free_rerolls / unit_grant 的就归入这些类别；
  纯战斗属性归 combat_stat；其余归 other。
  「刷新商店」「重随商店」一类的效果是 free_rerolls；
  送纹章是 trait_bonus（target 填羁绊）；送弈子是 unit_grant。
- 一个海克斯可以有多个效果。随机给的东西按期望数量填写。
- gold_over_time / xp_over_time 只用于每回合重复获得的金币或经验，amount 填每回合的数量，
  知道持续多少回合就填 rounds；
  一次性的（哪怕延后或有触发条件）用 gold_now / xp_now。
- 负面效果也要写出来，amount 填负数。例如「不再获得利息」= gold_over_time −3（中期平均利息约 3 金），
  「立刻失去 20 生命」写 other 并在 note 里说明。
- trait_bonus 的 target 必须用羁绊 API 名（对照表随请求给出）；对照表里找不到的就照抄描述里的名字。
- unit_grant 的 target 必须填费用（"1"~"5"）。送指定弈子时按弈子费用表查；送 2 星弈子按 3 个 1 星计数量。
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


def normalize_traits(t: AugmentTags, traits: list[dict]) -> AugmentTags:
    """把 trait_bonus 的 target 统一成 API 名（对局数据里的羁绊用的是 API 名）。"""
    by_name = {}
    for tr in traits:
        by_name[tr["api_name"].lower()] = tr["api_name"]
        if tr.get("name"):
            by_name[tr["name"].lower()] = tr["api_name"]
    effects = [
        e.model_copy(update={"target": by_name.get(e.target.lower(), e.target)})
        if e.kind == "trait_bonus" and e.target
        else e
        for e in t.effects
    ]
    return t.model_copy(update={"effects": effects})


def claude_backend(client: Any | None = None) -> Callable[[str], AugmentTagBatch | None]:
    """返回一个「发一批、拿结构化结果」的函数。client 可注入（测试用假的）。"""
    if client is None:
        import anthropic

        client = anthropic.Anthropic()

    def call(prompt: str) -> AugmentTagBatch | None:
        response = client.messages.parse(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            output_config={"effort": "low"},  # 信息抽取任务，低 effort 足够
            messages=[{"role": "user", "content": prompt}],
            output_format=AugmentTagBatch,
        )
        if response.stop_reason != "end_turn":
            log.warning("这一批没有拿到有效结果（stop_reason=%s）", response.stop_reason)
            return None
        return response.parsed_output

    return call


def gemini_backend(
    api_key: str,
    model: str = GEMINI_MODEL,
    transport: httpx.BaseTransport | None = None,
    backoff: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
) -> Callable[[str], AugmentTagBatch | None]:
    """Gemini 的 REST 接口：用 responseJsonSchema 要求按 AugmentTagBatch 的 JSON Schema 输出。
    直接用 httpx 调，不引入 Google 的 SDK（项目里已经有 httpx）。
    Key 放在请求头里，不进 URL，避免出现在日志里。"""
    http = httpx.Client(timeout=300, transport=transport)

    def call(prompt: str) -> AugmentTagBatch | None:
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": AugmentTagBatch.model_json_schema(),
            },
        }
        # Gemini 的接口默认就不稳定：503（模型繁忙）、429（限流）、连接被断开、超时都很常见。
        # 一律等一会儿重试；重试完还不行就跳过这一批（tag_augments 会再补一轮），
        # 不让一批的失败中断整个运行。只有 400/401/403 这类「请求本身有问题」才直接报错。
        r: httpx.Response | None = None
        problem = ""
        for attempt in range(RETRIES + 1):
            try:
                r = http.post(GEMINI_URL.format(model=model), headers={"x-goog-api-key": api_key}, json=body)
                if r.status_code not in RETRY_STATUS:
                    break
                problem = f"返回 {r.status_code}"
            except httpx.TransportError as e:  # 断开连接、超时、连不上
                r = None
                problem = f"连接出错（{type(e).__name__}）"
            if attempt < RETRIES:
                wait = backoff * 2**attempt
                log.info("Gemini %s，%.0f 秒后重试（%d/%d）", problem, wait, attempt + 1, RETRIES)
                sleep(wait)
        else:
            log.warning("Gemini 一直%s，这一批先跳过，稍后重试", problem)
            return None
        assert r is not None
        r.raise_for_status()
        try:
            cand = (r.json().get("candidates") or [{}])[0]
        except ValueError:
            log.warning("Gemini 返回的不是 JSON，跳过这一批")
            return None
        if cand.get("finishReason") != "STOP":
            log.warning("这一批没有拿到有效结果（finishReason=%s）", cand.get("finishReason"))
            return None
        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
        try:
            return AugmentTagBatch.model_validate_json(text)
        except ValidationError as e:
            log.warning("返回的 JSON 不符合格式（%d 处错误），跳过", e.error_count())
            return None

    return call


def tag_augments(
    catalog: list[dict],
    cache_path: Path,
    client: Any | None = None,
    traits: list[dict] | None = None,
    backend: Callable[[str], AugmentTagBatch | None] | None = None,
    units: list[dict] | None = None,
    passes: int = 3,
) -> dict[str, AugmentTags]:
    """给 catalog 里还没有标签的海克斯打标签，返回全部标签（含缓存）。

    backend：一个「prompt -> AugmentTagBatch 或 None」的函数（claude_backend / gemini_backend）。
    不传则用 Claude；client 是给 Claude 后端注入的客户端（测试时用假的）。
    traits：静态数据里的羁绊列表（api_name、name），用来把显示名换成 API 名。
    units：静态数据里的弈子列表（name、cost），让模型给「送指定弈子」填费用。
    passes：最多跑几轮；后端返回 None 的批次留到下一轮补打。
    """
    traits = traits or []
    trait_table = "\n".join(f"- {t['api_name']} = {t.get('name') or ''}" for t in traits)
    unit_table = ", ".join(
        sorted(f"{u['name']}={u['cost']}" for u in units or [] if u.get("name") and u.get("cost"))
    )
    tags = load_tags(cache_path)
    call = None

    # 被跳过的批次（接口断开、繁忙、格式不对）在同一次运行里再补几轮，不用手动重跑
    for round_no in range(1, passes + 1):
        todo = [a for a in catalog if a["api_name"] not in tags and a.get("desc")]
        if not todo:
            break
        if round_no > 1:
            log.info("还有 %d 个没打上标签，第 %d 轮补打", len(todo), round_no)
        call = call or backend or claude_backend(client)
        for batch in _batches(todo, BATCH_SIZE):
            listing = "\n".join(f"- {a['api_name']}（{a.get('name') or ''}）：{a['desc']}" for a in batch)
            parsed = call(
                f"羁绊对照表（API 名 = 显示名）：\n{trait_table or '（无）'}\n\n"
                f"弈子费用表：{unit_table or '（无）'}\n\n请为以下海克斯打标签：\n{listing}"
            )
            if parsed is None:
                continue  # 下一轮再试
            wanted = {a["api_name"] for a in batch}
            for t in parsed.augments:
                if t.api_name in wanted:  # 只收我们问的，防止模型编出不存在的海克斯
                    tags[t.api_name] = normalize_traits(t, traits)
            save_tags(tags, cache_path)  # 每批都落盘，中断后不浪费已经花的钱
            log.info("已打标签 %d/%d", len(tags), len(catalog))
    else:
        left = sum(1 for a in catalog if a["api_name"] not in tags and a.get("desc"))
        if left:
            log.warning("补了 %d 轮还有 %d 个没打上标签，再运行一次会只补这些", passes, left)
    return tags
