"""数字校验：LLM 输出里的每个数字都必须能在证据里找到。

允许的写法：证据数字本身、它的绝对值（「−0.42 名」可以说成「提前 0.42 名」）、
四舍五入到 0/1 位小数（「0.42」可以说成「0.4」）。其他任何数字都算编造。
"""

from __future__ import annotations

import re

_NUM = re.compile(r"\d+(?:\.\d+)?")
# 中文数字：提示词要求一律写阿拉伯数字，所以出现中文数字（「百分之二十」「两件」）直接算编造。
# 单独的「一」不算（「一件」「一句」是量词用法），「十分」是副词也不算。
_CN_NUM = re.compile(r"[〇零二三四五六七八九十百千万两]+|一(?=[〇零二三四五六七八九十百千万两])")
_CN_IGNORE = ("十分", "万一", "千万")


def _walk(obj) -> list[float]:
    if isinstance(obj, bool) or obj is None:
        return []
    if isinstance(obj, int | float):
        return [float(obj)]
    if isinstance(obj, str):
        return [float(x) for x in _NUM.findall(obj)]  # 名字里的数字（如「9 法」）也允许引用
    if isinstance(obj, dict):
        return [x for v in obj.values() for x in _walk(v)]
    if isinstance(obj, list | tuple):
        return [x for v in obj for x in _walk(v)]
    return []


def allowed_numbers(evidence: dict) -> set[float]:
    allowed: set[float] = set()
    for x in _walk(evidence):
        for v in (x, abs(x)):
            allowed.update({round(v, 2), round(v, 1), float(round(v))})
    return allowed


def invented_numbers(text: str, evidence: dict) -> list[str]:
    """返回 text 里在证据中找不到的数字（空列表 = 通过）。"""
    allowed = allowed_numbers(evidence)
    bad = [n for n in _NUM.findall(text) if round(float(n), 2) not in allowed]
    for word in _CN_IGNORE:
        text = text.replace(word, "")
    return bad + _CN_NUM.findall(text)
