#!/bin/bash -l
# UCL Myriad（myriad-ng，Slurm）上跑完整离线流程：采集 -> 静态数据 -> 知识库 -> 评估 -> 导出。
# 计算节点能上外网，所以采集直接放在作业里，不占登录节点。
# 用法（在仓库根目录）：
#   SINCE=2026-12-08T00:00 PLATFORMS=euw1,na1,kr sbatch scripts/myriad_pipeline.sbatch
# 环境：~/envs/tft 里装好 Python 3.12 和 `pip install -e analysis`；analysis/.env 里有 TFT_RIOT_API_KEY。
# 断了重跑即可：采集进度在数据库里。
#SBATCH --job-name=tft-pipeline
#SBATCH --time=12:00:00
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=2
#SBATCH --mem-per-cpu=4G
#SBATCH --output=logs/pipeline-%j.out
set -euo pipefail

PLATFORMS="${PLATFORMS:-euw1,na1,kr}"
FETCH_LIMIT="${FETCH_LIMIT:-20000}"
SINCE="${SINCE:-}"
TFT="${TFT_ENV:-$HOME/envs/tft}/bin/tft"

cd "${SLURM_SUBMIT_DIR:-.}/analysis"
echo "== $(date -u +%FT%TZ) 节点 $(hostname)，服务器 $PLATFORMS，起点 ${SINCE:-默认 14 天}"

echo "== 1/5 多服并行采集"
"$TFT" collect-all --platforms "$PLATFORMS" --fetch-limit "$FETCH_LIMIT" ${SINCE:+--since "$SINCE"}
"$TFT" summary

echo "== 2/5 静态数据"
"$TFT" static || echo "静态数据下载失败（CommunityDragon 可能还没更新新赛季），继续"

# 先评估再建知识库：build-knowledge 会用评估在验证集上选出的 λ
echo "== 3/5 离线评估"
"$TFT" evaluate

echo "== 4/5 知识库（阵容、效果估值、装备、学习型排序）"
"$TFT" build-knowledge

echo "== 5/5 导出 Parquet"
"$TFT" export-parquet

echo "== $(date -u +%FT%TZ) 完成"
