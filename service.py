from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path

import httpx
import qrcode
from astrbot.api import logger

from . import analysis, assets, gamedata, timing, wiki
from .analysis import GAME_TIMEZONE
from .bonds import core_bonds
from .gamedata import GameData
from .insight_cards import GarrisonCards
from .renderer import _boss_names, release_fonts
from .settings import AppSettings
from .skland import SklandAuthError, SklandClient, SklandError, qr_finish, qr_poll, qr_start
from .store import Binding, Chat, WeishuStore, end_time, record_key

HELP_TITLE = "可露希尔的卫戍终端（群里用唤醒词开头或 @机器人）"
HELP_SECTIONS = (
    ("个人", (
        ("/卫戍 绑定", "在当前会话获取森空岛登录二维码"),
        ("/卫戍 查询", "本赛季统计：奖杯走势、对局日历、成就"),
        ("/卫戍 战绩 [场数]", "最近战绩，默认 10 场"),
        ("/卫戍 对局 [序号]", "单局详情和高光，1 为最近一局"),
        ("/卫戍 分析 [单人/协同] [7天]", "分队、盟约、干员各自的胜率和平均回合"),
        ("/卫戍 阵容 [单人/协同] [7天]", "从赢下的局里归纳拿手阵容"),
        ("/卫戍 干员", "干员图鉴和本命干员"),
        ("/卫戍 名片", "适合分享的博士名片"),
        ("/卫戍 状态", "绑定、播报和隐身状态"),
        ("/卫戍 隐身 开/关", "不出现在任何群的排行、周报、日报和对比里"),
        ("/卫戍 解绑", "解除绑定（连本地存档一起删）或取消扫码"),
    )),
    ("资料", (
        ("/卫戍 百科 名字", "查盟约、干员、装备、分队的资料"),
    )),
    ("群里", (
        ("/卫戍 排行 [奖杯/最高/胜率/场次/击杀/本周]", "本群排行榜"),
        ("/卫戍 对比 @群友", "两人数据对比，也可以写昵称"),
        ("/卫戍 周报 [上周]", "本群周报"),
        ("/卫戍 日报", "本群今天的战况"),
        ("/卫戍 周报 开/关、日报 开/关", "自动发周报、日报（群管理）"),
        ("/卫戍 禁用 指令、启用 指令", "在本群关掉或打开某个指令（群管理）"),
    )),
    ("播报", (
        ("/卫戍 推送 开/关", "在当前会话订阅新对局播报，带高光、排名变化和点评"),
        ("/卫戍 帮助 文字", "纯文字版帮助"),
    )),
)
HELP = HELP_TITLE + "\n" + "\n".join(f"{cmd} · {desc}" for _, rows in HELP_SECTIONS for cmd, desc in rows)
UNBOUND = "尚未绑定，请发送 /卫戍 绑定。"
EXPIRED = "森空岛凭证已失效，请先 /卫戍 解绑，再 /卫戍 绑定。"
EXPIRED_PUSH = "你的森空岛凭证已失效，新对局播报已暂停。请先 /卫戍 解绑，再 /卫戍 绑定，然后发 /卫戍 推送 开 恢复播报。"
GROUP_ONLY = "这个指令只能在群里用。"
TIMEOUT = "森空岛响应超时，请稍后再试。"
OFFLINE = "连不上森空岛，请检查网络或插件设置里的代理后再试。"
INTERNAL = "插件内部出错了，请管理员查看 AstrBot 日志。"
ALIASES = {
    "help": "帮助",
    "bind": "绑定",
    "unbind": "解绑",
    "info": "状态",
    "push": "推送",
    "统计": "查询",
    "stats": "查询",
    "history": "战绩",
    "match": "对局",
    "detail": "对局",
    "干员图鉴": "干员",
    "图鉴": "干员",
    "rank": "排行",
    "排行榜": "排行",
    "排名": "排行",
    "vs": "对比",
    "pk": "对比",
    "weekly": "周报",
    "calibrate": "校准",
    "查战绩": "查",
    "看战绩": "查",
    "看统计": "查统计",
    "统计别人": "查统计",
    "绑定用户": "用户",
    "用户列表": "用户",
    "analysis": "分析",
    "数据": "分析",
    "lineup": "阵容",
    "拿手阵容": "阵容",
    "card": "名片",
    "profile": "名片",
    "wiki": "百科",
    "查资料": "百科",
    "daily": "日报",
    "hide": "隐身",
    "disable": "禁用",
    "enable": "启用",
    "diag": "诊断",
}
GROUP_ADMIN = "这个设置只有群主、群管理员或插件管理员能改。"
NO_MEMBERS = "本群还没有绑定后用过 /卫戍 指令的博士。"
# 群管理可以在本群关掉的指令（帮助、绑定、解绑、状态、隐身、禁用 / 启用 不能关）
DISABLEABLE = ("查询", "战绩", "对局", "分析", "阵容", "干员", "名片", "百科", "排行", "对比", "周报", "日报", "推送", "校准")
PERSONAL = {"查询", "战绩", "对局", "状态", "推送", "干员", "对比", "校准", "分析", "阵容", "名片"}
# 只在好友私聊里给插件管理员用的指令
ADMIN_COMMANDS = {"查", "查统计", "用户", "诊断"}
# 日志里只写认得的指令名，别的一律记「其他」（不把用户随手打的字写进日志）
KNOWN_COMMANDS = (
    set(DISABLEABLE) | PERSONAL | set(wiki.KIND_WORDS)
    | {"帮助", "绑定", "解绑", "隐身", "禁用", "启用"} | ADMIN_COMMANDS
)
# 打错子指令时拿来比对的词：大家能用的指令名和别名，对应到指令名（管理员指令不猜）
SUGGESTABLE = {
    word: ALIASES.get(word, word)
    for word in (*KNOWN_COMMANDS, *ALIASES)
    if ALIASES.get(word, word) in KNOWN_COMMANDS - ADMIN_COMMANDS
}
SUGGEST_CUTOFF = 0.5  # 「战技」和「战绩」正好 0.5：两个字的指令打错一个字也能猜到


def suggest(word: str) -> list[str]:
    """打错的子指令最像哪个指令；几个一样像就都给（最多 3 个），都不像是空列表。"""
    scores: dict[str, float] = {}
    for candidate, command in SUGGESTABLE.items():
        score = SequenceMatcher(None, word, candidate).ratio()
        if score >= SUGGEST_CUTOFF:
            scores[command] = max(score, scores.get(command, 0.0))
    if not scores:
        return []
    best = max(scores.values())
    return sorted(command for command, score in scores.items() if score == best)[:3]


def unknown_command(word: str) -> str:
    """没有这个子指令时的回复：猜得到就问是不是想用那个，猜不到就给纯文字帮助。"""
    guesses = suggest(word)
    if not guesses:
        return HELP
    options = [f"/卫戍 {command}" for command in guesses]
    which = options[0] if len(options) == 1 else "、".join(options[:-1]) + " 还是 " + options[-1]
    return f"没有「{word}」这个指令，是想用 {which} 吗？发送 /卫戍 帮助 查看全部指令。"


WIKI_HINT = (
    "发送 /卫戍 百科 名字，比如 /卫戍 百科 灵巧；"
    "也可以写 /卫戍 盟约 名字、/卫戍 干员 名字、/卫戍 装备 名字、/卫戍 分队 名字。"
)
RANK_KEYS = {"奖杯": "奖杯", "当前": "奖杯", "最高": "最高奖杯", "胜率": "胜率", "场次": "场次", "击杀": "平均击杀", "本周": "本周场次"}
ON = {"开", "开启", "on", "1", "true"}
OFF = {"关", "关闭", "off", "0", "false"}
COMMENT_SYSTEM = (
    "你是罗德岛的大开发者可露希尔，卫戍协议模拟系统就是你做的。博士刚打完一局，"
    "你在终端上给他留一句点评。用你的口吻：自信、爱开玩笑、偶尔顺带推销一下自己的系统。"
    "只写一句中文，15 到 30 个字；抓住这局最有意思的一点，不要复述全部数据；"
    "不要表情符号、引号和前缀。"
)
Send = Callable[..., Awaitable[None]]  # (会话, 文字, 图片, mention=群里要 @ 的 QQ 号)
Commenter = Callable[[str | None, str, str], Awaitable[str | None]]
BOSS_NAMES = _boss_names()
QUERY_REUSE_SECONDS = 30  # 连着发几条查询指令时复用刚拉到的战绩
KEEP_SEASONS = 2  # 本地存档保留最近几个赛季
CLEANUP_SECONDS = 86400  # 图片缓存和旧播报记录每天清理一次（插件启动后第一轮轮询时先清一次）
RESOURCE_TTL = 600  # 赛季资源对所有人一样，这么久内不重复向森空岛要
GIVE_UP_SECONDS = 2 * 3600  # 播报 / 免打扰汇总 / 群报告连续发不出去这么久就放弃这一条，不再每轮重新出图重试
REPORT_PATIENCE = 1800  # 自动周报 / 日报遇到森空岛拉不到时，先等后面几轮再试；过了这么久还不行就用存档发
COMMENT_HIGHLIGHT_ONLY = "只点评有高光的对局"
COMMENT_WAIT = 8  # 点评最多等几秒，等不到就用固定台词（同时在下载素材，一般不额外拖慢出图）
COMMENT_PAUSE = 30 * 60  # 模型不存在、没权限、找不到这类自己好不了的错误：这么久内不再调用
COMMENT_STRIKES = 3  # 连续这么多次超时或出错……
COMMENT_STRIKE_PAUSE = 10 * 60  # ……就歇这么久
_LASTING_STATUS = {401, 403, 404}
_LASTING_ERRORS = {"NotFoundError", "PermissionDeniedError", "AuthenticationError", "ProviderNotFoundError"}
POLL_CONCURRENCY = 3
GROUP_CONCURRENCY = 3  # 群指令同时拉几个人的战绩
AVATAR_DAYS = 1  # 玩家头像地址多久重新问一次森空岛
AVATAR_WAIT = 4  # 问头像最多等几秒，等不到就用上次的，不为一张头像拖住整张卡
AVATAR_RETRY = 600  # 没问到之后这么久内不再问


def _plugin_version() -> str:
    try:
        text = Path(__file__).with_name("metadata.yaml").read_text(encoding="utf-8")
    except OSError:
        return "?"
    match = re.search(r"^version:\s*(\S+)", text, re.M)
    return match[1] if match else "?"


PLUGIN_VERSION = _plugin_version()


def in_order(names) -> list[str]:
    """按 DISABLEABLE 的顺序列出指令名。"""
    return [name for name in DISABLEABLE if name in names]


def fmt_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, GAME_TIMEZONE).strftime("%m-%d %H:%M") if timestamp else "暂无"


def number(value: str, default: int, maximum: int | None = None) -> int:
    try:
        n = max(1, int(value))
    except ValueError:
        n = default
    return min(maximum, n) if maximum else n


def short_name(nickname: str) -> str:
    return nickname.split("#")[0] or nickname


class CommentError(Exception):
    """点评模型调用失败，带上是哪个模型，好在日志和诊断里认出来。"""

    def __init__(self, provider: str, cause: BaseException):
        super().__init__(f"{provider}: {type(cause).__name__}")
        self.provider = provider
        self.cause = cause


def lasting_failure(exc: BaseException) -> bool:
    """模型不存在、没权限、凭证不对、AstrBot 里找不到这个模型：等多久都好不了，重试只会拖慢出图。"""
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        status = getattr(exc, "code", None)
    return (isinstance(status, int) and status in _LASTING_STATUS) or type(exc).__name__ in _LASTING_ERRORS


class WeishuService:
    def __init__(
        self,
        settings: AppSettings,
        store: WeishuStore,
        send: Send,
        allowed: Callable[[Chat], bool],
        commenter: Commenter | None = None,
        wake_prefix: Callable[[Chat], str] | None = None,
    ):
        self.settings = settings
        self.store = store
        self._send_raw = send
        self._wake_prefix = wake_prefix
        self.allowed = allowed
        self.commenter = commenter
        self.proxy = settings.weishu_proxy_url
        self.client = SklandClient(self.proxy)
        self.gamedata = GameData(store.path.parent / "gamedata.json", self.proxy, settings.gamedata_url)
        self.pending: dict[tuple[int, int], asyncio.Task] = {}
        self.poller: asyncio.Task | None = None
        self._resource_cache: tuple[float, dict] | None = None
        # 赛季资源也存一份在磁盘上：重启后不用先等森空岛，凭证都失效时百科和帮助卡也能用
        self._resource_file = store.path.parent / "resource.json"
        self._disk_resource: tuple[float, dict] | None = None  # (保存时间, 资源)
        self._disk_loaded = False
        self._resource_digest = ""
        self._resource_lock = asyncio.Lock()
        self._resource_down: tuple[int, httpx.TransportError | None] = (0, None)  # (超时或连不上的次数, 最近一次的错误)
        self._locks: dict[str, asyncio.Lock] = {}
        self._comment_budget: dict[tuple[str, str], int] = {}
        self._comment_pause: dict[str, tuple[float, str, str]] = {}  # 会话或模型 -> (暂停到, 错误类型, 模型)
        self._comment_strikes: dict[str, int] = {}  # 会话或模型 -> 连续失败次数
        self._comment_error: tuple[int, str, str] | None = None  # 最近一次失败：(时间, 错误类型, 模型)
        self._health: dict[str, tuple[int, str]] = {}  # uid -> (时间, 最近一次拉取出的错)，拉取成功就清掉
        self._avatar_failed: dict[str, float] = {}  # uid -> 上次没问到头像的时间（monotonic）
        self._notices: list[tuple[Binding, Chat]] = []  # 待发的凭证失效提醒（免打扰时段先攒着）
        self._failing: dict[tuple, float] = {}  # 发不出去的播报 / 报告 -> 第一次失败的时间
        self._send_errors: dict[str, tuple[int, str, int]] = {}  # 会话 -> (最近一次失败时间, 错误类型, 已放弃几条)
        self._last_cleanup: tuple[int, int, int, int] | None = None  # (时间, 删掉的图片张数, 字节数, 播报记录条数)

    # ---------- 指令前缀 ----------
    def prefix(self, chat: Chat) -> str:
        """这个会话的 AstrBot 唤醒词（有多个时取第一个），回复和卡片里的指令按它写；取不到就用 /。"""
        try:
            prefix = self._wake_prefix(chat) if self._wake_prefix else "/"
        except Exception:  # noqa: BLE001 - 取不到配置就按默认的 / 写
            return "/"
        return prefix if isinstance(prefix, str) and prefix.strip() else "/"

    @staticmethod
    def _swap(text: str, prefix: str) -> str:
        return text.replace("/卫戍", f"{prefix}卫戍") if text and prefix != "/" else text

    def localize(self, chat: Chat, text: str) -> str:
        """把文字里的 /卫戍 换成这个会话实际的唤醒词，比如唤醒词是 + 时写成 +卫戍。"""
        return self._swap(text, self.prefix(chat))

    async def send(self, chat: Chat, text: str, png: bytes | None, mention: int | None = None):
        await self._send_raw(chat, self.localize(chat, text), png, mention=mention)

    # ---------- 主动发送失败 ----------
    @staticmethod
    def _where(chat: Chat) -> str:
        return f"群 {chat.group_id}" if chat.group_id is not None else f"私聊 {chat.user_id}"

    def _send_failed(self, key: tuple, chat: Chat, what: str, exc: Exception) -> bool:
        """播报、汇总、群报告发不出去（比如机器人被踢出群）时调用：记给 /卫戍 诊断 看；
        同一条连续失败超过 GIVE_UP_SECONDS 就返回 True，调用方把它记为已发，不再每轮重新出图重试。"""
        now = time.time()
        first = self._failing.setdefault(key, now)
        give_up = now - first >= GIVE_UP_SECONDS
        where = self._where(chat)
        dropped = self._send_errors.get(where, (0, "", 0))[2] + (1 if give_up else 0)
        self._send_errors[where] = (int(now), type(exc).__name__, dropped)
        if give_up:
            self._failing.pop(key, None)
        logger.warning(
            "卫戍%s%s (%s)", what, "一直发不出去，已放弃这一条" if give_up else "发送失败", type(exc).__name__
        )
        return give_up

    def _send_ok(self, key: tuple, chat: Chat) -> None:
        self._failing.pop(key, None)
        self._send_errors.pop(self._where(chat), None)

    def start(self):
        if self.poller is None:
            self.poller = asyncio.create_task(self._poll_loop())

    async def stop(self):
        tasks = list(self.pending.values())
        if self.poller is not None:
            tasks.append(self.poller)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()
        self.poller = None
        await self.gamedata.close()
        await self.client.close()
        release_fonts()

    @staticmethod
    def _scene(chat: Chat) -> str:
        return "群聊" if chat.group_id is not None else "临时会话" if chat.temporary_group else "私聊"

    async def handle(self, chat: Chat, text: str, mentions: tuple[int, ...] = ()):
        if not self.allowed(chat):
            return
        started = time.perf_counter()
        parts = text.split()
        command = parts[0].lower() if parts else "帮助"
        command = ALIASES.get(command, command)
        outcome = "无回复"
        with timing.measure() as phases:
            try:
                try:
                    reply, image = await self._command(chat, command, parts[1:], mentions)
                except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
                    reply, image = self._error_text(exc), None
                    outcome = f"出错（{type(exc).__name__}）"
                if (reply or image) and self.allowed(chat):
                    with timing.phase("发送"):  # 图片经 OneBot 传给 QQ，图大、网慢时这段最长
                        await self.send(chat, reply, image)
                    if outcome == "无回复":
                        outcome = "出图" if image else "文字"
                elif command == "绑定" and chat.owner in self.pending:
                    outcome = "开始扫码"  # 二维码和绑定结果由后台发，结果另记一行「卫戍绑定」
            except Exception as exc:
                outcome = f"回复发送失败（{type(exc).__name__}）"
                raise
            finally:
                # 每条指令一行：指令名、场景、结果、耗时（以及慢在哪一段）。不记 QQ 号、参数和消息内容
                detail = phases.summary()
                logger.info(
                    "卫戍指令 %s · %s · %s · %.0f ms%s",
                    command if command in KNOWN_COMMANDS else "其他",
                    self._scene(chat),
                    outcome,
                    (time.perf_counter() - started) * 1000,
                    f"（{detail}）" if detail else "",
                )

    @staticmethod
    def _classify(exc: Exception) -> str | None:
        """认得的错误翻成一句话；不认得的返回 None。"""
        if isinstance(exc, SklandAuthError):
            return EXPIRED
        if isinstance(exc, httpx.TimeoutException):
            return TIMEOUT
        if isinstance(exc, httpx.TransportError):
            return OFFLINE
        if isinstance(exc, httpx.HTTPStatusError):
            return f"森空岛暂时不可用（HTTP {exc.response.status_code}），请稍后再试。"
        if isinstance(exc, SklandError):
            return f"森空岛返回错误：{exc}。请稍后再试。"
        return None

    @classmethod
    def _error_text(cls, exc: Exception) -> str:
        """把异常翻成用户看得懂的一句话；意料之外的错误带堆栈写进日志。"""
        text = cls._classify(exc)
        if text is None:
            logger.warning("卫戍指令处理失败 (%s)", type(exc).__name__, exc_info=exc)
            return INTERNAL
        return text

    def _is_group_admin(self, chat: Chat) -> bool:
        return chat.role in {"owner", "admin"} or chat.user_id in self.settings.weishu_admin_ids

    def _is_plugin_admin(self, chat: Chat) -> bool:
        """好友私聊里的管理指令：AstrBot 管理员或插件设置 admin_ids 里的人。"""
        return chat.role == "admin" or chat.user_id in self.settings.weishu_admin_ids

    async def _command(self, chat: Chat, command: str, args: list[str], mentions=()):
        if chat.temporary_group and command not in {"帮助", "绑定", "解绑"}:
            return "临时私聊支持绑定、解绑和帮助。查询战绩或设置推送请回到群里。", None
        if command == "帮助":
            if args and args[0] in {"文字", "text"}:
                return HELP, None
            return await self._help_card(chat)
        if command in ADMIN_COMMANDS:
            if chat.group_id or chat.temporary_group or not self._is_plugin_admin(chat):
                return "仅限授权管理员在私聊中使用。", None
            if command == "诊断":
                return await self._diagnose(chat), None
            return await self._admin_query(chat, command, args)
        # 「干员」不带参数是个人干员图鉴，带名字就是查百科；「盟约 / 装备 / 分队 名字」也是查百科
        wiki_kind = wiki.KIND_WORDS.get(command) if (command != "干员" or args) else None
        canonical = "百科" if wiki_kind or command == "百科" else command
        if chat.group_id is not None and canonical in self.store.disabled_commands(chat.bot_id, chat.group_id):
            return f"本群已关闭「{canonical}」指令，群管理可以发送 /卫戍 启用 {canonical}。", None
        if command in {"禁用", "启用"}:
            return self._switch_commands(chat, command, args), None
        if canonical == "百科":
            return await self._wiki(chat, " ".join(args), wiki_kind)
        if command in {"排行", "周报", "日报"}:
            if chat.group_id is None:
                return GROUP_ONLY, None
            if command == "排行":
                return await self._rank(chat, args[0] if args else "")
            return await self._report_command(chat, command, args[0].lower() if args else "")
        if command == "隐身":
            return self._hide(chat, args[0].lower() if args else ""), None
        binding = self.store.get(chat)
        if command == "绑定":
            if binding:
                return "你已绑定 " + binding.nickname + "。换号请先 /卫戍 解绑。", None
            if chat.owner in self.pending:
                return "已有二维码等待扫码。发送 /卫戍 解绑 可以取消。", None
            self.pending[chat.owner] = asyncio.create_task(self._login(chat))
            return "", None
        if command == "解绑":
            pending = self.pending.pop(chat.owner, None)
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            if binding:
                self.store.remove(chat)
                self.store.forget_uid(binding.uid)
                self.client.drop_token(binding.cred)
                return "已解绑卫戍协议账号，本地存档也已删除。", None
            return ("已取消本次扫码绑定。" if pending else UNBOUND), None
        if command not in PERSONAL:
            return unknown_command(command), None
        if binding is None:
            return UNBOUND, None
        arg = args[0] if args else ""
        if command == "推送":
            return self._toggle(chat, binding, arg.lower()), None
        if command == "状态":
            return self._status(chat, binding), None
        if command == "对比":
            if chat.group_id is None:
                return GROUP_ONLY, None
            return await self._compare(chat, binding, args, mentions)
        if command == "校准":
            _, _, records, _ = await self._records(binding, QUERY_REUSE_SECONDS)
            return analysis.calibration(records, BOSS_NAMES), None
        if command in {"分析", "阵容"}:
            scope, unknown = analysis.parse_scope(args)
            if unknown:
                return (
                    f"看不懂「{unknown[0]}」。可以写 单人、协同、7天、30天，例如 /卫戍 {command} 单人 7天。"
                ), None
            return await self._query(binding, command, "", chat=chat, scope=scope)
        return await self._query(binding, command, arg, chat=chat)

    def _status(self, chat: Chat, binding: Binding) -> str:
        groups = ""
        if chat.group_id is not None:
            weekly = self.store.report_enabled(chat.bot_id, chat.group_id, "weekly")
            daily = self.store.report_enabled(chat.bot_id, chat.group_id, "daily")
            groups = f" · 本群周报{'开启' if weekly else '关闭'} · 日报{'开启' if daily else '关闭'}"
        quiet = self.settings.quiet_hours
        return (
            f"{binding.nickname}（{binding.channel}） · UID {binding.uid}\n"
            f"赛季 {binding.season or '暂无'} · 播报{'开启' if binding.push else '关闭'}{groups}\n"
            f"上次播报 {fmt_time(binding.last_push)} · 轮询间隔 {self.settings.weishu_poll_seconds} 秒"
            + (f" · 免打扰 {quiet[0]}-{quiet[1]} 点" if quiet else "")
            + f"\n隐身{'开启' if self.store.is_hidden(chat.bot_id, chat.user_id) else '关闭'}"
        )

    def _hide(self, chat: Chat, arg: str) -> str:
        if arg in ON:
            self.store.set_hidden(chat.bot_id, chat.user_id, True)
            return "已开启隐身：你不会出现在任何群的排行、周报、日报、对比和排名播报里；自己的查询和播报照常。"
        if arg in OFF:
            self.store.set_hidden(chat.bot_id, chat.user_id, False)
            return "已关闭隐身。"
        state = "开启" if self.store.is_hidden(chat.bot_id, chat.user_id) else "关闭"
        return f"隐身目前{state}。发送 /卫戍 隐身 开 或 /卫戍 隐身 关。"

    def _switch_commands(self, chat: Chat, command: str, args: list[str]) -> str:
        if chat.group_id is None:
            return GROUP_ONLY
        if not self._is_group_admin(chat):
            return GROUP_ADMIN
        current = self.store.disabled_commands(chat.bot_id, chat.group_id)
        allowed = "、".join(DISABLEABLE)
        if not args:
            listing = "、".join(in_order(current)) if current else "无"
            return f"本群关掉的指令：{listing}\n可以关掉的：{allowed}"
        names = {ALIASES.get(a.lower(), a) for a in args}
        unknown = sorted(names - set(DISABLEABLE))
        if unknown:
            return f"「{unknown[0]}」不能关。可以关掉的：{allowed}"
        updated = current | names if command == "禁用" else current - names
        self.store.set_disabled(chat.bot_id, chat.group_id, updated)
        verb = "关掉" if command == "禁用" else "打开"
        return f"已在本群{verb}：{'、'.join(in_order(names))}。现在关掉的：{'、'.join(in_order(updated)) or '无'}"

    async def _login(self, chat: Chat):
        started = time.monotonic()
        outcome = "已取消"  # 解绑取消了扫码、或者插件停了
        try:
            try:
                scan = await qr_start(self.proxy)
                qr = BytesIO()
                qrcode.make(scan["url"]).save(qr, format="PNG")
                if not self.allowed(chat):
                    outcome = "会话不可用"
                    return
                timeout = self.settings.weishu_qr_timeout
                async with asyncio.timeout(timeout):
                    await self.send(
                        chat,
                        f"QQ {chat.user_id} 发起了绑定，请本人用森空岛 App 扫码。"
                        f"扫码角色将绑定到此 QQ，二维码 {timeout} 秒内有效。",
                        qr.getvalue(),
                    )
                    while True:
                        try:
                            code = await qr_poll(scan["scan_id"], self.proxy)
                        except httpx.TransportError:
                            code = ""
                        if code:
                            break
                        await asyncio.sleep(2)
                auth = await qr_finish(code, self.proxy)
                cred = auth["cred"]
                role = await self.client.get_arknights_binding(cred)
                if not self.allowed(chat):
                    outcome = "会话不可用"
                    return
                friend = chat.group_id is None and chat.temporary_group is None
                push = friend and self.settings.weishu_push_default
                self.store.save(
                    Binding(
                        bot_id=chat.bot_id,
                        user_id=chat.user_id,
                        cred=cred,
                        uid=role["uid"],
                        nickname=role["nickname"],
                        channel=role["channel"],
                        season="",
                        friend=friend,
                        push=push,
                        push_group=None,
                        since=int(time.time()),
                        revision=time.time_ns(),
                    )
                )
                result = (
                    f"绑定成功 · QQ {chat.user_id} → {role['nickname']}（{role['channel']}）\n"
                    + self._bound_hint(chat, push)
                )
                outcome = "绑定成功"
            except TimeoutError:
                result = "二维码已过期，请重新发送 /卫戍 绑定。"
                outcome = "二维码过期"
            except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
                logger.warning("卫戍扫码绑定失败 (%s)", type(exc).__name__)
                result = "绑定失败，请确认森空岛账号已关联明日方舟角色，再发送 /卫戍 绑定。"
                outcome = f"失败（{type(exc).__name__}）"
            if self.allowed(chat):
                await self.send(chat, result, None)
        except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
            logger.warning("卫戍绑定结果发送失败 (%s)", type(exc).__name__)
        finally:
            if self.pending.get(chat.owner) is asyncio.current_task():
                self.pending.pop(chat.owner, None)
            # 指令那行只写「开始扫码」，扫码的结果记在这里。同样不记 QQ 号
            logger.info("卫戍绑定 · %s · %s · %.0f 秒", self._scene(chat), outcome, time.monotonic() - started)

    @staticmethod
    def _bound_hint(chat: Chat, push: bool) -> str:
        """绑定成功后告诉人接下来能做什么；临时会话里用不了查询和推送，要回群里发。"""
        if push:
            return "新对局播报已开启。发送 /卫戍 查询 查看赛季统计。"
        where = "回到群里发送" if chat.temporary_group is not None else "发送"
        return f"{where} /卫戍 查询 查看赛季统计；发送 /卫戍 推送 开，打完新对局会自动播报到那个会话。"

    def _toggle(self, chat: Chat, binding: Binding, arg: str) -> str:
        if arg in ON:
            if not binding.push or binding.push_group != chat.group_id:
                self.store.save(
                    replace(
                        binding,
                        push=True,
                        push_group=chat.group_id,
                        since=int(time.time()),
                        revision=time.time_ns(),
                    )
                )
            return "已开启，新对局只播报到当前会话。"
        if arg in OFF:
            self.store.save(replace(binding, push=False, push_group=None, revision=time.time_ns()))
            return "已关闭新对局播报。"
        return "发送 /卫戍 推送 开 或 /卫戍 推送 关。"

    async def _admin_query(self, chat: Chat, command: str, args: list[str]):
        users = self.store.list_users(chat.bot_id)
        if command == "用户" or not args:
            listing = "\n".join(f"{b.user_id} · {b.nickname} · UID {b.uid}" for b in users)
            return "已绑定用户\n" + (listing or "暂无绑定"), None
        target = args[0]
        matches = [b for b in users if target in (str(b.user_id), b.uid, b.nickname)]
        if not matches:
            matches = [b for b in users if target in b.nickname or target in b.uid]
        if len(matches) != 1:
            return "未找到唯一的绑定，请使用完整昵称#编号或 QQ 号。", None
        return await self._query(
            matches[0],
            "查询" if command == "查统计" else "战绩",
            args[1] if len(args) > 1 else "",
            admin=True,
        )

    # ---------- 数据 ----------
    async def _resource(self, b: Binding) -> dict:
        """赛季资源（干员、装备、盟约、背景图）对所有人一样，缓存 RESOURCE_TTL 秒；
        刚重启时磁盘上那份够新就直接用。"""
        failures = self._resource_down[0]
        async with self._resource_lock:
            now = time.monotonic()
            if self._resource_cache and now - self._resource_cache[0] < RESOURCE_TTL:
                return self._resource_cache[1]
            stored = self._stored_resource() if self._resource_cache is None else None
            if stored and 0 <= time.time() - stored[0] < RESOURCE_TTL:
                self._resource_cache = (now - (time.time() - stored[0]), stored[1])
                return stored[1]
            if self._resource_down[0] > failures:
                raise self._resource_down[1]  # 排队时前一个人刚超时，不再接着等一遍
            try:
                resource = await self.client.get_garrison_resource(b.cred, b.uid)
            except httpx.TransportError as exc:
                self._resource_down = (self._resource_down[0] + 1, exc)
                raise
            self._resource_cache = (time.monotonic(), resource)
            if (resource.get("versionInfo") or {}).get("seasonId"):
                await asyncio.to_thread(self._save_resource, resource)
            return resource

    def _stored_resource(self) -> tuple[float, dict] | None:
        """磁盘上的赛季资源：(保存时间, 资源)，没有或读不了是 None。"""
        if not self._disk_loaded:
            self._disk_loaded = True
            try:
                raw = self._resource_file.read_text(encoding="utf-8")
                resource = json.loads(raw)
                if isinstance(resource, dict) and (resource.get("versionInfo") or {}).get("seasonId"):
                    self._disk_resource = (self._resource_file.stat().st_mtime, resource)
                    self._resource_digest = hashlib.sha256(raw.encode()).hexdigest()
            except (OSError, ValueError):
                self._disk_resource = None
        return self._disk_resource

    def _save_resource(self, resource: dict) -> None:
        """存到磁盘；内容和上次一样就只更新修改时间（它就是保存时间）。"""
        self._stored_resource()
        raw = json.dumps(resource, ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(raw.encode()).hexdigest()
        try:
            if digest == self._resource_digest and self._resource_file.exists():
                os.utime(self._resource_file)
            else:
                fd, name = tempfile.mkstemp(dir=self._resource_file.parent, suffix=".json")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as out:
                        out.write(raw)
                    os.replace(name, self._resource_file)
                finally:
                    Path(name).unlink(missing_ok=True)
                self._resource_digest = digest
            self._disk_resource = (time.time(), resource)
        except OSError as exc:
            logger.info("卫戍赛季资源存盘失败 (%s)", type(exc).__name__)

    def _cached_resource(self) -> dict:
        """手上最新的一份赛季资源（不联网）：内存里的，没有就用磁盘上的，都没有是空字典。"""
        if self._resource_cache:
            return self._resource_cache[1]
        stored = self._stored_resource()
        return stored[1] if stored else {}

    async def _records(self, b: Binding, max_age: int = 0, *, reserve: Callable[[Binding], bool] | None = None):
        """max_age 秒内拉过就直接用存档；同一个角色同时只拉一次，后到的请求等前一次的结果。
        返回 (资源, 赛季, 本赛季全部对局（最近的在前）, 这次是否联网拉取)。"""
        lock = self._locks.setdefault(b.uid, asyncio.Lock())
        async with lock:
            try:
                resource = await self._resource(b)
                season = (resource.get("versionInfo") or {}).get("seasonId") or ""
                if not season:
                    raise SklandError("缺少赛季信息")
                last = self.store.last_fetch(b.uid, season)
                fresh = max_age and last and time.time() - last < max_age
                if fresh or (reserve is not None and not reserve(b)):
                    with timing.phase("存档"):
                        return resource, season, self.store.archived(b.uid, season), False
                fetched = await self.client.get_garrison_history(b.cred, b.uid, season)
            except Exception as exc:
                # 记下来给 /卫戍 诊断 看；原样抛出，由调用方决定怎么提示
                self._health[b.uid] = (int(time.time()), self._classify(exc) or f"内部错误（{type(exc).__name__}）")
                raise
            self._health.pop(b.uid, None)
            with timing.phase("存档"):  # 写入新拉到的对局，再读出本赛季全部对局
                self.store.archive(b.uid, season, fetched, int(time.time()))
                self.store.prune_seasons(b.uid, KEEP_SEASONS)
                return resource, season, self.store.archived(b.uid, season), True

    def _outage(self, exc: Exception) -> str | None:
        """森空岛那边的问题（超时、连不上、返回错误）翻成一句话；凭证失效和插件自己的错误返回 None。"""
        return None if isinstance(exc, SklandAuthError) else self._classify(exc)

    async def _records_or_archive(self, b: Binding, max_age: int):
        """同 _records，但森空岛暂时拉不到、而本地有这个赛季的存档时改用存档。
        返回 (资源, 赛季, 对局, 说明)，说明在用存档时写明原因和存下的时间，平时是空串。
        凭证失效照常抛出：要本人重新绑定才能恢复，不能让人以为一切正常。"""
        try:
            resource, season, records, _ = await self._records(b, max_age)
            return resource, season, records, ""
        except Exception as exc:
            reason = self._outage(exc)
            resource = self._cached_resource()
            season = (resource.get("versionInfo") or {}).get("seasonId") or ""
            records = self.store.archived(b.uid, season) if reason and season else []
            if not records:
                raise
        saved = self.store.last_fetch(b.uid, season)
        when = f" {fmt_time(saved)} " if saved else "之前"
        cause = re.split("[，。]", reason)[0]
        return resource, season, records, f"{cause}，先用{when}存下的战绩。"

    async def _any_resource(self, chat: Chat) -> dict | None:
        """查百科用的赛季资源：缓存还新就直接用；否则借提问者（没绑定就借任意一位已绑定博士）的凭证拉一次。
        没人绑定、或者拉不下来（凭证失效、森空岛连不上）时用手上旧的那份（内存或磁盘），连旧的都没有才报错。"""
        if self._resource_cache and time.monotonic() - self._resource_cache[0] < RESOURCE_TTL:
            return self._resource_cache[1]
        donor = self.store.get(chat) or next(iter(self.store.list_users(chat.bot_id)), None)
        if donor is None:
            return self._cached_resource() or None
        try:
            return await self._resource(donor)
        except Exception:
            if fallback := self._cached_resource():
                return fallback
            raise

    @staticmethod
    def _core(resource: dict):
        """按主盟约归类阵容用的函数（和卡片里的算法一致）。"""
        catalog = {b.get("bondId"): b for b in resource.get("bonds") or ()}
        chars = {c.get("charId"): c for c in resource.get("chars") or ()}
        version = resource.get("versionInfo") or {}
        return lambda record: core_bonds(record, catalog, chars, version)

    async def _history(self, b: Binding):
        """强制拉一次森空岛战绩并存档（轮询用）。"""
        resource, season, records, _ = await self._records(b)
        return resource, season, records

    async def _help_card(self, chat: Chat):
        resource = self._cached_resource()
        prefix = self.prefix(chat)
        sections = [
            (title, [(self._swap(cmd, prefix), self._swap(desc, prefix)) for cmd, desc in rows])
            for title, rows in HELP_SECTIONS
        ]
        try:
            image = await asyncio.to_thread(self._render, "帮助", resource, sections, prefix=prefix)
        except Exception as exc:  # noqa: BLE001 - 帮助卡画不出来就发文字
            logger.warning("卫戍帮助卡渲染失败 (%s)", type(exc).__name__)
            return HELP, None
        return HELP_TITLE + "\n看不到图片时发送 /卫戍 帮助 文字。", image

    async def _prefetch(self, urls) -> None:
        """渲染前并发下载缺的素材；失败只记日志，渲染时会逐张兜底或画占位。"""
        try:
            with timing.phase("素材"):
                await assets.prefetch(self.store.path.parent / "assets", urls, self.proxy)
        except Exception as exc:  # noqa: BLE001
            logger.info("卫戍素材预取失败 (%s)", type(exc).__name__)

    async def _player(self, b: Binding, ask: bool = True) -> dict:
        """卡片上的玩家信息。头像地址过期了就重新问一次，问不到（或 ask=False）用上次的。"""
        url = self.store.avatar(b.uid, AVATAR_DAYS * 86400)
        if url is None:
            failed = self._avatar_failed.get(b.uid)
            if ask and (failed is None or time.monotonic() - failed >= AVATAR_RETRY):
                try:
                    info = await asyncio.wait_for(self.client.get_player_info(b.cred, b.uid), AVATAR_WAIT)
                    url = ((info.get("status") or {}).get("avatar") or {}).get("url") or ""
                    self.store.save_avatar(b.uid, url)
                    self._avatar_failed.pop(b.uid, None)
                except (SklandError, httpx.HTTPError, TimeoutError):
                    self._avatar_failed[b.uid] = time.monotonic()
            if url is None:
                url = self.store.avatar(b.uid, 10**10)
        return {"uid": b.uid, "nickname": b.nickname, "channel": b.channel, "avatar_url": url or None}

    async def _players(self, bindings: list[Binding], skip=()) -> list[dict]:
        """几个人的玩家信息，同时问；skip 里的 uid 刚刚没拉到战绩，不再为头像等一次。"""
        gate = asyncio.Semaphore(GROUP_CONCURRENCY)

        async def one(b: Binding) -> dict:
            async with gate:
                return await self._player(b, ask=b.uid not in skip)

        return list(await asyncio.gather(*(one(b) for b in bindings)))

    def _render(self, kind, resource, *args, prefix: str = "/", **kwargs):
        # 在 to_thread 里跑，分段计时照样记到发起它的指令上；渲染时兜底下载的缺图也算在这段里
        with timing.phase("出图"), httpx.Client(proxy=self.proxy or None, trust_env=False, timeout=5) as client:
            cards = GarrisonCards(self.store.path.parent / "assets", client, resource, self.settings.show_emote)
            cards.prefix = prefix  # 卡片上写的指令前缀（帮助卡、排行卡）
            methods = {
                "查询": cards.render_stats_card,
                "战绩": cards.render_list_card,
                "对局": cards.render_match_card,
                "组队": cards.render_multi_match_card,
                "干员": cards.render_operator_card,
                "排行": cards.render_rank_card,
                "对比": cards.render_compare_card,
                "周报": cards.render_weekly_card,
                "帮助": cards.render_help_card,
                "分析": cards.render_analysis_card,
                "阵容": cards.render_lineup_card,
                "名片": cards.render_profile_card,
                "百科": cards.render_wiki_card,
            }
            return methods[kind](*args, **kwargs)

    @staticmethod
    def _context(record: dict, records: list[dict], season: str) -> tuple[list[str], int]:
        """这局的高光和（如果输了）连败局数。"""
        upto = [r for r in records if end_time(r) <= end_time(record)]
        win, run = analysis.streak(upto)
        return analysis.highlights(record, records, BOSS_NAMES, season), (0 if win else run)

    # ---------- 可露希尔点评 ----------
    def _describe(self, record: dict, resource: dict, season: str, marks) -> str:
        chars = {c.get("charId"): c.get("name") for c in resource.get("chars") or ()}
        bands = {s.get("strategyId"): s for s in resource.get("strategies") or ()}
        band = bands.get(record.get("bandId")) or {}
        squad = []
        for member in record.get("chessSquad") or ():
            char_id = (member.get("chessInfo") or {}).get("charId") or member.get("charId")
            name = chars.get(char_id) or char_id
            squad.append(name + ("（精锐）" if analysis.number(member.get("mergeLevel")) > 0 else ""))
        bosses = [
            analysis.boss_name(BOSS_NAMES, b)[0] for b in record.get("acBossInfo") or () if b.get("isKilled")
        ]
        delta = analysis.trophy_delta(record)
        played = analysis.play_time(record)
        took = f"用时 {played // 60} 分钟" if played is not None else (
            f"开局后中途离开过，{analysis.duration(record) // 3600} 小时后才结算"
        )
        lines = [
            f"结果：{'模拟成功' if analysis.is_win(record) else '模拟中断'}",
            f"模式：{analysis.mode_label(record)}，难度：{analysis.difficulty_detail(record, season)}",
            f"分队：{band.get('initiatorName') or ''} {band.get('name') or ''}".strip(),
            f"阵容：{'、'.join(squad) or '无记录'}",
            f"击杀 {analysis.number(record.get('killCnt'))}，回合 {analysis.number(record.get('passRound'))}，"
            f"{took}，奖杯 {'+' if delta >= 0 else ''}{delta}",
        ]
        if bosses:
            lines.append(f"击败 Boss：{'、'.join(bosses)}")
        if marks:
            lines.append(f"高光：{'，'.join(marks)}")
        return "\n".join(lines)

    async def _comment(self, umo: str | None, uid: str, record: dict, resource: dict, season: str, marks) -> str:
        if not (self.settings.ai_comment and self.commenter):
            return ""
        key = record_key(record)
        cached = self.store.comment(uid, key)
        if cached:
            return cached
        if self.settings.ai_comment_scope == COMMENT_HIGHLIGHT_ONLY and not marks:
            return ""
        # 设了点评模型就按模型暂停，没设就按会话（各会话用自己当前的聊天模型）
        who = self.settings.ai_comment_provider or umo or ""
        paused = self._comment_pause.get(who)
        if paused and paused[0] > time.time():
            return ""
        limit = self.settings.ai_comment_daily_limit
        budget_key = (umo or "", datetime.now(GAME_TIMEZONE).strftime("%Y-%m-%d"))
        if limit and self._comment_budget.get(budget_key, 0) >= limit:
            return ""
        self._comment_budget = {k: v for k, v in self._comment_budget.items() if k[1] == budget_key[1]}
        self._comment_budget[budget_key] = self._comment_budget.get(budget_key, 0) + 1
        prompt = "博士刚打完的这局卫戍协议：\n" + self._describe(record, resource, season, marks)
        try:
            with timing.phase("点评"):
                text = await asyncio.wait_for(self.commenter(umo, COMMENT_SYSTEM, prompt), COMMENT_WAIT)
        except Exception as exc:  # noqa: BLE001 - 点评失败就用固定台词
            self._comment_failed(who, budget_key, exc)
            return ""
        self._comment_strikes.pop(who, None)
        self._comment_pause.pop(who, None)
        text = re.sub(r"\s+", "", str(text or "")).strip("“”\"'「」『』")[:40]
        if text:
            self.store.save_comment(uid, key, text)
        return text

    def _comment_failed(self, who: str, budget_key: tuple[str, str], exc: BaseException) -> None:
        """点评失败：自己好不了的错误暂停 COMMENT_PAUSE；连续 COMMENT_STRIKES 次别的错误暂停 COMMENT_STRIKE_PAUSE。
        暂停期间直接用固定台词，不再等模型。"""
        cause = exc.cause if isinstance(exc, CommentError) else exc
        provider = exc.provider if isinstance(exc, CommentError) else (self.settings.ai_comment_provider or "会话当前模型")
        name = type(cause).__name__
        now = time.time()
        self._comment_error = (int(now), name, provider)
        if lasting_failure(cause):
            # 这类请求没真正生成，不占当天的点评条数
            self._comment_budget[budget_key] = max(0, self._comment_budget.get(budget_key, 1) - 1)
            self._comment_strikes.pop(who, None)
            self._comment_pause[who] = (now + COMMENT_PAUSE, name, provider)
            logger.warning(
                "卫戍点评生成失败 (%s · 模型 %s)：%d 分钟内不再调用，用固定台词。请检查插件设置 ai_comment_provider",
                name, provider, COMMENT_PAUSE // 60,
            )
            return
        strikes = self._comment_strikes.get(who, 0) + 1
        if strikes < COMMENT_STRIKES:
            self._comment_strikes[who] = strikes
            waited = f"，等了 {COMMENT_WAIT} 秒" if isinstance(cause, TimeoutError) else ""
            logger.info("卫戍点评生成失败 (%s · 模型 %s%s)", name, provider, waited)
            return
        self._comment_strikes.pop(who, None)
        self._comment_pause[who] = (now + COMMENT_STRIKE_PAUSE, name, provider)
        logger.warning(
            "卫戍点评连续 %d 次失败 (%s · 模型 %s)：%d 分钟内不再调用，用固定台词",
            strikes, name, provider, COMMENT_STRIKE_PAUSE // 60,
        )

    def _comment_status(self) -> str:
        """给 /卫戍 诊断 看的一行。"""
        if not self.settings.ai_comment:
            return "可露希尔点评：关"
        model = self.settings.ai_comment_provider or "跟随各会话当前的聊天模型"
        today = datetime.now(GAME_TIMEZONE).strftime("%Y-%m-%d")
        used = sum(n for (_, day), n in self._comment_budget.items() if day == today)
        line = f"可露希尔点评：开 · 模型 {model} · 每次最多等 {COMMENT_WAIT} 秒 · 今天调用 {used} 次"
        now = time.time()
        paused = sorted((until, name, provider) for until, name, provider in self._comment_pause.values() if until > now)
        if paused:
            until, name, provider = paused[-1]
            line += f"\n· 暂停中 {len(paused)} 处：{provider} 出 {name}，到 {fmt_time(int(until))} 前用固定台词"
        if self._comment_error:
            when, name, provider = self._comment_error
            line += f"\n· 最近一次失败：{fmt_time(when)} · {name} · 模型 {provider}"
        return line

    # ---------- 个人查询 ----------
    async def _wiki(self, chat: Chat, query: str, kind: str | None):
        query = query.strip()
        if not query:
            return WIKI_HINT, None
        resource = await self._any_resource(chat)
        if resource is None:
            return "还没有人绑定森空岛，拿不到赛季资料。先发送 /卫戍 绑定。", None
        found = wiki.search(resource, query, kind)
        if not found:
            where = wiki.KINDS[kind] if kind else "盟约、干员、装备和分队"
            return f"在{where}里没找到「{query}」。", None
        if len(found) > 1:
            names = "、".join(entry.label for entry in found[:12])
            more = f" 等 {len(found)} 项" if len(found) > 12 else ""
            return f"找到多个：{names}{more}。请写全名，或者在前面加上种类，比如 /卫戍 盟约 名字。", None
        entry = found[0]
        urls = assets.card_urls(resource)
        rows, effects, note = None, None, ""
        version = resource.get("versionInfo")
        if entry.kind == "bond":
            members = wiki.bond_members(resource, entry.id)
            urls |= assets.card_urls(resource, char_ids={c.get("charId") for c in members})
            urls.add(entry.data.get("iconUrl"))
        elif entry.kind == "char":
            urls |= assets.card_urls(resource, char_ids={entry.id})
            urls.update(b.get("iconUrl") for b in wiki.char_bonds(resource, entry.data))
            # 数值、天赋和卫戍效果来自游戏数据表：没有或过期了就在后台下载，这次先出不带它们的卡
            self.gamedata.ensure(version)
            info = self.gamedata.lookup(entry.id, entry.name, version)
            rows = gamedata.rows(entry.data.get("traits"), info)
            note = "" if info else self.gamedata.note(version)
        else:
            urls.add(entry.data.get("iconUrl"))
        if entry.kind != "char" and not wiki.texts(entry.data):
            # 森空岛没给说明文字的装备、盟约、分队，用游戏数据里的效果补上
            self.gamedata.ensure(version)
            names = (entry.name, entry.data.get("name"), entry.data.get("initiatorName"))
            info = self.gamedata.find(entry.kind, entry.id, names, version)
            effects = gamedata.effect_blocks(info)
            note = "" if info else self.gamedata.note(version, f"{wiki.KINDS[entry.kind]}的效果说明")
        await self._prefetch({u for u in urls if u})
        image = await asyncio.to_thread(self._render, "百科", resource, entry, rows=rows, effects=effects)
        return note, image

    async def _query(
        self,
        binding: Binding,
        kind: str,
        arg: str,
        admin: bool = False,
        chat: Chat | None = None,
        scope: analysis.Scope | None = None,
    ):
        resource, season, records, offline = await self._records_or_archive(binding, QUERY_REUSE_SECONDS)
        current = self.store.get(binding.destination)
        if not current or current.cred != binding.cred:
            return UNBOUND, None
        if current.season != season and (not current.push or not current.season):
            self.store.save(replace(current, season=season))
        if not records:
            return "本赛季还没有卫戍协议战绩。", None
        n = number(arg, 20 if admin else 10, 50 if admin else 20)
        player = await self._player(binding, ask=not offline)
        caption = ""
        kwargs = {}
        if kind == "对局" or (kind == "战绩" and n == 1 and not admin):
            index = number(arg, 1)
            if index > len(records):
                return f"只有 {len(records)} 局战绩。", None
            record = records[index - 1]
            marks, losing = self._context(record, records, season)
            umo = self.store.route(chat) if chat and chat.temporary_group is None else None
            chars, items = assets.squad_ids([record])
            urls = assets.card_urls(
                resource, records=[record], char_ids=chars, item_ids=items, players=[player], bonds=True
            )
            comment, _ = await asyncio.gather(
                self._comment(umo, binding.uid, record, resource, season, marks), self._prefetch(urls)
            )
            args = (player, record)
            kwargs = {"highlights": marks, "losing_streak": losing, "quip": comment}
            kind = "对局"
        elif kind == "战绩":
            args = (player, records, n)
            caption = "查看单局详情请发送 /卫戍 对局 <序号>。"
            await self._prefetch(assets.card_urls(resource, players=[player]))
        elif kind == "干员":
            stats = analysis.operator_stats(records)
            shown = stats[:15]
            steady = [s for s in stats if s.games >= 3]
            if steady:
                shown.append(max(steady, key=lambda s: (s.win_rate, s.games)))
            items = {item for s in shown for item, _ in s.items.most_common(3)}
            await self._prefetch(
                assets.card_urls(resource, char_ids={s.char_id for s in shown}, item_ids=items, players=[player])
            )
            args = (player, records)
        elif kind in {"分析", "阵容"}:
            scope = scope or analysis.Scope()
            picked = analysis.apply_scope(records, scope, time.time())
            if kind == "分析":
                ops = {p.key for p in analysis.performance(picked, analysis.operator_keys)[:10]}
                urls = assets.card_urls(resource, records=picked, char_ids=ops, players=[player], bonds=True)
                args = (player, picked, scope.label)
            else:
                found = analysis.lineups(picked, self._core(resource))
                chars = {c for lineup in found for c, _ in lineup.operators.most_common(8)}
                items = {i for lineup in found for i, _ in lineup.items.most_common(4)}
                urls = assets.card_urls(
                    resource, records=picked, char_ids=chars, item_ids=items, players=[player], bonds=True
                )
                args = (player, found, scope.label, len(picked))
            await self._prefetch(urls)
        elif kind == "名片":
            top = analysis.performance(records, analysis.operator_keys)[:1]
            await self._prefetch(
                assets.card_urls(resource, records=records, char_ids={p.key for p in top}, players=[player], bonds=True)
            )
            args = (player, records)
        else:
            await self._prefetch(assets.card_urls(resource, records=records, players=[player], bonds=True))
            args = (player, records)
        if admin:
            rows = records[:n] if kind == "战绩" else records
            passed = sum(bool(r.get("completeState")) for r in rows)
            caption = f"{binding.nickname} · 共 {len(rows)} 场，通过 {passed} 场（{passed / len(rows):.0%}）。"
        caption = "\n".join(line for line in (offline, caption) if line)
        image = await asyncio.to_thread(self._render, kind, resource, *args, **kwargs)
        current = self.store.get(binding.destination)
        return (caption, image) if current and current.cred == binding.cred else (UNBOUND, None)

    # ---------- 群玩法 ----------
    async def _group_records(self, chat: Chat, max_age: int, max_fetch: int, patient: bool = False):
        """本群成员（在群里用过卫戍指令的已绑定博士）的本赛季对局。超过 max_fetch 人只用存档。
        返回 (资源, 赛季, [(绑定, 对局)], 未刷新的绑定, 更新提示)；一个人都没绑定时资源是 None。
        谁的凭证失效、或者森空岛拉不到，就用谁的存档，不影响别人；赛季资源也没有时才报错。
        patient=True（自动报告）时森空岛拉不到照常报错，留到下一轮轮询再试。"""
        members = self.store.group_bindings(chat.bot_id, chat.group_id)
        if not members:
            return None, "", [], [], ""
        gate = asyncio.Semaphore(GROUP_CONCURRENCY)
        state = {"resource": None, "down": None}
        limited = set()
        remaining = max_fetch

        def reserve(b: Binding) -> bool:
            # 在账号锁内、缓存检查后同步扣减，失败的请求也计入上限。
            nonlocal remaining
            if remaining <= 0:
                limited.add(b.uid)
                return False
            remaining -= 1
            return True

        failed: dict[str, Exception] = {}

        async def load(b: Binding):
            async with gate:
                if state["down"]:  # 已经有人超时或连不上了，剩下的不再一个个等
                    failed[b.uid] = state["down"]
                    return b, None
                try:
                    res, _, records, _ = await self._records(b, max_age, reserve=reserve)
                except Exception as exc:
                    if self._classify(exc) is None or (patient and self._outage(exc)):
                        raise
                    if isinstance(exc, httpx.TransportError):
                        state["down"] = exc
                    failed[b.uid] = exc
                    return b, None
                state["resource"] = state["resource"] or res
                return b, records

        out = await asyncio.gather(*(load(b) for b in members))
        # 等所有人都拉完再取存档：先轮到的人失败时还不知道是哪个赛季
        resource = state["resource"] or self._cached_resource()
        season = (resource.get("versionInfo") or {}).get("seasonId") or ""
        if failed and not season:
            raise next(iter(failed.values()))
        rows, stale, errors, skipped, missing = [], [], [], [], []
        for b, records in out:
            if b.uid in failed or b.uid in limited:
                stale.append(b)
                if records is None:
                    records = self.store.archived(b.uid, season)
                if not records and not self.store.last_fetch(b.uid, season):
                    missing.append(b)
                    continue
                (errors if b.uid in failed else skipped).append(b)
            rows.append((b, records))
        notes = [self._stale_note(errors)] if errors else []
        if skipped:
            notes.append(f"本次刷新已达 {max_fetch} 人上限，{self._names(skipped)} 使用旧存档。")
        if missing:
            reason = f"本次刷新已达 {max_fetch} 人上限，" if limited and not skipped else ""
            notes.append(f"{reason}{self._names(missing)} 暂无本赛季存档，本次未计入。")
        return resource, season, rows, stale, "\n".join(notes)

    @staticmethod
    def _names(members: list[Binding]) -> str:
        names = "、".join(short_name(b.nickname) for b in members[:3])
        return names + (f" 等 {len(members)} 人" if len(members) > 3 else "")

    @classmethod
    def _stale_note(cls, stale: list[Binding]) -> str:
        if not stale:
            return ""
        return f"{cls._names(stale)} 的战绩这次没能从森空岛更新，用的是之前存下的。"

    async def _rank(self, chat: Chat, key: str):
        label = RANK_KEYS.get(key, "奖杯" if not key else "")
        if not label:
            return "可以按 奖杯、最高、胜率、场次、击杀、本周 排行，例如 /卫戍 排行 胜率。", None
        resource, _, members, stale, update_note = await self._group_records(chat, max_age=900, max_fetch=8)
        if not members:
            return update_note or NO_MEMBERS, None
        players = await self._players([b for b, _ in members], skip={b.uid for b in stale})
        start, end, _ = analysis.week_bounds(datetime.now(GAME_TIMEZONE))
        entries = []
        for player, (_, records) in zip(players, members, strict=True):
            s = analysis.summary(records)
            week = sum(1 for r in records if start <= end_time(r) < end)
            value, sort_key = {
                "奖杯": (str(s["current_trophy"]), (s["current_trophy"],)),
                "最高奖杯": (str(s["best_trophy"]), (s["best_trophy"],)),
                "胜率": (f"{s['win_rate']:.0%}", (s["total"] >= 5, s["win_rate"], s["total"])),
                "场次": (f"{s['total']} 局", (s["total"],)),
                "平均击杀": (f"{s['avg_kills']:.0f}", (s["avg_kills"],)),
                "本周场次": (f"{week} 局", (week, s["total"])),
            }[label]
            entries.append({"player": player, "summary": s, "week": week, "value": value,
                            "sort": (s["total"] > 0, *sort_key)})
        entries.sort(key=lambda e: e["sort"], reverse=True)
        await self._prefetch(assets.card_urls(resource, players=[e["player"] for e in entries]))
        prefix = self.prefix(chat)
        note = f"只统计在本群用过 {prefix}卫戍 指令的已绑定博士" + ("；胜率榜不足 5 局的排在后面" if label == "胜率" else "")
        image = await asyncio.to_thread(self._render, "排行", resource, entries, label, note, prefix=prefix)
        return update_note, image

    def _find_member(self, chat: Chat, args: list[str], mentions) -> Binding | None:
        members = self.store.group_bindings(chat.bot_id, chat.group_id)
        for qq in mentions:
            for b in members:
                if b.user_id == qq:
                    return b
        if args:
            needle = args[0].lstrip("@").lower()
            matches = [b for b in members if needle == str(b.user_id) or needle in b.nickname.lower()]
            if len(matches) == 1:
                return matches[0]
        return None

    async def _compare(self, chat: Chat, binding: Binding, args, mentions):
        target = self._find_member(chat, args, mentions)
        if target is None:
            if mentions or args:
                return "对方还没绑定，或者还没在本群用过 /卫戍 指令。", None
            return "发送 /卫戍 对比 @群友，或者 /卫戍 对比 昵称。", None
        if target.user_id == binding.user_id:
            return "不能和自己对比哦。", None
        (resource, _, mine, my_note), (_, _, theirs, their_note) = await asyncio.gather(
            self._records_or_archive(binding, 300), self._records_or_archive(target, 300)
        )
        stale = [b for b, note in ((binding, my_note), (target, their_note)) if note]
        if not mine or not theirs:
            return "有一方本赛季还没有战绩。", None
        left, right = await self._players([binding, target], skip={b.uid for b in stale})
        top = {s.char_id for recs in (mine, theirs) for s in analysis.operator_stats(recs)[:10]}
        await self._prefetch(assets.card_urls(resource, records=mine + theirs, char_ids=top, players=[left, right]))
        image = await asyncio.to_thread(self._render, "对比", resource, left, mine, right, theirs)
        return self._stale_note(stale), image

    async def _report_command(self, chat: Chat, command: str, arg: str):
        kind = "weekly" if command == "周报" else "daily"
        if arg in ON | OFF:
            if not self._is_group_admin(chat):
                return GROUP_ADMIN, None
            enabled = arg in ON
            self.store.set_report(chat.bot_id, chat.group_id, kind, enabled)
            if not enabled:
                return f"已关闭本群{command}。", None
            if kind == "weekly":
                return f"已开启本群周报，每周一 {self.settings.weekly_hour}:00 后发上周战况。", None
            return f"已开启本群日报，每天 {self.settings.daily_hour}:00 后发过去 24 小时的战况（没人打就不发）。", None
        if kind == "weekly":
            made = await self._weekly_image(chat, 1 if arg in {"上周", "last"} else 0)
        else:
            start, end = analysis.today_window(datetime.now(GAME_TIMEZONE))
            made = await self._report_image(chat, start, end, "今日", "群日报", "%m-%d %H:%M")
        return made or (NO_MEMBERS, None)

    async def _report_image(
        self, chat: Chat, start: int, end: int, label: str, title: str, span_fmt: str = "%m-%d",
        skip_empty: bool = False, patient: bool = False,
    ):
        """群周报 / 群日报：本群（没开隐身的）成员在 [start, end) 里的战况。返回 (附的一句话, 图片)，没人可报是 None。"""
        resource, _, members, stale, update_note = await self._group_records(chat, max_age=1800, max_fetch=10, patient=patient)
        if not members:
            return (update_note, None) if update_note and not skip_empty else None
        rows, awards = analysis.weekly([(b.nickname, b.user_id, records) for b, records in members], start, end)
        if skip_empty and not any(row.games for row in rows):
            return None
        infos = await self._players([b for b, _ in members], skip={b.uid for b in stale})
        players = {b.user_id: info for (b, _), info in zip(members, infos, strict=True)}
        await self._prefetch(assets.card_urls(resource, players=infos))
        image = await asyncio.to_thread(
            self._render, "周报", resource, rows, awards, players, start, end, label, title, span_fmt
        )
        return update_note, image

    async def _weekly_image(
        self, chat: Chat, weeks_ago: int, now: float | None = None, skip_empty: bool = False, patient: bool = False
    ):
        moment = datetime.fromtimestamp(now or time.time(), GAME_TIMEZONE)
        start, end, _ = analysis.week_bounds(moment, weeks_ago)
        label = "上周" if weeks_ago else "本周"
        return await self._report_image(chat, start, end, label, "群周报", skip_empty=skip_empty, patient=patient)

    async def _scheduled_reports(self, kind: str, period: str, make, text: str):
        """给开了这种报告、这个周期还没发过的群发报告；没人打就不发，但也记为已发。"""
        command = "周报" if kind == "weekly" else "日报"
        for bot_id, group_id, last in self.store.report_groups(kind):
            if last == period:
                continue
            chat = Chat(bot_id, 0, group_id)
            if not self.allowed(chat) or command in self.store.disabled_commands(bot_id, group_id):
                continue
            key = ("report", kind, bot_id, group_id, period)
            try:
                waited = time.time() - self._failing.get(key, time.time())
                made = await make(chat, waited < REPORT_PATIENCE)
                if made is not None:
                    note, image = made
                    await self.send(chat, f"{text}\n{note}" if note else text, image)
                self.store.mark_report(bot_id, group_id, kind, period)
            except Exception as exc:  # noqa: BLE001 - 一个群失败不影响别的群
                if self._send_failed(key, chat, command, exc):
                    self.store.mark_report(bot_id, group_id, kind, period)
                continue
            self._send_ok(key, chat)

    async def cleanup_once(self, now: float | None = None) -> tuple[int, int, int] | None:
        """每天一次：删掉 assets.CACHE_DAYS 天没用到的图片缓存和旧赛季的播报记录。
        返回 (图片张数, 字节数, 播报记录条数)；离上次不到一天返回 None。"""
        now = now or time.time()
        if self._last_cleanup and now - self._last_cleanup[0] < CLEANUP_SECONDS:
            return None
        images, size = await asyncio.to_thread(assets.prune, self.store.path.parent / "assets", assets.CACHE_DAYS)
        season = (self._cached_resource().get("versionInfo") or {}).get("seasonId") or ""
        deliveries = self.store.prune_deliveries(season)
        self._last_cleanup = (int(now), images, size, deliveries)
        if images or deliveries:
            logger.info(
                "卫戍清理：删了 %d 张 %d 天没用到的图片缓存（%.1f MB）、%d 条旧赛季的播报记录",
                images, assets.CACHE_DAYS, size / 1048576, deliveries,
            )
        return images, size, deliveries

    async def weekly_once(self, now: float | None = None):
        """每周一到点后，给开了周报的群发上周战况。"""
        moment = datetime.fromtimestamp(now or time.time(), GAME_TIMEZONE)
        if moment.weekday() != 0 or moment.hour < self.settings.weekly_hour:
            return
        _, _, week_id = analysis.week_bounds(moment, 1)
        await self._scheduled_reports(
            "weekly", week_id,
            lambda chat, patient: self._weekly_image(chat, 1, now, skip_empty=True, patient=patient),
            "卫戍协议 · 上周群周报",
        )

    async def daily_once(self, now: float | None = None):
        """每天 daily_hour 点后，给开了日报的群发过去 24 小时的战况。"""
        moment = datetime.fromtimestamp(now or time.time(), GAME_TIMEZONE)
        if moment.hour < self.settings.daily_hour:
            return
        start, end, day = analysis.day_window(moment, self.settings.daily_hour)
        await self._scheduled_reports(
            "daily", day,
            lambda chat, patient: self._report_image(
                chat, start, end, "今日", "群日报", "%m-%d %H:%M", skip_empty=True, patient=patient
            ),
            "卫戍协议 · 今日群日报",
        )

    # ---------- 诊断（插件管理员私聊） ----------
    async def _diagnose(self, chat: Chat) -> str:
        """插件自己的运行情况：数量、缓存、设置、森空岛连通性和每个账号最近一次拉取。不含凭证。"""
        counts = self.store.stats()
        directory = self.store.path.parent
        files = [f for f in (directory / "assets").glob("*") if f.is_file()] if (directory / "assets").is_dir() else []
        cache_mb = sum(f.stat().st_size for f in files) / 1048576
        lines = [
            f"可露希尔的卫戍终端 {PLUGIN_VERSION} · 诊断（不含任何凭证）",
            f"绑定 {counts['bindings']} 人 · 开播报 {counts['push']} 人 · 隐身 {counts['hidden']} 人 · "
            f"开周报 {counts['weekly']} 个群 · 开日报 {counts['daily']} 个群",
            f"本地存档 {counts['matches']} 局 · 点评 {counts['comments']} 条 · "
            f"数据库 {self.store.path.stat().st_size / 1048576:.1f} MB · 图片缓存 {len(files)} 张 / {cache_mb:.1f} MB",
        ]
        if self._last_cleanup:
            when, images, size, deliveries = self._last_cleanup
            lines.append(
                f"缓存清理：{fmt_time(when)} · 删了 {images} 张 {assets.CACHE_DAYS} 天没用到的图片（{size / 1048576:.1f} MB）、"
                f"{deliveries} 条旧赛季播报记录 · 每天一次"
            )
        else:
            lines.append("缓存清理：本次启动还没清理过（启动后第一轮轮询时清理，之后每天一次）")
        season = ""
        stored = self._stored_resource()
        if self._resource_cache:
            season = (self._resource_cache[1].get("versionInfo") or {}).get("seasonId") or ""
            age = int(time.monotonic() - self._resource_cache[0]) // 60
            lines.append(f"赛季资源：{season or '未知赛季'}，{age} 分钟前拉取" + ("，磁盘上也存了一份" if stored else ""))
        elif stored:
            season = (stored[1].get("versionInfo") or {}).get("seasonId") or ""
            lines.append(f"赛季资源：本次启动还没拉取，用磁盘上存的 {season}（{fmt_time(int(stored[0]))} 保存）")
        else:
            lines.append("赛季资源：还没拉取过")
        lines.append(self.gamedata.status())
        lines.append(self._comment_status())
        quiet = self.settings.quiet_hours
        running = self.poller is not None and not self.poller.done()
        lines.append(
            f"后台轮询{'运行中' if running else '没在运行'} · 间隔 {self.settings.weishu_poll_seconds} 秒 · "
            f"周报 周一 {self.settings.weekly_hour}:00 后 · 日报 每天 {self.settings.daily_hour}:00 后 · "
            + (f"免打扰 {quiet[0]}-{quiet[1]} 点（现在{'在' if analysis.in_quiet(time.time(), quiet) else '不在'}时段内）"
               if quiet else "没设免打扰")
        )
        users = self.store.list_users(chat.bot_id)
        if users:
            probe = next((b for b in users if b.uid not in self._health), users[0])
            started = time.perf_counter()
            try:
                await self.client.get_garrison_resource(probe.cred, probe.uid)
                lines.append(f"森空岛连通：正常，用时 {(time.perf_counter() - started) * 1000:.0f} ms（用 {probe.nickname} 的凭证试的）")
            except Exception as exc:  # noqa: BLE001 - 诊断只报告结果
                lines.append(f"森空岛连通：失败 · {self._classify(exc) or type(exc).__name__}")
        else:
            lines.append("森空岛连通：还没有人绑定，没法测")
        unknown = sorted({
            boss
            for b in users
            if season or b.season
            for boss in analysis.unknown_bosses(self.store.archived(b.uid, season or b.season), BOSS_NAMES)
        })
        lines.append(
            f"boss_names.json 没收录的 Boss：{'、'.join(unknown)}（单局卡上显示为「未知 Boss」，新赛季需要补名字）"
            if unknown else "Boss 名表：存档里的 Boss 都认识"
        )
        if self._send_errors:
            lines.append(f"最近发不出去的会话（连续失败 {GIVE_UP_SECONDS // 3600} 小时的播报和报告会放弃）：")
            recent = sorted(self._send_errors.items(), key=lambda item: -item[1][0])
            for where, (when, reason, dropped) in recent[:10]:
                lines.append(f"· {where} · {fmt_time(when)} · {reason}" + (f" · 已放弃 {dropped} 条" if dropped else ""))
        else:
            lines.append("主动发送：最近没有发不出去的播报和报告")
        if users:
            lines.append("各账号最近一次拉取：")
        for b in users[:30]:
            last = self.store.last_fetch(b.uid, season or b.season) if (season or b.season) else 0
            error = self._health.get(b.uid)
            state = f"出错：{error[1]}（{fmt_time(error[0])}）" if error else "正常"
            lines.append(f"· {b.nickname}（QQ {b.user_id}）{fmt_time(last)} · 播报{'开' if b.push else '关'} · {state}")
        if len(users) > 30:
            lines.append(f"……还有 {len(users) - 30} 人")
        return "\n".join(lines)

    # ---------- 给 AstrBot 模型用的战绩摘要 ----------
    async def tool_summary(self, chat: Chat, who: str = "") -> str:
        """模型工具 weishu_record 的回答。和指令一样每次记一行日志：查自己还是群友、结果、耗时；
        不记 QQ 号，也不记查的是谁。森空岛超时、连不上时回一句说明，不让工具调用报错。"""
        started = time.perf_counter()
        who = (who or "").strip().lstrip("@")
        mine = not who or who in {"我", "自己", str(chat.user_id)}
        with timing.measure() as phases:
            try:
                text, outcome = await self._tool_summary(chat, who, mine)
            except Exception as exc:  # noqa: BLE001 - isolate storage and upstream failures
                text, outcome = self._error_text(exc), f"出错（{type(exc).__name__}）"
            detail = phases.summary()
            logger.info(
                "卫戍工具 战绩（%s） · %s · %s · %.0f ms%s",
                "自己" if mine else "群友",
                self._scene(chat),
                outcome,
                (time.perf_counter() - started) * 1000,
                f"（{detail}）" if detail else "",
            )
        return text

    async def _tool_summary(self, chat: Chat, who: str, mine: bool) -> tuple[str, str]:
        """(给模型的战绩摘要或说明, 日志里写的结果)。"""
        if chat.temporary_group is not None:
            return "临时会话里查不了卫戍战绩，请在群里或好友私聊里问。", "临时会话"
        if mine:
            target = self.store.get(chat)
            if target is None:
                return "提问的人还没绑定森空岛，可以让他发送 /卫戍 绑定。", "未绑定"
        elif chat.group_id is None:
            return "私聊里只能查提问者自己的卫戍战绩。", "私聊查别人"
        else:
            target = self._find_member(chat, [who], ())
            if target is None:
                return f"没找到「{who}」：对方没绑定，或者还没在本群用过 /卫戍 指令。", "没找到"
        try:
            resource, season, records, offline = await self._records_or_archive(target, 300)
        except SklandAuthError:
            return f"{target.nickname} 的森空岛凭证已失效，需要重新绑定。", "凭证失效"
        if not records:
            return f"{target.nickname} 本赛季还没有卫戍协议战绩。", "没有对局"
        s = analysis.summary(records)
        version = resource.get("versionInfo") or {}
        chars = {c.get("charId"): c.get("name") for c in resource.get("chars") or ()}
        bands = {x.get("strategyId"): x for x in resource.get("strategies") or ()}
        recent = " ".join("胜" if analysis.is_win(r) else "负" for r in records[:5])
        fav_bands = "、".join(
            f"{(bands.get(b) or {}).get('name') or b}（{n} 局，胜率 {w / n:.0%}）"
            for b, n, w in analysis.favorite_bands(records)
        )
        ops = "、".join(f"{chars.get(o.char_id) or o.char_id}（{o.games} 局）" for o in analysis.operator_stats(records)[:3])
        earned = "、".join(a.name for a in analysis.achievements(records, BOSS_NAMES) if a.earned)
        last = records[0]
        marks, _ = self._context(last, records, season)
        last_line = (
            f"{analysis.local_time(last):%m-%d %H:%M} {analysis.mode_label(last)} "
            f"{analysis.difficulty_detail(last, season)} {'成功' if analysis.is_win(last) else '中断'}，"
            f"奖杯 {analysis.trophy_delta(last):+d}"
        ) + (f"，高光：{'，'.join(marks)}" if marks else "")
        streak = f"{s['streak']} 连{'胜' if s['streak_win'] else '败'}"
        return (
            f"{target.nickname}（{target.channel}）卫戍协议 {version.get('phaseName') or season} 本赛季战绩：\n"
            f"共 {s['total']} 局，成功 {s['wins']}，中断 {s['losses']}，胜率 {s['win_rate']:.0%}；"
            f"当前奖杯 {s['current_trophy']}，赛季最高 {s['best_trophy']}；目前 {streak}；最近 5 局：{recent}。\n"
            f"常用分队：{fav_bands or '暂无'}；本命干员：{ops or '暂无'}；已获得成就：{earned or '暂无'}。\n"
            f"最近一局：{last_line}。\n"
            f"（{offline or f'数据来自森空岛，更新于 {fmt_time(self.store.last_fetch(target.uid, season))}。'}"
            "请用你自己的口吻简短回答，不要编造这里没有的数据。）"
        ), "用存档回答" if offline else "已回答"

    # ---------- 新对局播报 ----------
    async def _poll_loop(self):
        await asyncio.sleep(15)
        while True:
            try:
                await self.poll_once()
            except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
                logger.warning("卫戍轮询失败 (%s)", type(exc).__name__)
            for check in (self.weekly_once, self.daily_once):
                try:
                    await check()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("卫戍群报告检查失败 (%s)", type(exc).__name__)
            try:
                await self.cleanup_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning("卫戍清理失败 (%s)", type(exc).__name__)
            await asyncio.sleep(self.settings.weishu_poll_seconds)

    def _current(self, b: Binding) -> bool:
        current = self.store.get(b.destination)
        return bool(
            current
            and current.push
            and current.revision == b.revision
            and self.allowed(b.destination)
        )

    def _poll_due(self, b: Binding, now: float) -> bool:
        """越久没打的人越少去拉；最近在打的人每轮都拉。"""
        base = self.settings.weishu_poll_seconds
        season = (self._cached_resource().get("versionInfo") or {}).get("seasonId") or b.season
        if not season:
            return True
        interval = analysis.poll_interval(now, self.store.latest_end(b.uid, season), b.since, base)
        last = self.store.last_fetch(b.uid, season)
        return interval <= base or not last or now - last >= interval - 30

    async def poll_once(self):
        groups = defaultdict(list)
        now = time.time()

        async def collect(b: Binding):
            try:
                resource, season, records = await self._history(b)
                if not self._current(b):
                    return
                if b.season != season:
                    # A known season change establishes a fresh baseline. On a first
                    # subscription the opt-in timestamp already excludes older games.
                    cutoff = (
                        max((end_time(r) for r in records), default=b.since)
                        if b.season
                        else b.since
                    )
                    b = replace(b, season=season, since=max(b.since, cutoff))
                    self.store.save(b)
                dest = f"group:{b.push_group}" if b.push_group else f"private:{b.user_id}"
                for record in records:
                    if end_time(record) <= b.since:
                        break
                    scene = record.get("sceneId")
                    key = (
                        b.bot_id,
                        dest,
                        season,
                        str(scene)
                        if scene
                        else f"record:{b.user_id}:{record.get('id') or end_time(record)}",
                    )
                    if key not in groups and self.store.delivered(key):
                        continue
                    groups[key].append((b, record, resource, records, season))
            except SklandAuthError:
                self.store.expire_fetch(b.uid)
                if self._current(b):
                    self.store.save(
                        replace(b, push=False, push_group=None, revision=time.time_ns())
                    )
                    if b.friend:
                        self._notices.append((b, Chat(b.bot_id, b.user_id)))
                    elif b.push_group and not self._push_blocked(b):
                        self._notices.append((b, b.destination))  # 群里订阅的在群里 @本人
            except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
                logger.warning("卫戍战绩拉取失败 (%s)", type(exc).__name__)

        # 等待慢账号时允许下一位开始。所有任务结束后再统一合并组队战报。
        pending = iter(self.store.subscriptions())
        start_lock = asyncio.Lock()
        next_start = 0.0

        async def worker():
            nonlocal next_start
            while True:
                async with start_lock:
                    for b in pending:
                        if self.allowed(b.destination) and self._poll_due(b, now):
                            break
                    else:
                        return
                    delay = next_start - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if not self._current(b):
                        continue
                    next_start = time.monotonic() + 1.2
                await collect(b)

        await asyncio.gather(*(worker() for _ in range(POLL_CONCURRENCY)))

        quiet = self.settings.quiet_hours
        if quiet and analysis.in_quiet(now, quiet):
            return  # 免打扰时段：照常拉取存档，先不播报、不发提醒；时段结束后合并成一条
        await self._send_notices()
        if not groups:
            return
        window = analysis.quiet_window(now, quiet) if quiet else None
        normal, digests = [], defaultdict(list)
        for key, candidates in sorted(groups.items(), key=lambda pair: end_time(pair[1][0][1])):
            items = [item for item in candidates if self._current(item[0])]
            if not items:
                continue
            if window and window[0] <= end_time(items[0][1]) < window[1]:
                digests[key[:2]].append((key, items))
            else:
                normal.append((key, items))
        for destination, entries in list(digests.items()):
            if len(entries) == 1:  # 免打扰期间只打了一局就照常播报
                normal.append(entries.pop())
                del digests[destination]
        normal.sort(key=lambda pair: end_time(pair[1][0][1]))
        sent = 0
        for entries in digests.values():
            sent += await self._deliver_digest(entries, window)
            if sent >= self.settings.weishu_max_push:
                return
        for key, items in normal:
            sent += await self._deliver(key, items)
            if sent >= self.settings.weishu_max_push:
                return

    async def _send_notices(self):
        """凭证失效提醒：好友私聊发给本人，在群里订阅播报的在那个群里 @本人。每次失效只提醒一次
        （轮询发现失效时已经关掉了播报）；期间解绑或重新绑定过的不再提醒。"""
        notices, self._notices = self._notices, []
        for b, chat in notices:
            current = self.store.get(Chat(b.bot_id, b.user_id))
            if current is None or current.cred != b.cred:
                continue
            try:
                await self.send(chat, EXPIRED_PUSH, None, mention=b.user_id if chat.group_id else None)
            except Exception as exc:  # noqa: BLE001 - 发不出去就算了，不重试
                logger.warning("卫戍凭证失效提醒发送失败 (%s)", type(exc).__name__)

    def _push_blocked(self, b: Binding) -> bool:
        """群管理在播报的群里关掉了「推送」。"""
        return bool(b.push_group) and "推送" in self.store.disabled_commands(b.bot_id, b.push_group)

    def _rank_lines(self, b: Binding, played: list[tuple[Binding, dict]], season: str) -> list[str]:
        """群播报里的排名变化：这局让谁在本群奖杯榜上前进了。隐身的人不参与。"""
        if not b.push_group:
            return []
        members = self.store.group_bindings(b.bot_id, b.push_group)
        names = {m.uid: short_name(m.nickname) for m in members}
        trophies = {m.uid: t for m in members if (t := self.store.latest_trophy(m.uid, season)) is not None}
        lines = []
        for member, record in played:
            before, after = record.get("trophyBefore"), analysis.trophy_after(record)
            if member.uid not in names or after is None or before in (None, ""):
                continue
            others = {uid: value for uid, value in trophies.items() if uid != member.uid}
            if not others:
                continue
            old, new, passed = analysis.rank_change(analysis.number(before), after, others)
            if new >= old:
                continue
            who = "、".join(names[uid] for uid in passed[:2]) + (f" 等 {len(passed)} 人" if len(passed) > 2 else "")
            lines.append(f"{names[member.uid]} {'超过 ' + who + '，' if passed else ''}升到本群奖杯第 {new}")
        return lines

    async def _deliver_digest(self, entries, window: tuple[int, int]) -> int:
        """免打扰时段结束后，把这段时间同一会话的多局合成一条：一句话汇总加一张图。"""
        b, _, resource, _, season = entries[0][1][0]
        everyone = [item[0] for _, items in entries for item in items]
        now = int(time.time())
        if self._push_blocked(b):
            for key, items in entries:
                self.store.record_delivery(key, [item[0] for item in items], now)
            return 0
        try:
            per_player: dict[str, list] = {}  # uid -> [绑定, {对局键: 对局}, 存档]
            for _, items in entries:
                for member, rec, _, history, _ in items:
                    slot = per_player.setdefault(member.uid, [member, {}, history])
                    slot[1][record_key(rec)] = rec
            start, end = window
            span = f"{datetime.fromtimestamp(start, GAME_TIMEZONE):%H:%M}–{datetime.fromtimestamp(end, GAME_TIMEZONE):%H:%M}"
            lines = [f"卫戍协议 · 免打扰时段（{span}）的对局汇总"]
            for member, recs, history in per_player.values():
                rows = analysis.newest_first(recs.values())
                marks: list[str] = []
                for rec in reversed(rows):
                    marks += [m for m in self._context(rec, history, season)[0] if m not in marks]
                line = (
                    f"{short_name(member.nickname)}：{len(rows)} 局 {sum(map(analysis.is_win, rows))} 胜，"
                    f"奖杯 {sum(map(analysis.trophy_delta, rows)):+d}"
                )
                lines.append(line + (f"；高光：{'，'.join(marks[:3])}" if marks else ""))
            infos = await self._players([slot[0] for slot in per_player.values()])
            players = dict(zip(per_player, infos, strict=True))
            if len(per_player) == 1:
                ((uid, (member, recs, _)),) = per_player.items()
                rows = analysis.newest_first(recs.values())[:20]
                await self._prefetch(assets.card_urls(resource, records=rows, players=[players[uid]]))
                image = await asyncio.to_thread(self._render, "战绩", resource, players[uid], rows, len(rows))
            else:
                table = [(slot[0].nickname, uid, list(slot[1].values())) for uid, slot in per_player.items()]
                rows, awards = analysis.weekly(table, start, end)
                await self._prefetch(assets.card_urls(resource, players=list(players.values())))
                image = await asyncio.to_thread(
                    self._render, "周报", resource, rows, awards, players, start, end,
                    "免打扰期间", "免打扰汇总", "%m-%d %H:%M",
                )
            if not all(self._current(member) for member in everyone):
                return 0
            await self.send(b.destination, "\n".join(lines), image)
            for key, items in entries:
                self.store.record_delivery(key, [item[0] for item in items], now)
        except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
            if self._send_failed(("digest", *entries[0][0][:2]), b.destination, "免打扰汇总", exc):
                for key, items in entries:
                    self.store.record_delivery(key, [item[0] for item in items], now)
            return 0
        self._send_ok(("digest", *entries[0][0][:2]), b.destination)
        return 1

    async def _deliver(self, key: tuple, items: list) -> int:
        """播报一局（同一会话多人同局时是组队战报），成功返回 1。"""
        b, record, resource, _, season = items[0]
        members = [item[0] for item in items]
        if self._push_blocked(b):
            self.store.record_delivery(key, members, int(time.time()))
            return 0
        try:
            infos = await self._players(members)
            players = [(info, item[1]) for info, item in zip(infos, items, strict=True)]
            contexts = [self._context(rec, history, season) for _, rec, _, history, _ in items]
            marks = [context[0] for context in contexts]
            umo = self.store.route(b.destination)
            recs = [rec for _, rec in players]
            chars, item_ids = assets.squad_ids(recs)
            urls = assets.card_urls(
                resource, records=recs, char_ids=chars, item_ids=item_ids,
                players=[pl for pl, _ in players], bonds=True,
            )
            comment, _ = await asyncio.gather(
                self._comment(umo, b.uid, record, resource, season, marks[0]), self._prefetch(urls)
            )
            if len(players) == 1:
                image = await asyncio.to_thread(
                    self._render, "对局", resource, *players[0],
                    highlights=marks[0], losing_streak=contexts[0][1], quip=comment,
                )
                label = (
                    f"卫戍协议 · {short_name(b.nickname)}：{'，'.join(marks[0])}！"
                    if marks[0] else "卫戍协议 · 新对局完成"
                )
            else:
                image = await asyncio.to_thread(
                    self._render, "组队", resource, players, highlights=marks, quip=comment
                )
                label = f"卫戍协议 · 组队战报（{len(players)} 人同局）"
                for member, member_marks in zip(members, marks, strict=True):
                    if member_marks:
                        label += f"\n{short_name(member.nickname)}：{'，'.join(member_marks)}"
            ranks = self._rank_lines(b, [(member, rec) for member, rec, *_ in items], season)
            if ranks:
                label += "\n" + "\n".join(ranks)
            if not all(self._current(member) for member in members):
                return 0
            await self.send(b.destination, label, image)
            self.store.record_delivery(key, members, int(time.time()))
        except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
            if self._send_failed(key, b.destination, "播报", exc):
                self.store.record_delivery(key, members, int(time.time()))
            return 0
        self._send_ok(key, b.destination)
        return 1
