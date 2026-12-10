#!/usr/bin/env bash
# 在远程 / 云端机器上一键跑完整离线流程：采集 -> 静态数据 -> 知识库 -> 海克斯标签 -> 评估 -> 导出。
# 用法（在仓库根目录）：
#   PLATFORMS=euw1,na1,kr FETCH_LIMIT=5000 bash scripts/remote_pipeline.sh
# 需要 analysis/.env 里有 TFT_RIOT_API_KEY。断了重跑即可：采集会自动续跑。
set -euo pipefail

PLATFORMS="${PLATFORMS:-euw1}"
FETCH_LIMIT="${FETCH_LIMIT:-2000}"

cd "$(dirname "$0")/../analysis"
command -v uv >/dev/null || pip install --user uv
uv sync

echo "== 1/6 多服并行采集（$PLATFORMS，每个大区最多 $FETCH_LIMIT 局）"
uv run tft collect-all --platforms "$PLATFORMS" --fetch-limit "$FETCH_LIMIT"
uv run tft summary

echo "== 2/6 静态数据 + 装备合成表"
uv run tft static || echo "静态数据下载失败（CommunityDragon 可能还没更新新赛季），继续"
STATIC=$(ls -t ../data/static/set*_en_us.json 2>/dev/null | head -1 || true)

# 先评估再建知识库：build-knowledge 会用评估在验证集上选出的 λ
echo "== 3/6 离线评估"
uv run tft evaluate

echo "== 4/6 知识库（阵容、效果估值、装备、学习型排序）"
uv run tft build-knowledge

echo "== 5/6 海克斯效果标签（需要 Anthropic 凭据，没有就跳过）"
if [[ -n "$STATIC" && ( -n "${ANTHROPIC_API_KEY:-}" || -n "$(command -v ant)" ) ]]; then
  uv run tft tag-augments "$STATIC" || echo "打标签失败，跳过（可之后单独重跑）"
else
  echo "跳过：没有静态数据或 Anthropic 凭据"
fi

echo "== 6/6 导出 Parquet"
uv run tft export-parquet

echo "完成。需要带回本地的是 data/knowledge/（几 MB）和 data/eval/；data/tft.duckdb 很大，留在远程即可。"
