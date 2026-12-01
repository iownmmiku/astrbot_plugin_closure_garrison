from dataclasses import dataclass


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
        try:
            hour = int(config.get("weekly_hour", 10))
        except (TypeError, ValueError):
            hour = 10
        try:
            daily = max(0, int(config.get("ai_comment_daily_limit", 30)))
        except (TypeError, ValueError):
            daily = 30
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
            ai_comment_daily_limit=daily,
            weekly_hour=min(23, max(0, hour)),
        )
