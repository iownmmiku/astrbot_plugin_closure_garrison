import re
from dataclasses import dataclass

# 百科里干员的数值、天赋和卫戍效果从这里下载（插件设置里能换成镜像，清空就不下载）
GAMEDATA_URL = "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/"


def _int(config, key: str, default: int, low: int, high: int | None = None) -> int:
    try:
        value = int(config.get(key, default))
    except (TypeError, ValueError):
        value = default
    value = max(low, value)
    return min(high, value) if high is not None else value


def parse_quiet_hours(text) -> tuple[int, int] | None:
    """「0-8」「23~7」「22 至 6」这类写法转成 (开始小时, 结束小时)，结束不含；写错或留空返回 None。"""
    match = re.fullmatch(r"\s*(\d{1,2})\s*(?:-|~|～|－|—|到|至)\s*(\d{1,2})\s*", str(text or ""))
    if not match:
        return None
    start, end = int(match[1]), int(match[2]) % 24
    if start > 23 or int(match[2]) > 24 or start == end:
        return None
    return start, end


@dataclass(frozen=True)
class AppSettings:
    weishu_proxy_url: str
    weishu_poll_seconds: int
    weishu_max_push: int
    weishu_push_default: bool
    weishu_qr_timeout: int
    weishu_admin_ids: tuple[int, ...]
    show_emote: bool = True
    ai_comment: bool = True
    ai_comment_provider: str = ""
    ai_comment_scope: str = "全部对局"
    ai_comment_daily_limit: int = 30
    weekly_hour: int = 10
    daily_hour: int = 23
    quiet_hours: tuple[int, int] | None = None
    gamedata_url: str = ""

    @classmethod
    def from_config(cls, config):
        raw_admins = config.get("admin_ids") or ""
        if isinstance(raw_admins, str):
            raw_admins = raw_admins.replace("，", ",").split(",")
        admins = tuple(
            int(value)
            for entry in raw_admins
            if (value := str(entry).strip()).isascii() and value.isdecimal()
        )
        return cls(
            weishu_proxy_url=str(config.get("proxy") or "").strip(),
            weishu_poll_seconds=max(120, int(config.get("poll_interval_seconds") or 300)),
            weishu_max_push=max(1, int(config.get("max_push_per_round") or 3)),
            weishu_push_default=bool(config.get("push_enabled_default", False)),
            weishu_qr_timeout=max(30, int(config.get("qr_timeout_seconds") or 100)),
            weishu_admin_ids=admins,
            show_emote=bool(config.get("show_emote", True)),
            ai_comment=bool(config.get("ai_comment", True)),
            ai_comment_provider=str(config.get("ai_comment_provider") or "").strip(),
            ai_comment_scope=str(config.get("ai_comment_scope") or "全部对局"),
            ai_comment_daily_limit=_int(config, "ai_comment_daily_limit", 30, 0),
            weekly_hour=_int(config, "weekly_hour", 10, 0, 23),
            daily_hour=_int(config, "daily_hour", 23, 0, 23),
            quiet_hours=parse_quiet_hours(config.get("push_quiet_hours")),
            gamedata_url=str(config.get("gamedata_url", GAMEDATA_URL) or "").strip(),
        )
