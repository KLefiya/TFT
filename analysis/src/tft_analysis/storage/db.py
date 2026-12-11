"""DuckDB 仓库的读写封装。

为什么用 DuckDB：它是「嵌入式的分析型数据库」，整个库就是一个文件，不用装服务；
列式存储，对几百万行做 GROUP BY 统计很快，正好是本项目「采集一次、反复统计」的使用方式。
（对比 SQLite：同样免安装，但它是行式存储，擅长单行读写，不擅长大批量聚合。）

写入一局对局时用事务：对局表、参与者表、弈子表、羁绊表要么全写进去，要么都不写，
避免中途崩溃留下「有对局没弈子」的半截数据。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import duckdb

from ..pipeline.flatten import MatchRows


def _now() -> datetime:
    return datetime.now(UTC)


class Warehouse:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        schema = resources.files(__package__).joinpath("schema.sql").read_text(encoding="utf-8")
        self.con.execute(schema)
        self.load_patch_calendar()

    def load_patch_calendar(self, path: Path | None = None) -> None:
        """从 CSV 重新加载版本日历。新版本上线时在 CSV 里加一行即可，旧对局会自动重新归类。"""
        path = path or Path(str(resources.files(__package__).joinpath("patch_calendar.csv")))
        self.con.execute("DELETE FROM patch_calendar")
        self.con.execute(
            "INSERT INTO patch_calendar SELECT patch, start_utc FROM read_csv(?, header = true, "
            "columns = {'patch': 'VARCHAR', 'start_utc': 'TIMESTAMP'})",
            [str(path)],
        )

    def close(self) -> None:
        self.con.close()

    # ---------- 玩家 ----------

    def upsert_players(self, players: list[dict]) -> int:
        if not players:
            return 0
        now = _now()
        self.con.executemany(
            """
            INSERT INTO players (puuid, platform, tier, division, league_points, wins, losses, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (puuid) DO UPDATE SET
                platform = excluded.platform, tier = excluded.tier, division = excluded.division,
                league_points = excluded.league_points, wins = excluded.wins,
                losses = excluded.losses, updated_at = excluded.updated_at
            """,
            [
                (
                    p["puuid"],
                    p["platform"],
                    p["tier"],
                    p.get("division"),
                    p.get("league_points"),
                    p.get("wins"),
                    p.get("losses"),
                    now,
                )
                for p in players
            ],
        )
        return len(players)

    def players_to_crawl(
        self, tiers: list[str], limit: int | None = None, platform: str | None = None
    ) -> list[tuple[str, datetime | None]]:
        """最久没有拉过对局的玩家排在前面，这样中断后续跑也是公平轮转。"""
        placeholders = ",".join("?" for _ in tiers)
        params: list = list(tiers)
        platform_filter = ""
        if platform:
            platform_filter = "AND platform = ?"
            params.append(platform)
        sql = f"""
            SELECT puuid, last_crawled_at FROM players
            WHERE tier IN ({placeholders}) {platform_filter}
            ORDER BY last_crawled_at NULLS FIRST, league_points DESC
        """
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.con.execute(sql, params).fetchall()

    def apex_player_count(self, platform: str | None = None) -> int:
        sql = "SELECT count(*) FROM players WHERE tier IN ('CHALLENGER', 'GRANDMASTER', 'MASTER')"
        if platform:
            return self.con.execute(sql + " AND platform = ?", [platform]).fetchone()[0]
        return self.con.execute(sql).fetchone()[0]

    def delete_player(self, puuid: str) -> None:
        self.con.execute("DELETE FROM players WHERE puuid = ?", [puuid])

    def mark_player_crawled(self, puuid: str, when: datetime | None = None) -> None:
        self.con.execute("UPDATE players SET last_crawled_at = ? WHERE puuid = ?", [when or _now(), puuid])

    # ---------- 对局队列 ----------

    def enqueue_matches(self, match_ids: list[str], region: str, discovered_from: str) -> int:
        """新发现的对局 ID 进队列；已经存在的忽略（同一局会被 8 个玩家各发现一次）。"""
        if not match_ids:
            return 0
        before = self.count("match_queue")
        now = _now()
        self.con.executemany(
            "INSERT INTO match_queue (match_id, region, discovered_from, discovered_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
            [(m, region, discovered_from, now) for m in match_ids],
        )
        return self.count("match_queue") - before

    def pending_matches(
        self, limit: int, max_attempts: int = 3, region: str | None = None
    ) -> list[tuple[str, str]]:
        region_filter = "AND region = ?" if region else ""
        params = [max_attempts] + ([region] if region else []) + [limit]
        return self.con.execute(
            "SELECT match_id, region FROM match_queue "
            f"WHERE status IN ('pending', 'failed') AND attempts < ? {region_filter} "
            "ORDER BY discovered_at LIMIT ?",
            params,
        ).fetchall()

    def mark_match(self, match_id: str, status: str, error: str | None = None) -> None:
        self.con.execute(
            "UPDATE match_queue SET status = ?, attempts = attempts + 1, last_error = ? WHERE match_id = ?",
            [status, error, match_id],
        )

    # ---------- 对局详情 ----------

    def insert_match(self, rows: MatchRows, raw: dict) -> None:
        m = rows.match
        self.con.execute("BEGIN TRANSACTION")
        try:
            self.con.execute(
                "INSERT INTO matches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                [
                    m["match_id"],
                    m["region"],
                    m["game_datetime"],
                    m["game_length"],
                    m["game_version"],
                    m["patch"],
                    m["queue_id"],
                    m["tft_set_number"],
                    m["tft_set_core_name"],
                    json.dumps(raw),
                ],
            )
            self._insert_dicts("participants", rows.participants)
            self._insert_dicts("units", rows.units)
            self._insert_dicts("traits", rows.traits)
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def _insert_dicts(self, table: str, items: list[dict]) -> None:
        """一条 INSERT 写入多行。

        DuckDB 的 executemany 是逐行执行的，一局对局有约 80 个弈子行，逐行插入很慢；
        拼成一条多行 VALUES 语句（参数仍然用 ? 绑定，不拼接字符串值）快几十倍。
        """
        if not items:
            return
        cols = list(items[0].keys())
        row = "(" + ", ".join("?" for _ in cols) + ")"
        sql = (
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES {', '.join(row for _ in items)} "
            "ON CONFLICT DO NOTHING"
        )
        self.con.execute(sql, [it[c] for it in items for c in cols])

    # ---------- 杂项 ----------

    def count(self, table: str) -> int:
        return self.con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def summary(self) -> dict:
        out = {t: self.count(t) for t in ("players", "match_queue", "matches", "participants", "units")}
        out["queue_by_status"] = dict(
            self.con.execute("SELECT status, count(*) FROM match_queue GROUP BY status").fetchall()
        )
        out["matches_by_patch"] = dict(
            self.con.execute(
                "SELECT patch, count(*) FROM matches_with_patch GROUP BY patch ORDER BY patch DESC LIMIT 5"
            ).fetchall()
        )
        return out

    def export_parquet(self, out_dir: Path) -> list[Path]:
        """导出 Parquet：列式文件，Polars / Pandas / Spark 都能直接读，方便拿去做实验。"""
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for table in ("matches", "participants", "units", "traits", "players"):
            p = out_dir / f"{table}.parquet"
            cols = "* EXCLUDE (raw)" if table == "matches" else "*"
            self.con.execute(f"COPY (SELECT {cols} FROM {table}) TO '{p}' (FORMAT PARQUET)")
            paths.append(p)
        return paths
