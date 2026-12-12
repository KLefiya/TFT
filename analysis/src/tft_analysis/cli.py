"""命令行入口：`uv run tft --help` 查看全部命令。

常用流程：
    uv run tft collect            # 一键：拉玩家 -> 拉对局 ID -> 拉对局详情
    uv run tft summary            # 看库里有多少数据
    uv run tft serve              # 启动本地分析服务
    uv run tft send-replay ../fixtures/sample_game.jsonl   # 模拟 Overwolf 客户端
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import typer

from .config import Settings
from .pipeline import collector
from .riot.client import RiotClient
from .storage.db import Warehouse

app = typer.Typer(help="TFT 决策助手：数据采集与本地分析服务", no_args_is_help=True)


@app.callback()
def _setup(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _client(s: Settings) -> RiotClient:
    return RiotClient(s.require_api_key(), s.platform, rate_limits=s.rate_limits)


@app.command()
def players() -> None:
    """第 1 步：拉高分段玩家列表。"""
    s = Settings()

    async def run() -> None:
        wh = Warehouse(s.db_path)
        async with _client(s) as c:
            r = await collector.refresh_players(
                c, wh, min_tier=s.min_tier, diamond_fallback_min_players=s.diamond_fallback_min_players
            )
        typer.echo(
            f"大师+ {r.apex_players} 人，钻石 {r.diamond_players} 人，启用钻石兜底：{r.used_diamond_fallback}"
        )

    asyncio.run(run())


@app.command()
def discover(
    max_players: int | None = typer.Option(None, help="最多处理多少名玩家（调试用）"),
    lookback_days: int = typer.Option(14, help="首次采集回看多少天"),
    include_diamond: bool = typer.Option(False, help="强制包含钻石玩家（不加时，大师+ 人数不足会自动包含）"),
) -> None:
    """第 2 步：拉玩家最近的对局 ID 进队列。"""
    s = Settings()

    async def run() -> None:
        wh = Warehouse(s.db_path)
        if include_diamond:
            tiers = collector.tiers_at_or_above("DIAMOND")
        else:
            tiers = collector.discovery_tiers(wh, s.min_tier, s.diamond_fallback_min_players)
        typer.echo(f"本次拉取段位：{tiers}")
        async with _client(s) as c:
            n = await collector.discover_matches(
                c,
                wh,
                tiers=tiers,
                matches_per_player=s.matches_per_player,
                lookback_days=lookback_days,
                max_players=max_players,
            )
        typer.echo(f"新发现对局 {n} 局")

    asyncio.run(run())


@app.command()
def fetch(limit: int = typer.Option(1000, help="本次最多拉多少局")) -> None:
    """第 3 步：拉队列里的对局详情并入库。"""
    s = Settings()

    async def run() -> None:
        wh = Warehouse(s.db_path)
        async with _client(s) as c:
            r = await collector.fetch_matches(c, wh, limit=limit, ranked_queue_id=s.ranked_queue_id)
        typer.echo(f"入库 {r.stored}，跳过 {r.skipped}，失败 {r.failed}")

    asyncio.run(run())


@app.command()
def collect(
    max_players: int | None = typer.Option(None),
    fetch_limit: int = typer.Option(1000),
    include_diamond: bool = typer.Option(False),
) -> None:
    """一键执行三步采集（可以反复运行，自动续跑）。"""
    players()
    discover(max_players=max_players, lookback_days=14, include_diamond=include_diamond)
    fetch(limit=fetch_limit)


def _parse_utc(value: str) -> datetime:
    """'2026-12-09' / '2026-12-09T08:00' -> 带 UTC 时区的 datetime（没写时区就按 UTC）。"""
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@app.command("collect-all")
def collect_all(
    platforms: str | None = typer.Option(
        None, help="逗号分隔的服务器，如 euw1,na1,kr；all = 全部。默认读 TFT_PLATFORMS"
    ),
    max_players: int | None = typer.Option(None, help="每个服最多处理多少名玩家"),
    fetch_limit: int = typer.Option(1000, help="每个大区本次最多拉多少局"),
    since: str | None = typer.Option(
        None, help="只要这个时间之后的对局（UTC，ISO 格式，如 2026-12-09T00:00），一般填新补丁上线时间"
    ),
) -> None:
    """多服并行采集：各服同时拉天梯和对局 ID，四个大区同时拉对局详情。"""
    from .riot.rate_limiter import MultiWindowRateLimiter

    s = Settings() if platforms is None else Settings(platforms=platforms)
    names = s.platform_list()
    key = s.require_api_key()
    since_dt = _parse_utc(since) if since else None

    async def run() -> None:
        wh = Warehouse(s.db_path)
        shared: dict[str, MultiWindowRateLimiter] = {}
        clients = [RiotClient(key, p, rate_limits=s.rate_limits, limiters=shared) for p in names]
        try:
            results = await collector.collect_platforms(
                clients,
                wh,
                min_tier=s.min_tier,
                diamond_fallback_min_players=s.diamond_fallback_min_players,
                matches_per_player=s.matches_per_player,
                max_players=max_players,
                fetch_limit=fetch_limit,
                ranked_queue_id=s.ranked_queue_id,
                since=since_dt,
            )
        finally:
            for c in clients:
                await c.__aexit__()
        for region, r in results.items():
            typer.echo(f"{region}: 入库 {r.stored}，跳过 {r.skipped}，失败 {r.failed}")

    typer.echo(f"服务器：{names}")
    asyncio.run(run())


@app.command()
def summary() -> None:
    """打印数据库概况。"""
    wh = Warehouse(Settings().db_path)
    typer.echo(json.dumps(wh.summary(), ensure_ascii=False, indent=2, default=str))


@app.command("export-parquet")
def export_parquet(out_dir: Path = typer.Option(Path("../data/parquet"))) -> None:
    """把分析表导出为 Parquet 文件。"""
    for p in Warehouse(Settings().db_path).export_parquet(out_dir):
        typer.echo(p)


@app.command("build-knowledge")
def build_knowledge_cmd(
    min_tier: str | None = typer.Option(
        None, help="只用这个段位及以上玩家的棋盘；默认用全部（含同局对手，他们段位相近）"
    ),
    min_cluster_size: int | None = typer.Option(None, help="一个阵容至少多少个棋盘"),
    patch: str | None = typer.Option(None, help="只用某个版本的对局，如 19.2（默认：最新赛季全部）"),
    lam: str | None = typer.Option(
        None,
        help="学习型排序方式：数字 = λ 组合，inf = 只看可达性，ev = 预期多赢几名，负数 = 不训练。"
        "不填时用最近一次 tft evaluate 选出的方式，没有评估报告就用 ev",
    ),
    eval_dir: Path = typer.Option(Path("../data/eval")),
) -> None:
    """离线生成版本知识库：阵容聚类、效果估值、装备统计、学习型阵容排序，输出到 data/knowledge/。"""
    from .analytics.knowledge import build_knowledge

    s = Settings()
    tiers = collector.tiers_at_or_above(min_tier) if min_tier else None
    source = "命令行"
    if lam is None:
        reports = sorted(eval_dir.glob("eval_*.json"))
        chosen = (
            json.loads(reports[-1].read_text(encoding="utf-8"))["comp_ranking"]["setup"].get("chosen_lambda")
            if reports
            else None
        )
        lam = str(chosen) if chosen is not None else "ev"
        source = f"来自 {reports[-1].name}" if reports and chosen is not None else "默认值"
    mode: float | str | None = lam if lam == "ev" else float(lam)
    if isinstance(mode, float) and mode < 0:
        mode = None
    typer.echo(f"学习型排序：{'不训练' if mode is None else mode}（{source}）")
    k = build_knowledge(Warehouse(s.db_path), tiers, patch, lam=mode, min_cluster_size=min_cluster_size)
    k.save(s.knowledge_dir)
    if (mix := k.patch_mix) and mix.current:
        borrowed = (
            f"，借用上个版本 {mix.previous} 的 {mix.old_matches_kept} 局（抽样比例 {mix.old_weight:.0%}）"
            if mix.old_matches_kept
            else ""
        )
        typer.echo(f"数据：版本 {mix.current} 共 {mix.new_matches} 局{borrowed}")
    typer.echo(f"阵容 {len(k.comps)} 个，已保存到 {s.knowledge_dir}")
    for a in k.comps[:15]:
        core = ", ".join(u.character_id for u in a.core_units[:6])
        typer.echo(
            f"#{a.comp_id:<2} {a.name:<28} n={a.n:<5} 均名次 {a.avg_placement:.2f}"
            f"（收缩 {a.shrunk_avg_placement:.2f}） 前四 {a.top4_rate:.0%}  核心：{core}"
        )


@app.command()
def evaluate(
    min_tier: str | None = typer.Option(None, help="只用这个段位及以上玩家的棋盘"),
    midgame_units: int = typer.Option(4, help="模拟中期棋盘时保留几张卡"),
    out_dir: Path = typer.Option(Path("../data/eval")),
) -> None:
    """离线评估：阵容排序 vs 基线；有梯度表参照时再评估海克斯排序。结果写到 data/eval/。"""
    from datetime import UTC, datetime

    from .analytics.comps import latest_set, load_boards
    from .analytics.evaluate import evaluate_comp_ranking
    from .analytics.knowledge import Knowledge, units_per_cost
    from .analytics.patch_mix import mix_patches
    from .ranking.pool import ShopRules

    s = Settings()
    wh = Warehouse(s.db_path)
    tiers = collector.tiers_at_or_above(min_tier) if min_tier else None
    boards, mix = mix_patches(load_boards(wh, tiers))
    if mix.current:
        typer.echo(
            f"数据：版本 {mix.current} 共 {mix.new_matches} 局，借用上个版本 {mix.old_matches_kept} 局"
        )
    rules = ShopRules(units_per_cost=units_per_cost(wh, latest_set(wh)))
    report: dict = {"comp_ranking": evaluate_comp_ranking(boards, rules, k=midgame_units)}

    if (s.knowledge_dir / "comps.json").exists():
        aug = _augment_check(Knowledge.load(s.knowledge_dir))
        if aug:
            report["augments_vs_tier_lists"] = aug

    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"eval_{datetime.now(UTC):%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    setup = report["comp_ranking"]["setup"]
    typer.echo(f"训练 {setup['train_boards']} / 测试 {setup['test_boards']} 个棋盘，阵容 {setup['comps']} 个")
    typer.echo(f"公式系数：{setup['tuned_weights']}；学习型排序选出的方式 = {setup['chosen_lambda']}")
    for name, m in report["comp_ranking"]["rankers"].items():
        gain, same = m["placement_gain"], m["same_start_gain"]
        typer.echo(
            f"  {name:<21} R@1 {m['recall_at_1']:.3f}  MRR {m['mrr']:.3f}"
            f"  名次增益 {gain if gain is not None else '—'}"
            f"  同起手增益 {same if same is not None else '—'}（覆盖 {m['same_start_coverage']:.0%}）"
        )
    if "augments_vs_tier_lists" in report:
        _print_augment_check(report["augments_vs_tier_lists"])
    typer.echo(f"已保存 {out}")


def _augment_check(k) -> dict | None:
    from .analytics.augment_check import check_augments, load_strength_table, set_number_of

    n = set_number_of(k.augment_catalog)
    if not (n and k.augment_tags and k.effect_values):
        return None
    table = load_strength_table(k.augment_catalog, n)
    if not table:
        return None
    return check_augments(k.augment_tags, k.effect_values, k.augment_catalog, table, k.augment_overrides)


def _print_augment_check(r: dict) -> None:
    def fmt(x: dict) -> str:
        return f"{x['spearman'] if x['spearman'] is not None else '—'}（{x['n']} 个）"

    typer.echo(f"海克斯 {r['augments']} 个，有标签 {r['tagged']} 个，其中全局分为 0 的 {r['zero_score']} 个")
    if r.get("auto_filled"):
        typer.echo(f"按榜单补值的 {r['auto_filled']} 个不参与下面的相关性（分数来自榜单本身）")
    typer.echo("榜单之间的 Spearman（天花板）：")
    for pair, x in r["between_sources"].items():
        typer.echo(f"  {pair:<24} {fmt(x)}")
    typer.echo("我们 vs 榜单（全部 / 白银 / 黄金 / 棱彩）：")
    for src, x in r["vs_source"].items():
        br = " / ".join(fmt(x["by_rarity"][k]) for k in ("silver", "gold", "prismatic"))
        typer.echo(f"  {src:<10} {fmt(x)}  |  {br}")
    typer.echo("和共识分歧最大的（人工覆盖表候选，百分位 0 = 最强）：")
    for d in r["disagreements"]:
        flag = "  仅战斗属性" if d["unmodeled_only"] else ""
        typer.echo(
            f"  {d['name']:<32} 我们 {d['ours_pct']:.2f}（{d['ours_delta']:+.3f}）"
            f"  共识 {d['consensus_pct']:.2f}（档 {d['consensus_tier']}）{flag}"
        )


@app.command("check-augments")
def check_augments_cmd(
    out_dir: Path = typer.Option(Path("../data/eval")),
    half_life: float | None = typer.Option(None, help="临时换一个延后奖励半衰期（回合）试试，不写回知识库"),
) -> None:
    """海克斯排序 vs 公开强度榜（只读知识库，不碰对局数据，几秒跑完）。"""
    from datetime import UTC, datetime

    from .analytics.knowledge import Knowledge

    s = Settings()
    k = Knowledge.load(s.knowledge_dir)
    if half_life is not None and k.effect_values:
        k.effect_values.delay_half_life = half_life
        typer.echo(f"延后奖励半衰期：{half_life} 回合")
    r = _augment_check(k)
    if r is None:
        typer.echo("知识库里缺海克斯目录 / 标签 / 效果估值，或者没有这个赛季的强度参考表")
        raise typer.Exit(1)
    _print_augment_check(r)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"augments_{datetime.now(UTC):%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    typer.echo(f"已保存 {out}")


@app.command("price-gold")
def price_gold_cmd(
    min_tier: str | None = typer.Option(None, help="只用这个段位及以上的棋盘；默认全部"),
    patch: str | None = typer.Option(
        None, help="建库时用了 --patch 就填同一个；默认和建库一样做新旧版本混合"
    ),
) -> None:
    """只重算金币价值（主 C 升星的名次差 / 搜卡模拟的升星花费），写回知识库的 effect_values.json。

    不重新聚类，所以阵容编号和现有知识库一致；对局库可以比建库时小（只影响升星名次差的样本）。"""
    from .analytics.comps import latest_set, load_boards
    from .analytics.knowledge import Knowledge
    from .analytics.patch_mix import mix_patches
    from .augments.gold_value import gold_values
    from .augments.valuation import assign_comps

    s = Settings()
    k = Knowledge.load(s.knowledge_dir)
    if not k.effect_values:
        typer.echo("知识库里没有 effect_values.json，先运行 `tft build-knowledge`")
        raise typer.Exit(1)
    wh = Warehouse(s.db_path)
    try:
        tiers = collector.tiers_at_or_above(min_tier) if min_tier else None
        boards = load_boards(wh, tiers, latest_set(wh), patch)
    finally:
        wh.close()
    if patch is None:  # 和 build_knowledge 一样：最新版本为主，不够时按比例借上个版本
        boards, _ = mix_patches(boards)
    old = k.effect_values.per_gold
    v = k.effect_values
    labels = assign_comps(boards, k.comps)
    v.gold_global, v.gold_by_comp, v.gold_detail = gold_values(boards, labels, k.comps, k.rules)
    names = {c.comp_id: c.name for c in k.comps}
    for cid, d in sorted(v.gold_detail.items()):
        typer.echo(
            f"{names.get(cid, cid)[:28]:28} 主C {d['carry']} {d['star']}★ Lv{d['level']}  "
            f"升星名次差 {d['star_gap']:+.2f}  "
            f"升星花 {d['upgrade_gold']:.0f} 金（{d['roll_level']} 级搜）  "
            f"每金币 {v.gold_by_comp[cid]:+.4f}  ({d['boards']} 盘)"
        )
    typer.echo(f"每金币价值：旧（等级回归）{old:+.4f} → 新 {v.per_gold:+.4f}  ({len(boards)} 盘)")
    k.save(s.knowledge_dir)


@app.command("fill-overrides")
def fill_overrides_cmd() -> None:
    """给定不了价的海克斯（纯战斗属性 / 规则改变）按公开榜单同档补值，写进 augment_overrides.json。

    只替换自动生成的行，手写的覆盖保留。几秒，不联网。"""
    from .analytics.augment_check import consensus_of, load_strength_table, set_number_of
    from .analytics.knowledge import Knowledge
    from .augments.overrides import fill_overrides

    s = Settings()
    k = Knowledge.load(s.knowledge_dir)
    n = set_number_of(k.augment_catalog)
    if not (n and k.augment_tags and k.effect_values):
        typer.echo("知识库里缺海克斯目录 / 标签 / 效果估值")
        raise typer.Exit(1)
    consensus = consensus_of(load_strength_table(k.augment_catalog, n))
    out = fill_overrides(k.augment_tags, k.effect_values, k.augment_catalog, consensus, k.augment_overrides)
    auto = {a: v for a, v in out.items() if v.get("auto")}
    for v in sorted(auto.values(), key=lambda v: v["delta"]):
        typer.echo(f"  {v['name'] or '?':<28} {v['delta']:+.3f}  {v['reason']}")
    typer.echo(f"自动补值 {len(auto)} 个，手写 {len(out) - len(auto)} 个")
    (s.knowledge_dir / "augment_overrides.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )


@app.command()
def smoke(
    write: Path | None = typer.Option(None, help="把演示对局写成事件文件，之后可用 tft send-replay 发给面板"),
    seed: int = 0,
) -> None:
    """端到端自检：用真实知识库造一局演示对局喂给服务，检查面板每一栏都有内容（几秒，不联网）。"""
    from .analytics.knowledge import Knowledge
    from .service.smoke import demo_events, run_smoke

    k = Knowledge.load(Settings().knowledge_dir)
    events = demo_events(k, seed)
    if write:
        write.write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8"
        )
        typer.echo(f"演示对局 {len(events)} 条事件已写到 {write}")
    rep = run_smoke(k, events)
    for name, text in rep.sections.items():
        typer.echo(f"【{name}】{text}")
    if rep.problems:
        typer.echo("发现的问题：")
        for p in rep.problems:
            typer.echo(f"  - {p}")
        raise typer.Exit(1)
    typer.echo("全部通过")


@app.command()
def sim(
    level: int = typer.Option(8),
    gold: int = typer.Option(50),
    target: list[str] = typer.Option(..., help="费用:还要几张[:卡池外几张]，可写多个，如 4:6:2"),
    free: int = typer.Option(0, help="免费刷新次数"),
    keep: int = typer.Option(0, help="保留不花的钱"),
    n: int = typer.Option(5000, help="模拟次数"),
) -> None:
    """搜卡模拟：这个等级、这点钱，能搜到的概率是多少（蒙特卡洛，考虑卡池减少）。"""
    from .ranking.pool import ShopRules
    from .ranking.rolldown import Target, simulate_rolldown

    s = Settings()
    pool = s.knowledge_dir / "pool.json"
    upc = (
        {int(k): v for k, v in json.loads(pool.read_text(encoding="utf-8"))["units_per_cost"].items()}
        if pool.exists()
        else {1: 14, 2: 13, 3: 14, 4: 13, 5: 8}  # Set 19 解锁前的卡池
    )
    targets = []
    for i, spec in enumerate(target):
        parts = [int(x) for x in spec.split(":")]
        targets.append(Target(f"#{i + 1}", parts[0], parts[1], parts[2] if len(parts) > 2 else 0))
    r = simulate_rolldown(ShopRules(units_per_cost=upc), level, gold, targets, free, keep, n)
    typer.echo(f"{level} 级、{gold} 金（免费刷新 {free}，保留 {keep}）：全部搜齐 {r.p_all:.1%}")
    for t in targets:
        typer.echo(f"  {t.key} {t.cost} 费还要 {t.need} 张（卡池外 {t.taken}）：{r.p_each[t.key]:.1%}")
    typer.echo(f"平均刷新 {r.rolls:.1f} 次，剩 {r.gold_left:.1f} 金")


@app.command("tag-augments")
def tag_augments_cmd(
    static_file: Path = typer.Argument(
        ..., help="tft static 生成的静态数据文件，如 ../data/static/set19_en_us.json"
    ),
    retag: bool = typer.Option(False, help="全部重打：旧标签改名为 augment_tags.prev.json 留作对比"),
    metatft: Path | None = typer.Option(
        None, help="MetaTFT 赛季数据文件（手动下载一次），把游戏原始数值和奖励池拼进描述"
    ),
    retag_detailed: bool = typer.Option(
        False, help="只重打参考表里有具体效果说明的海克斯（随机类），其余标签保留"
    ),
    retag_match: str | None = typer.Option(
        None, help="只重打描述匹配这个正则（不分大小写）的海克斯，比如延后奖励：'turns?|rounds?|level 9'"
    ),
) -> None:
    """用 LLM 给海克斯打效果标签（默认只处理还没标签的）。
    .env 里有 TFT_GEMINI_API_KEY 时用 Gemini，否则用 Claude（ant auth login 或 ANTHROPIC_API_KEY）。"""
    from .augments.ranker import augment_tier
    from .augments.tagger import gemini_backend, load_tags, save_tags, tag_augments
    from .static_data.reference import augment_details

    s = Settings()
    data = json.loads(static_file.read_text(encoding="utf-8"))
    catalog = [
        {**a, "tier": a.get("tier") or augment_tier(a["api_name"]), "set": data.get("set_number")}
        for a in data["augments"]
    ]
    s.knowledge_dir.mkdir(parents=True, exist_ok=True)
    (s.knowledge_dir / "augment_catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    backend = None
    if s.gemini_api_key:
        backend = gemini_backend(s.gemini_api_key.get_secret_value(), s.gemini_model)
        typer.echo(f"用 Gemini（{s.gemini_model}）打标签")
    else:
        typer.echo("用 Claude 打标签")
    tags_path = s.knowledge_dir / "augment_tags.json"
    details = augment_details(data)
    notes = {}
    if metatft:
        from .static_data.metatft import augment_notes

        notes = augment_notes(metatft)
        typer.echo(
            f"MetaTFT 补充说明：{sum(a['api_name'] in notes for a in catalog)}/{len(catalog)} 个海克斯"
        )

    def full_desc(a: dict) -> str:
        desc = a.get("desc") or ""
        if a["api_name"] in notes:
            desc += f"\nFrom game files: {notes[a['api_name']]}"
        if a["api_name"] in details:
            desc += f"\nDetailed effect (community wiki): {details[a['api_name']]}"
        return desc

    to_tag = [{**a, "desc": full_desc(a)} for a in catalog]
    pat = None
    if retag_match:
        import re

        pat = re.compile(retag_match, re.IGNORECASE)  # 先编译：正则写错时在动标签文件之前就报错
    if (retag or retag_detailed or retag_match) and tags_path.exists():
        old = load_tags(tags_path)
        tags_path.replace(s.knowledge_dir / "augment_tags.prev.json")
        if retag_detailed:
            save_tags({k: v for k, v in old.items() if k not in details}, tags_path)
        elif pat:
            hit = {a["api_name"] for a in to_tag if pat.search(a["desc"])}
            typer.echo(f"描述匹配 {retag_match!r} 的海克斯 {len(hit)} 个，重打这些")
            save_tags({k: v for k, v in old.items() if k not in hit}, tags_path)
    typer.echo(f"其中 {len(details)} 个海克斯带上了社区整理的具体效果")
    tags = tag_augments(
        to_tag, tags_path, traits=data.get("traits", []), backend=backend, units=data.get("champions", [])
    )
    typer.echo(f"海克斯 {len(catalog)} 个，已有标签 {len(tags)} 个")


def _match_ids(s: Settings) -> tuple[int | None, set[str], set[str]]:
    """库里最新赛季的赛季号、出现过的弈子 ID 和装备 ID，用来核对静态数据。采集任务正在写库时返回空。"""
    if not s.db_path.exists():
        return None, set(), set()
    import duckdb

    from .analytics.comps import latest_set

    try:
        wh = Warehouse(s.db_path)
        n = latest_set(wh)
        rows = wh.con.execute(
            "SELECT DISTINCT u.character_id FROM units u JOIN matches m USING (match_id) "
            "WHERE m.tft_set_number = ?",
            [n],
        ).fetchall()
        items = wh.con.execute(
            "SELECT DISTINCT unnest(u.items) FROM units u JOIN matches m USING (match_id) "
            "WHERE m.tft_set_number = ?",
            [n],
        ).fetchall()
    except duckdb.IOException:  # 采集任务正在写库（DuckDB 单写者），这次就不核对了
        return None, set(), set()
    return n, {r[0] for r in rows}, {r[0] for r in items}


@app.command()
def static(
    out_dir: Path = typer.Option(Path("../data/static")),
    locale: str = "en_us",
    source: str = typer.Option(
        "auto", help="cdragon / ddragon / auto（先 CommunityDragon，赛季对不上就换 Riot 官方 Data Dragon）"
    ),
) -> None:
    """下载并精简当前版本的静态数据，核对它和对局数据是否同一赛季，并把装备合成表写进知识库。"""
    from .analytics.items import recipes_from_static, translate_recipes
    from .static_data import cdragon, ddragon
    from .static_data.reference import apply_augment_tiers, reference_recipes

    s = Settings()
    match_set, match_units, match_items = _match_ids(s)

    def fetch(src: str) -> Path:
        if src == "cdragon":
            return cdragon.download(out_dir, locale=locale)
        lang, _, region = locale.partition("_")
        return ddragon.download(out_dir, locale=f"{lang}_{region.upper()}")

    path = fetch("cdragon" if source == "auto" else source)
    data = json.loads(path.read_text(encoding="utf-8"))
    fallback_from = None
    if source == "auto" and match_set and data.get("set_number") != match_set:
        fallback_from = data
        typer.echo(
            f"CommunityDragon 是第 {data.get('set_number')} 赛季，对局是第 {match_set} 赛季，改用 Data Dragon"
        )
        path = fetch("ddragon")
        data = json.loads(path.read_text(encoding="utf-8"))
    typer.echo(
        f"{path}：第 {data.get('set_number')} 赛季，"
        f"弈子 {len(data['champions'])}、海克斯 {len(data['augments'])}"
    )

    # 交叉核对：对局里出现过的弈子，静态数据里应该都有
    if match_units:
        static_units = {c["api_name"] for c in data["champions"]}
        missing = sorted(match_units - static_units)
        covered = 1 - len(missing) / len(match_units)
        typer.echo(f"核对：对局里的 {len(match_units)} 种弈子，静态数据覆盖 {covered:.0%}")
        if missing:
            typer.echo(f"  没覆盖到的（前 10 个）：{', '.join(missing[:10])}")
    if match_set and data.get("set_number") != match_set:
        typer.secho(
            f"⚠️ 静态数据是第 {data.get('set_number')} 赛季，对局数据是第 {match_set} 赛季：弈子 ID 对不上，"
            "海克斯标签和合成表要等数据源更新后再生成",
            fg="yellow",
        )

    # Data Dragon 没有海克斯品质：用人工交叉核对的参考表补上，写回静态数据文件，tag-augments 会读到
    if not any(a.get("tier") for a in data["augments"]) and (n := apply_augment_tiers(data)):
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        typer.echo(f"海克斯品质按参考表补上 {n}/{len(data['augments'])} 个")

    recipes = recipes_from_static(data)
    if not recipes and (recipes := reference_recipes(data, match_items)):
        typer.echo(f"配方来自人工交叉核对的参考表：{len(recipes)} 件")
    if not recipes and fallback_from:  # Data Dragon 没有配方：把 CommunityDragon 的旧配方按装备名搬过来
        recipes = translate_recipes(fallback_from, data)
        typer.echo(f"配方按装备名从第 {fallback_from.get('set_number')} 赛季搬过来：{len(recipes)} 件")
    if recipes:  # Data Dragon 没有合成配方：不覆盖已有的合成表
        s.knowledge_dir.mkdir(parents=True, exist_ok=True)
        (s.knowledge_dir / "item_recipes.json").write_text(json.dumps(recipes, indent=1), encoding="utf-8")
        typer.echo(f"合成表 {len(recipes)} 件")
    else:
        typer.echo("这个来源没有合成配方，保留原来的合成表")


@app.command()
def replay(path: Path) -> None:
    """离线回放一个事件文件，打印每一步的状态变化与调度计划。"""
    from .service.workflow import plan_for
    from .state.replay import load_events
    from .state.replay import replay as do_replay

    for t in do_replay(load_events(path)):
        if t.changes:
            plan = plan_for(t)
            typer.echo(
                f"v{t.state.version:<3} {t.state.round_label or '-':>4}  {t.event.type:<22} "
                f"变化={sorted(t.changes)}  重算={plan.modules}{'  +LLM' if plan.needs_llm else ''}"
            )


@app.command("send-replay")
def send_replay(
    path: Path,
    url: str = "ws://127.0.0.1:8765/ws",
    speed: float = typer.Option(0, help="0 = 不等待；1 = 按录制时的真实节奏；10 = 十倍速"),
) -> None:
    """模拟 Overwolf 客户端：把事件文件逐条发给本地服务。"""
    import websockets

    from .state.replay import load_events

    events = load_events(path)

    async def run() -> None:
        async with websockets.connect(url) as ws:
            await ws.recv()  # snapshot
            prev_ts = None
            for ev in events:
                if speed and ev.ts and prev_ts:
                    await asyncio.sleep(max(0.0, (ev.ts - prev_ts) / speed))
                prev_ts = ev.ts or prev_ts
                await ws.send(ev.model_dump_json())
                # 每个事件一条回复（update/ack/error），等它回来再发下一条；
                # 中间可能夹着服务端主动推的 explanation，跳过
                while (reply := json.loads(await ws.recv()))["type"] not in ("update", "ack", "error"):
                    pass
                if reply["type"] == "error":
                    typer.echo(f"服务拒绝事件 {ev.type}：{reply['detail']}", err=True)
        typer.echo(f"已发送 {len(events)} 个事件")

    asyncio.run(run())


@app.command("export-schema")
def export_schema(out: Path = typer.Option(Path("../client/schema/events.schema.json"))) -> None:
    """导出事件 JSON Schema，供 TypeScript 客户端生成类型，保证两端协议一致。"""
    from .state.events import EventAdapter

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(EventAdapter.json_schema(), ensure_ascii=False, indent=2), encoding="utf-8")
    typer.echo(out)


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    """启动本地分析服务（只监听本机，不对外暴露）。"""
    import uvicorn

    uvicorn.run("tft_analysis.service.app:app", host=host, port=port)


if __name__ == "__main__":
    app()
