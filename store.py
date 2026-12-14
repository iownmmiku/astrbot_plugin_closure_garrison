from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Chat:
    bot_id: int
    user_id: int
    group_id: int | None = None
    temporary_group: int | None = None
    # 发指令的人在群里的身份：owner / admin / member，AstrBot 管理员也记作 admin；不参与比较
    role: str = field(default="", compare=False)

    @property
    def owner(self) -> tuple[int, int]:
        return self.bot_id, self.user_id


@dataclass(frozen=True)
class Binding:
    bot_id: int
    user_id: int
    cred: str = field(repr=False)
    uid: str
    nickname: str
    channel: str
    season: str
    friend: bool
    push: bool
    push_group: int | None = None
    since: int = 0
    revision: int = 0
    last_push: int = 0

    @property
    def destination(self) -> Chat:
        return Chat(self.bot_id, self.user_id, self.push_group)


# 绑定资料只存一份。群号为正整数，0 标记本人的好友私聊。
ACCOUNT_COLUMNS = "b.bot_id, b.user_id, b.cred, b.uid, b.nickname, b.channel, b.season, b.friend"
SESSION_COLUMNS = f"""{ACCOUNT_COLUMNS}, s.group_id IS NOT NULL AS push, NULLIF(s.group_id, 0) AS push_group,
    COALESCE(s.since, 0) AS since, COALESCE(s.revision, 0) AS revision, COALESCE(s.last_push, 0) AS last_push"""
SESSION_OWNER = "s.bot_id=b.bot_id AND s.user_id=b.user_id"


GROUP_COLUMNS = {
    "daily": "INTEGER NOT NULL DEFAULT 0",
    "last_daily": "TEXT NOT NULL DEFAULT ''",
    "disabled": "TEXT NOT NULL DEFAULT ''",  # 本群关掉的指令，逗号分隔
}
REPORT_COLUMNS = {"weekly": "last_weekly", "daily": "last_daily"}


class WeishuStore:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "bindings.sqlite3"
        self.path.touch(mode=0o600, exist_ok=True)
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS bindings (
                    bot_id INTEGER, user_id INTEGER, cred TEXT NOT NULL, uid TEXT NOT NULL,
                    nickname TEXT, channel TEXT, season TEXT, friend INTEGER, push INTEGER,
                    push_group INTEGER, since INTEGER, revision INTEGER, last_push INTEGER,
                    PRIMARY KEY (bot_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS deliveries (
                    bot_id INTEGER, destination TEXT, season TEXT, scene TEXT,
                    PRIMARY KEY (bot_id, destination, season, scene)
                );
                -- 本地对局存档：接口只给最近的记录时，赛季统计、周报和高光仍有完整数据
                CREATE TABLE IF NOT EXISTS matches (
                    uid TEXT NOT NULL, season TEXT NOT NULL, key TEXT NOT NULL,
                    end_ts INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY (uid, season, key)
                );
                CREATE INDEX IF NOT EXISTS matches_by_time ON matches (uid, season, end_ts);
                CREATE TABLE IF NOT EXISTS fetches (
                    uid TEXT NOT NULL, season TEXT NOT NULL, fetched_at INTEGER NOT NULL,
                    PRIMARY KEY (uid, season)
                );
                -- 在某个群里用过卫戍指令的人，排行、对比和周报只统计这些人
                CREATE TABLE IF NOT EXISTS members (
                    bot_id INTEGER NOT NULL, group_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                    last_seen INTEGER NOT NULL,
                    PRIMARY KEY (bot_id, group_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS group_settings (
                    bot_id INTEGER NOT NULL, group_id INTEGER NOT NULL,
                    weekly INTEGER NOT NULL DEFAULT 0, last_weekly TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (bot_id, group_id)
                );
                CREATE TABLE IF NOT EXISTS profiles (
                    uid TEXT PRIMARY KEY, avatar_url TEXT NOT NULL, updated INTEGER NOT NULL
                );
                -- 可露希尔对某一局的点评，播报过的局再查看时不用再问模型
                CREATE TABLE IF NOT EXISTS comments (
                    uid TEXT NOT NULL, key TEXT NOT NULL, text TEXT NOT NULL,
                    PRIMARY KEY (uid, key)
                );
                -- 开了隐身的人：不进任何群的排行、周报、日报、对比和排名播报
                CREATE TABLE IF NOT EXISTS hidden_users (
                    bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                    PRIMARY KEY (bot_id, user_id)
                );
            """)
            # 建表和导入在同一个事务里。表已存在时不再看旧开关，避免取消订阅后重启又恢复。
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='push_subscriptions'").fetchone():
                conn.execute("""
                    CREATE TABLE push_subscriptions (
                        bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL, group_id INTEGER NOT NULL,
                        since INTEGER NOT NULL, revision INTEGER NOT NULL, last_push INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (bot_id, user_id, group_id)
                    )
                """)
                conn.execute("""
                    INSERT INTO push_subscriptions (bot_id, user_id, group_id, since, revision, last_push)
                    SELECT bot_id, user_id, COALESCE(push_group, 0), since, revision, COALESCE(last_push, 0)
                    FROM bindings WHERE push=1
                """)
            # 老版本建的 group_settings 没有日报和禁用指令这几列，补上
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(group_settings)")}
            for name, declaration in GROUP_COLUMNS.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE group_settings ADD COLUMN {name} {declaration}")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def get(self, chat: Chat) -> Binding | None:
        """账号共用，开关、起算时间和上次播报只取当前会话。"""
        with self.connect() as conn:
            row = conn.execute(
                f"""SELECT {SESSION_COLUMNS} FROM bindings b
                    LEFT JOIN push_subscriptions s ON {SESSION_OWNER} AND s.group_id=?
                    WHERE b.bot_id=? AND b.user_id=?""",
                (chat.group_id or 0, *chat.owner),
            ).fetchone()
        return Binding(**row) if row else None

    def list_users(self, bot_id: int) -> list[Binding]:
        with self.connect() as conn:
            rows = conn.execute(
                f"""SELECT {ACCOUNT_COLUMNS}, EXISTS(SELECT 1 FROM push_subscriptions s WHERE {SESSION_OWNER}) AS push
                    FROM bindings b WHERE b.bot_id=? ORDER BY b.user_id""", (bot_id,),
            ).fetchall()
        return [Binding(**row) for row in rows]

    def subscriptions(self) -> list[Binding]:
        with self.connect() as conn:
            rows = conn.execute(
                f"""SELECT {SESSION_COLUMNS} FROM push_subscriptions s JOIN bindings b ON {SESSION_OWNER}
                    ORDER BY s.bot_id, s.user_id, s.group_id"""
            ).fetchall()
        return [Binding(**row) for row in rows]

    def save(self, binding: Binding) -> None:
        """首次绑定或更换凭证。新账号不继承旧账号的订阅。"""
        with self.connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO bindings
                (bot_id, user_id, cred, uid, nickname, channel, season, friend, push)
                VALUES (:bot_id, :user_id, :cred, :uid, :nickname, :channel, :season, :friend, 0)""",
                asdict(binding),
            )
            conn.execute("DELETE FROM push_subscriptions WHERE bot_id=? AND user_id=?", binding.destination.owner)
            if binding.push:
                self._subscribe(conn, binding.destination, binding.since, binding.revision, binding.last_push)

    @staticmethod
    def _subscribe(conn, chat: Chat, since: int, revision: int, last_push: int = 0) -> None:
        conn.execute(
            """INSERT INTO push_subscriptions (bot_id, user_id, group_id, since, revision, last_push)
               VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (bot_id, user_id, group_id) DO NOTHING""",
            (*chat.owner, chat.group_id or 0, since, revision, last_push),
        )

    def set_push(self, chat: Chat, enabled: bool) -> None:
        with self.connect() as conn:
            if enabled:
                self._subscribe(conn, chat, int(time.time()), time.time_ns())
            else:
                conn.execute(
                    "DELETE FROM push_subscriptions WHERE bot_id=? AND user_id=? AND group_id=?",
                    (*chat.owner, chat.group_id or 0),
                )

    def expire_subscriptions(self, binding: Binding) -> None:
        with self.connect() as conn:
            conn.execute(
                """DELETE FROM push_subscriptions WHERE bot_id=? AND user_id=?
                   AND EXISTS (SELECT 1 FROM bindings WHERE bot_id=? AND user_id=? AND cred=?)""",
                (*binding.destination.owner, *binding.destination.owner, binding.cred),
            )

    def set_season(self, binding: Binding, season: str, *, cutoff: int | None = None) -> None:
        """已订阅账号的赛季切换由轮询统一推进，手动查询不能抢先覆盖。"""
        with self.connect() as conn:
            updated = conn.execute(
                f"""UPDATE bindings AS b SET season=? WHERE bot_id=? AND user_id=? AND cred=?
                    AND (season='' OR ? IS NOT NULL OR NOT EXISTS (
                        SELECT 1 FROM push_subscriptions s WHERE {SESSION_OWNER}))""",
                (season, *binding.destination.owner, binding.cred, cutoff),
            )
            if updated.rowcount and cutoff is not None:
                conn.execute(
                    "UPDATE push_subscriptions SET since=MAX(since, ?) WHERE bot_id=? AND user_id=?",
                    (cutoff, *binding.destination.owner),
                )

    def remove(self, chat: Chat) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM push_subscriptions WHERE bot_id=? AND user_id=?", chat.owner)
            conn.execute("DELETE FROM bindings WHERE bot_id=? AND user_id=?", chat.owner)
            conn.execute("DELETE FROM hidden_users WHERE bot_id=? AND user_id=?", chat.owner)

    def delivered(self, key: tuple) -> bool:
        with self.connect() as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM deliveries WHERE bot_id=? AND destination=? AND season=? AND scene=?",
                    key,
                ).fetchone()
                is not None
            )

    def record_delivery(self, key: tuple, bindings: list[Binding], timestamp: int) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO deliveries VALUES (?, ?, ?, ?)", key)
            conn.executemany(
                """UPDATE push_subscriptions SET last_push=?
                   WHERE bot_id=? AND user_id=? AND group_id=? AND revision=?""",
                [(timestamp, b.bot_id, b.user_id, b.push_group or 0, b.revision) for b in bindings],
            )

    # ---------- 对局存档 ----------
    def archive(self, uid: str, season: str, records: list[dict], fetched_at: int) -> None:
        rows = []
        for record in records:
            end = end_time(record)
            if end:
                rows.append((uid, season, record_key(record), end, json.dumps(record, ensure_ascii=False)))
        with self.connect() as conn:
            conn.executemany("INSERT OR REPLACE INTO matches VALUES (?, ?, ?, ?, ?)", rows)
            conn.execute("INSERT OR REPLACE INTO fetches VALUES (?, ?, ?)", (uid, season, fetched_at))

    def archived(self, uid: str, season: str) -> list[dict]:
        """该角色本赛季存档的全部对局，最近的在前。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT body FROM matches WHERE uid=? AND season=? ORDER BY end_ts DESC", (uid, season)
            ).fetchall()
        return [json.loads(row["body"]) for row in rows]

    def latest_trophy(self, uid: str, season: str) -> int | None:
        """存档里最近一局结算后的奖杯，没有记录就是 None。"""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT body FROM matches WHERE uid=? AND season=? ORDER BY end_ts DESC LIMIT 10", (uid, season)
            ).fetchall()
        for row in rows:
            value = json.loads(row["body"]).get("trophyAfter")
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
        return None

    def latest_end(self, uid: str, season: str) -> int:
        """存档里最近一局的结束时间（秒），没有就是 0。"""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MAX(end_ts) AS last FROM matches WHERE uid=? AND season=?", (uid, season)
            ).fetchone()
        return int(row["last"] or 0)

    def prune_seasons(self, uid: str, keep: int = 2) -> int:
        """只保留最近 keep 个赛季的存档，删掉更早的对局、拉取记录和对应的点评，返回删掉的赛季数。"""
        with self.connect() as conn:
            seasons = [
                row["season"]
                for row in conn.execute(
                    "SELECT season FROM matches WHERE uid=? GROUP BY season ORDER BY MAX(end_ts) DESC", (uid,)
                )
            ]
            old = seasons[keep:]
            for season in old:
                conn.execute("DELETE FROM matches WHERE uid=? AND season=?", (uid, season))
                conn.execute("DELETE FROM fetches WHERE uid=? AND season=?", (uid, season))
            if old:
                conn.execute(
                    "DELETE FROM comments WHERE uid=? AND key NOT IN (SELECT key FROM matches WHERE uid=?)",
                    (uid, uid),
                )
        return len(old)

    def prune_deliveries(self, current: str = "") -> int:
        """删掉旧赛季的播报记录：存档（只留最近两个赛季）和绑定里都没有、也不是 current 的赛季。返回删掉的条数。"""
        with self.connect() as conn:
            cursor = conn.execute(
                "DELETE FROM deliveries WHERE season != ? "
                "AND season NOT IN (SELECT DISTINCT season FROM matches) "
                "AND season NOT IN (SELECT DISTINCT season FROM bindings WHERE season IS NOT NULL)",
                (current or "",),
            )
            return max(0, cursor.rowcount)

    def last_fetch(self, uid: str, season: str) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT fetched_at FROM fetches WHERE uid=? AND season=?", (uid, season)
            ).fetchone()
        return int(row["fetched_at"]) if row else 0

    def expire_fetch(self, uid: str) -> None:
        """让下一次查询重新联网（比如刚发现凭证失效时）。"""
        with self.connect() as conn:
            conn.execute("UPDATE fetches SET fetched_at=0 WHERE uid=?", (uid,))

    def forget_uid(self, uid: str) -> None:
        """没有任何绑定再用这个角色时，删掉它的存档和头像缓存。"""
        with self.connect() as conn:
            if conn.execute("SELECT 1 FROM bindings WHERE uid=?", (uid,)).fetchone():
                return
            for table in ("matches", "fetches", "profiles", "comments"):
                conn.execute(f"DELETE FROM {table} WHERE uid=?", (uid,))

    def comment(self, uid: str, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT text FROM comments WHERE uid=? AND key=?", (uid, key)).fetchone()
        return row["text"] if row else None

    def save_comment(self, uid: str, key: str, text: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO comments VALUES (?, ?, ?)", (uid, key, text))

    def avatar(self, uid: str, max_age: int) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT avatar_url, updated FROM profiles WHERE uid=?", (uid,)).fetchone()
        if row and time.time() - row["updated"] < max_age:
            return row["avatar_url"]
        return None

    def save_avatar(self, uid: str, url: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO profiles VALUES (?, ?, ?)", (uid, url, int(time.time())))

    # ---------- 群成员与群设置 ----------
    def touch_member(self, bot_id: int, group_id: int, user_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO members VALUES (?, ?, ?, ?)",
                (bot_id, group_id, user_id, int(time.time())),
            )

    def group_bindings(self, bot_id: int, group_id: int, include_hidden: bool = False) -> list[Binding]:
        """在这个群用过卫戍指令、并且已绑定的人；默认不含开了隐身的人。"""
        hidden = "" if include_hidden else (
            " AND NOT EXISTS (SELECT 1 FROM hidden_users h WHERE h.bot_id=b.bot_id AND h.user_id=b.user_id)"
        )
        with self.connect() as conn:
            rows = conn.execute(
                f"""SELECT {SESSION_COLUMNS} FROM bindings b JOIN members m
                   ON m.bot_id=b.bot_id AND m.user_id=b.user_id
                   LEFT JOIN push_subscriptions s ON {SESSION_OWNER} AND s.group_id=m.group_id
                   WHERE m.bot_id=? AND m.group_id=?{hidden} ORDER BY b.user_id""",
                (bot_id, group_id),
            ).fetchall()
        return [Binding(**row) for row in rows]

    # ---------- 隐身 ----------
    def set_hidden(self, bot_id: int, user_id: int, hidden: bool) -> None:
        with self.connect() as conn:
            if hidden:
                conn.execute("INSERT OR IGNORE INTO hidden_users VALUES (?, ?)", (bot_id, user_id))
            else:
                conn.execute("DELETE FROM hidden_users WHERE bot_id=? AND user_id=?", (bot_id, user_id))

    def is_hidden(self, bot_id: int, user_id: int) -> bool:
        with self.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM hidden_users WHERE bot_id=? AND user_id=?", (bot_id, user_id)
            ).fetchone() is not None

    def is_member(self, bot_id: int, group_id: int, user_id: int) -> bool:
        with self.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM members WHERE bot_id=? AND group_id=? AND user_id=?",
                (bot_id, group_id, user_id),
            ).fetchone() is not None

    # ---------- 群周报 / 群日报 ----------
    def set_report(self, bot_id: int, group_id: int, kind: str, enabled: bool) -> None:
        """kind 是 weekly 或 daily。"""
        column = _report_column(kind)
        with self.connect() as conn:
            conn.execute(
                f"""INSERT INTO group_settings (bot_id, group_id, {column}) VALUES (?, ?, ?)
                   ON CONFLICT (bot_id, group_id) DO UPDATE SET {column}=excluded.{column}""",
                (bot_id, group_id, int(enabled)),
            )

    def report_enabled(self, bot_id: int, group_id: int, kind: str) -> bool:
        column = _report_column(kind)
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT {column} FROM group_settings WHERE bot_id=? AND group_id=?", (bot_id, group_id)
            ).fetchone()
        return bool(row and row[column])

    def report_groups(self, kind: str) -> list[tuple[int, int, str]]:
        """开了这种报告的群：(bot_id, group_id, 上次发的周期编号)。"""
        column = _report_column(kind)
        last = REPORT_COLUMNS[kind]
        with self.connect() as conn:
            rows = conn.execute(f"SELECT bot_id, group_id, {last} FROM group_settings WHERE {column}=1").fetchall()
        return [(row["bot_id"], row["group_id"], row[last]) for row in rows]

    def mark_report(self, bot_id: int, group_id: int, kind: str, period: str) -> None:
        last = REPORT_COLUMNS[kind]
        with self.connect() as conn:
            conn.execute(
                f"UPDATE group_settings SET {last}=? WHERE bot_id=? AND group_id=?", (period, bot_id, group_id)
            )

    # ---------- 群里关掉的指令 ----------
    def disabled_commands(self, bot_id: int, group_id: int) -> set[str]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT disabled FROM group_settings WHERE bot_id=? AND group_id=?", (bot_id, group_id)
            ).fetchone()
        return {name for name in (row["disabled"] if row else "").split(",") if name}

    def set_disabled(self, bot_id: int, group_id: int, commands: set[str]) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO group_settings (bot_id, group_id, disabled) VALUES (?, ?, ?)
                   ON CONFLICT (bot_id, group_id) DO UPDATE SET disabled=excluded.disabled""",
                (bot_id, group_id, ",".join(sorted(commands))),
            )

    # ---------- 诊断 ----------
    def stats(self) -> dict[str, int]:
        """各表的行数，诊断指令用；不含任何凭证。"""
        queries = {
            "bindings": "SELECT COUNT(*) FROM bindings",
            "push": f"SELECT COUNT(*) FROM bindings b WHERE EXISTS (SELECT 1 FROM push_subscriptions s WHERE {SESSION_OWNER})",
            "subscriptions": "SELECT COUNT(*) FROM push_subscriptions",
            "hidden": "SELECT COUNT(*) FROM hidden_users",
            "matches": "SELECT COUNT(*) FROM matches",
            "comments": "SELECT COUNT(*) FROM comments",
            "weekly": "SELECT COUNT(*) FROM group_settings WHERE weekly=1",
            "daily": "SELECT COUNT(*) FROM group_settings WHERE daily=1",
        }
        with self.connect() as conn:
            return {key: int(conn.execute(sql).fetchone()[0]) for key, sql in queries.items()}


def _report_column(kind: str) -> str:
    if kind not in REPORT_COLUMNS:
        raise ValueError(f"未知的群报告类型：{kind}")
    return kind


def end_time(record: dict) -> int:
    try:
        timestamp = int(record.get("gameEndTs") or 0)
        return timestamp // 1000 if timestamp > 10**12 else timestamp
    except (ValueError, TypeError):
        return 0


def record_key(record: dict) -> str:
    return str(record.get("id") or record.get("sceneId") or end_time(record))
