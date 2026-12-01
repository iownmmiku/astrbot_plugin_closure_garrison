from __future__ import annotations

from pathlib import Path

from .store import Chat, WeishuStore


def qq_id(value: object) -> int:
    text = str(value)
    if not (text.isascii() and text.isdecimal() and 1 <= len(text) <= 15 and text[0] != "0"):
        raise ValueError("无效的 OneBot QQ 号或群号")
    return int(text)


class AstrStore(WeishuStore):
    """在绑定库之外记住每个群 / 私聊对应的 AstrBot 会话，供后台播报使用。"""

    def __init__(self, directory: Path):
        super().__init__(directory)
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS routes (
                    bot_id INTEGER NOT NULL, kind TEXT NOT NULL,
                    destination_id INTEGER NOT NULL, umo TEXT NOT NULL,
                    PRIMARY KEY (bot_id, kind, destination_id)
                );
            """)

    @staticmethod
    def _route_key(chat: Chat) -> tuple[int, str, int]:
        if chat.group_id is not None:
            return chat.bot_id, "group", chat.group_id
        return chat.bot_id, "private", chat.user_id

    def remember(self, chat: Chat, umo: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO routes VALUES (?, ?, ?, ?)
                ON CONFLICT (bot_id, kind, destination_id) DO UPDATE SET umo=excluded.umo""",
                (*self._route_key(chat), umo),
            )

    def route(self, chat: Chat) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT umo FROM routes WHERE bot_id=? AND kind=? AND destination_id=?",
                self._route_key(chat),
            ).fetchone()
        return row["umo"] if row else None
