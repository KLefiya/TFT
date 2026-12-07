# 在学校云端 / 远程机器上跑

采集和建模比较耗时，适合放在远程机器上跑，本地只需要最后生成的知识库。

## 一次性准备

```bash
git clone https://github.com/KLefiya/TFT.git && cd TFT
cp analysis/.env.example analysis/.env   # 填入 TFT_RIOT_API_KEY（开发者 Key 每 24 小时要换一次）
# 可选：海克斯打标签需要 Anthropic 凭据
ant auth login        # 或者 export ANTHROPIC_API_KEY=...
```

需要 Python 3.12+。没有 uv 时脚本会用 pip 装一个。

## 跑

```bash
tmux new -s tft        # 断开 SSH 也不会中断；回来用 tmux attach -t tft
PLATFORMS=euw1,na1,kr FETCH_LIMIT=5000 bash scripts/remote_pipeline.sh
```

- 开发者 Key 的限额是每 120 秒 100 次请求，每个大区单独计算。一局详情一次请求，所以每个大区大约每小时 3000 局。
- 中途断了（Key 过期、网络断开）直接重跑，进度在数据库里，不会重复请求。
- 存储：每局约 31 KB（含原始 JSON），1 万局约 300 MB。

## 带回本地

只需要 `data/knowledge/`（阵容库、效果价值、装备统计、海克斯标签）和 `data/eval/`（评估报告），几 MB：

```bash
scp -r 远程机器:TFT/data/knowledge TFT/data/
```

本地 `uv run tft serve` 会自动读取 `data/knowledge/`。
