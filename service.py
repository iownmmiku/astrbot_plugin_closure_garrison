from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from io import BytesIO

import httpx
import qrcode
from astrbot.api import logger

from . import analysis, assets
from .analysis import GAME_TIMEZONE
from .cards import WeishuCards
from .renderer import _boss_names
from .settings import AppSettings
from .skland import SklandAuthError, SklandClient, SklandError, qr_finish, qr_poll, qr_start
from .store import Binding, Chat, WeishuStore, end_time, record_key

HELP_TITLE = "可露希尔的卫戍终端（群内请先 @机器人）"
HELP_SECTIONS = (
    ("个人", (
        ("/卫戍 绑定", "在当前会话获取森空岛登录二维码"),
        ("/卫戍 查询", "本赛季统计：奖杯走势、对局日历、成就"),
        ("/卫戍 战绩 [场数]", "最近战绩，默认 10 场"),
        ("/卫戍 对局 [序号]", "单局详情和高光，1 为最近一局"),
        ("/卫戍 干员", "干员图鉴和本命干员"),
        ("/卫戍 状态", "绑定和播报状态"),
        ("/卫戍 解绑", "解除绑定（连本地存档一起删）或取消扫码"),
    )),
    ("群里", (
        ("/卫戍 排行 [奖杯/最高/胜率/场次/击杀/本周]", "本群排行榜"),
        ("/卫戍 对比 @群友", "两人数据对比，也可以写昵称"),
        ("/卫戍 周报 [上周]", "本群周报"),
        ("/卫戍 周报 开/关", "每周一自动发上周周报"),
    )),
    ("播报", (
        ("/卫戍 推送 开/关", "在当前会话订阅新对局播报，带高光和可露希尔点评"),
        ("/卫戍 帮助 文字", "纯文字版帮助"),
    )),
)
HELP = HELP_TITLE + "\n" + "\n".join(f"{cmd} · {desc}" for _, rows in HELP_SECTIONS for cmd, desc in rows)
UNBOUND = "尚未绑定，请发送 /卫戍 绑定。"
EXPIRED = "森空岛凭证已失效，请先 /卫戍 解绑，再 /卫戍 绑定。"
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
}
RANK_KEYS = {"奖杯": "奖杯", "当前": "奖杯", "最高": "最高奖杯", "胜率": "胜率", "场次": "场次", "击杀": "平均击杀", "本周": "本周场次"}
ON = {"开", "开启", "on", "1", "true"}
OFF = {"关", "关闭", "off", "0", "false"}
COMMENT_SYSTEM = (
    "你是罗德岛的大开发者可露希尔，卫戍协议模拟系统就是你做的。博士刚打完一局，"
    "你在终端上给他留一句点评。用你的口吻：自信、爱开玩笑、偶尔顺带推销一下自己的系统。"
    "只写一句中文，15 到 30 个字；抓住这局最有意思的一点，不要复述全部数据；"
    "不要表情符号、引号和前缀。"
)
Send = Callable[[Chat, str, bytes | None], Awaitable[None]]
Commenter = Callable[[str | None, str, str], Awaitable[str | None]]
BOSS_NAMES = _boss_names()
QUERY_REUSE_SECONDS = 30  # 连着发几条查询指令时复用刚拉到的战绩
KEEP_SEASONS = 2  # 本地存档保留最近几个赛季
COMMENT_HIGHLIGHT_ONLY = "只点评有高光的对局"
GROUP_CONCURRENCY = 3  # 群指令同时拉几个人的战绩


def number(value: str, default: int, maximum: int | None = None) -> int:
    try:
        n = max(1, int(value))
    except ValueError:
        n = default
    return min(maximum, n) if maximum else n


def short_name(nickname: str) -> str:
    return nickname.split("#")[0] or nickname


class WeishuService:
    def __init__(
        self,
        settings: AppSettings,
        store: WeishuStore,
        send: Send,
        allowed: Callable[[Chat], bool],
        commenter: Commenter | None = None,
    ):
        self.settings = settings
        self.store = store
        self.send = send
        self.allowed = allowed
        self.commenter = commenter
        self.proxy = settings.weishu_proxy_url
        self.client = SklandClient(self.proxy)
        self.pending: dict[tuple[int, int], asyncio.Task] = {}
        self.poller: asyncio.Task | None = None
        self._resource_cache: tuple[float, dict] | None = None
        self._resource_lock = asyncio.Lock()
        self._locks: dict[str, asyncio.Lock] = {}
        self._comment_budget: dict[tuple[str, str], int] = {}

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
        await self.client.close()

    async def handle(self, chat: Chat, text: str, mentions: tuple[int, ...] = ()):
        if not self.allowed(chat):
            return
        parts = text.split()
        command = parts[0].lower() if parts else "帮助"
        command = ALIASES.get(command, command)
        try:
            reply, image = await self._command(chat, command, parts[1:], mentions)
        except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
            reply, image = self._error_text(exc), None
        if (reply or image) and self.allowed(chat):
            await self.send(chat, reply, image)

    @staticmethod
    def _error_text(exc: Exception) -> str:
        """把异常翻成用户看得懂的一句话；意料之外的错误带堆栈写进日志。"""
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
        logger.warning("卫戍指令处理失败 (%s)", type(exc).__name__, exc_info=exc)
        return INTERNAL

    async def _command(self, chat: Chat, command: str, args: list[str], mentions=()):
        if chat.temporary_group and command not in {"帮助", "绑定", "解绑"}:
            return "临时私聊支持绑定、解绑和帮助。请在群内 @机器人 查询战绩或设置推送。", None
        if command == "帮助":
            if args and args[0] in {"文字", "text"}:
                return HELP, None
            return await self._help_card()
        if command in {"查", "查统计", "用户"}:
            if chat.group_id or chat.user_id not in self.settings.weishu_admin_ids:
                return "仅限授权管理员在私聊中使用。", None
            return await self._admin_query(chat, command, args)
        if command in {"排行", "周报"}:
            if chat.group_id is None:
                return GROUP_ONLY, None
            if command == "排行":
                return await self._rank(chat, args[0] if args else "")
            return await self._weekly_command(chat, args[0].lower() if args else "")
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
        if command not in {"查询", "战绩", "对局", "状态", "推送", "干员", "对比", "校准"}:
            return HELP, None
        if binding is None:
            return UNBOUND, None
        arg = args[0] if args else ""
        if command == "推送":
            return self._toggle(chat, binding, arg.lower()), None
        if command == "状态":
            last = (
                time.strftime("%m-%d %H:%M", time.localtime(binding.last_push))
                if binding.last_push
                else "暂无"
            )
            weekly = ""
            if chat.group_id is not None:
                weekly = f" · 本群周报{'开启' if self.store.weekly_enabled(chat.bot_id, chat.group_id) else '关闭'}"
            return (
                f"{binding.nickname}（{binding.channel}） · UID {binding.uid}\n"
                f"赛季 {binding.season or '暂无'} · 播报{'开启' if binding.push else '关闭'}{weekly}\n"
                f"上次播报 {last} · 轮询间隔 {self.settings.weishu_poll_seconds} 秒"
            ), None
        if command == "对比":
            if chat.group_id is None:
                return GROUP_ONLY, None
            return await self._compare(chat, binding, args, mentions)
        if command == "校准":
            _, _, records, _ = await self._records(binding, QUERY_REUSE_SECONDS)
            return analysis.calibration(records, BOSS_NAMES), None
        return await self._query(binding, command, arg, chat=chat)

    async def _login(self, chat: Chat):
        try:
            try:
                scan = await qr_start(self.proxy)
                qr = BytesIO()
                qrcode.make(scan["url"]).save(qr, format="PNG")
                if not self.allowed(chat):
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
                    f"新对局播报{'开启' if push else '关闭'}。发送 /卫戍 查询 查看赛季统计。"
                )
            except TimeoutError:
                result = "二维码已过期，请重新发送 /卫戍 绑定。"
            except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
                logger.warning("卫戍扫码绑定失败 (%s)", type(exc).__name__)
                result = "绑定失败，请确认森空岛账号已关联明日方舟角色，再发送 /卫戍 绑定。"
            if self.allowed(chat):
                await self.send(chat, result, None)
        except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
            logger.warning("卫戍绑定结果发送失败 (%s)", type(exc).__name__)
        finally:
            if self.pending.get(chat.owner) is asyncio.current_task():
                self.pending.pop(chat.owner, None)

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
        """赛季资源（干员、装备、盟约、背景图）对所有人一样，缓存 10 分钟。"""
        async with self._resource_lock:
            now = time.monotonic()
            if self._resource_cache and now - self._resource_cache[0] < 600:
                return self._resource_cache[1]
            resource = await self.client.get_garrison_resource(b.cred, b.uid)
            self._resource_cache = (time.monotonic(), resource)
            return resource

    async def _records(self, b: Binding, max_age: int = 0):
        """max_age 秒内拉过就直接用存档；同一个角色同时只拉一次，后到的请求等前一次的结果。
        返回 (资源, 赛季, 本赛季全部对局（最近的在前）, 这次是否联网拉取)。"""
        lock = self._locks.setdefault(b.uid, asyncio.Lock())
        async with lock:
            resource = await self._resource(b)
            season = (resource.get("versionInfo") or {}).get("seasonId") or ""
            if not season:
                raise SklandError("缺少赛季信息")
            last = self.store.last_fetch(b.uid, season)
            if max_age and last and time.time() - last < max_age:
                return resource, season, self.store.archived(b.uid, season), False
            fetched = await self.client.get_garrison_history(b.cred, b.uid, season)
            self.store.archive(b.uid, season, fetched, int(time.time()))
            self.store.prune_seasons(b.uid, KEEP_SEASONS)
            return resource, season, self.store.archived(b.uid, season), True

    async def _history(self, b: Binding):
        """强制拉一次森空岛战绩并存档（轮询用）。"""
        resource, season, records, _ = await self._records(b)
        return resource, season, records

    async def _help_card(self):
        resource = self._resource_cache[1] if self._resource_cache else {}
        try:
            image = await asyncio.to_thread(self._render, "帮助", resource, HELP_SECTIONS)
        except Exception as exc:  # noqa: BLE001 - 帮助卡画不出来就发文字
            logger.warning("卫戍帮助卡渲染失败 (%s)", type(exc).__name__)
            return HELP, None
        return HELP_TITLE + "\n看不到图片时发送 /卫戍 帮助 文字。", image

    async def _prefetch(self, urls) -> None:
        """渲染前并发下载缺的素材；失败只记日志，渲染时会逐张兜底或画占位。"""
        try:
            await assets.prefetch(self.store.path.parent / "assets", urls, self.proxy)
        except Exception as exc:  # noqa: BLE001
            logger.info("卫戍素材预取失败 (%s)", type(exc).__name__)

    async def _player(self, b: Binding) -> dict:
        player = {"uid": b.uid, "nickname": b.nickname, "channel": b.channel}
        url = self.store.avatar(b.uid, 86400)
        if url is None:
            try:
                info = await self.client.get_player_info(b.cred, b.uid)
                url = ((info.get("status") or {}).get("avatar") or {}).get("url") or ""
                self.store.save_avatar(b.uid, url)
            except (SklandError, httpx.HTTPError):
                url = ""
        player["avatar_url"] = url or None
        return player

    def _render(self, kind, resource, *args, **kwargs):
        with httpx.Client(proxy=self.proxy or None, trust_env=False, timeout=5) as client:
            cards = WeishuCards(self.store.path.parent / "assets", client, resource, self.settings.show_emote)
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
        lines = [
            f"结果：{'模拟成功' if analysis.is_win(record) else '模拟中断'}",
            f"模式：{analysis.mode_label(record)}，难度：{analysis.difficulty_label(record, season)}",
            f"分队：{band.get('initiatorName') or ''} {band.get('name') or ''}".strip(),
            f"阵容：{'、'.join(squad) or '无记录'}",
            f"击杀 {analysis.number(record.get('killCnt'))}，回合 {analysis.number(record.get('passRound'))}，"
            f"用时 {analysis.duration(record) // 60} 分钟，奖杯 {'+' if delta >= 0 else ''}{delta}",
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
        limit = self.settings.ai_comment_daily_limit
        budget_key = (umo or "", datetime.now(GAME_TIMEZONE).strftime("%Y-%m-%d"))
        if limit and self._comment_budget.get(budget_key, 0) >= limit:
            return ""
        self._comment_budget = {k: v for k, v in self._comment_budget.items() if k[1] == budget_key[1]}
        self._comment_budget[budget_key] = self._comment_budget.get(budget_key, 0) + 1
        prompt = "博士刚打完的这局卫戍协议：\n" + self._describe(record, resource, season, marks)
        try:
            text = await asyncio.wait_for(self.commenter(umo, COMMENT_SYSTEM, prompt), 15)
        except Exception as exc:  # noqa: BLE001 - 点评失败就用固定台词
            logger.info("卫戍点评生成失败 (%s)", type(exc).__name__)
            return ""
        text = re.sub(r"\s+", "", str(text or "")).strip("“”\"'「」『』")[:40]
        if text:
            self.store.save_comment(uid, key, text)
        return text

    # ---------- 个人查询 ----------
    async def _query(self, binding: Binding, kind: str, arg: str, admin: bool = False, chat: Chat | None = None):
        resource, season, records, _ = await self._records(binding, QUERY_REUSE_SECONDS)
        current = self.store.get(binding.destination)
        if not current or current.cred != binding.cred:
            return UNBOUND, None
        if current.season != season and (not current.push or not current.season):
            self.store.save(replace(current, season=season))
        if not records:
            return "本赛季还没有卫戍协议战绩。", None
        n = number(arg, 20 if admin else 10, 50 if admin else 20)
        player = await self._player(binding)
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
        else:
            await self._prefetch(assets.card_urls(resource, records=records, players=[player], bonds=True))
            args = (player, records)
        if admin:
            rows = records[:n] if kind == "战绩" else records
            passed = sum(bool(r.get("completeState")) for r in rows)
            caption = f"{binding.nickname} · 共 {len(rows)} 场，通过 {passed} 场（{passed / len(rows):.0%}）。"
        image = await asyncio.to_thread(self._render, kind, resource, *args, **kwargs)
        current = self.store.get(binding.destination)
        return (caption, image) if current and current.cred == binding.cred else (UNBOUND, None)

    # ---------- 群玩法 ----------
    async def _group_records(self, chat: Chat, max_age: int, max_fetch: int):
        """本群成员（在群里用过卫戍指令的已绑定博士）的本赛季对局。超过 max_fetch 人只用存档。"""
        members = self.store.group_bindings(chat.bot_id, chat.group_id)
        gate = asyncio.Semaphore(GROUP_CONCURRENCY)
        state = {"fetched": 0, "resource": None, "season": ""}

        async def load(b: Binding):
            async with gate:
                age = max_age if state["fetched"] < max_fetch else 10**9
                try:
                    res, season, records, did_fetch = await self._records(b, age)
                except SklandAuthError:
                    season = state["season"]
                    return b, (self.store.archived(b.uid, season) if season else [])
                state["resource"] = state["resource"] or res
                state["season"] = season
                state["fetched"] += did_fetch
                return b, records

        out = list(await asyncio.gather(*(load(b) for b in members)))
        return state["resource"], state["season"], out

    async def _rank(self, chat: Chat, key: str):
        label = RANK_KEYS.get(key, "奖杯" if not key else "")
        if not label:
            return "可以按 奖杯、最高、胜率、场次、击杀、本周 排行，例如 /卫戍 排行 胜率。", None
        resource, _, members = await self._group_records(chat, max_age=900, max_fetch=8)
        if not members or resource is None:
            return "本群还没有绑定后用过 /卫戍 指令的博士。", None
        start, end, _ = analysis.week_bounds(datetime.now(GAME_TIMEZONE))
        entries = []
        for b, records in members:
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
            entries.append({"player": await self._player(b), "summary": s, "week": week, "value": value,
                            "sort": (s["total"] > 0, *sort_key)})
        entries.sort(key=lambda e: e["sort"], reverse=True)
        await self._prefetch(assets.card_urls(resource, players=[e["player"] for e in entries]))
        note = "只统计在本群用过 /卫戍 指令的已绑定博士" + ("；胜率榜不足 5 局的排在后面" if label == "胜率" else "")
        image = await asyncio.to_thread(self._render, "排行", resource, entries, label, note)
        return "", image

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
        resource, _, mine, _ = await self._records(binding, 300)
        _, _, theirs, _ = await self._records(target, 300)
        if not mine or not theirs:
            return "有一方本赛季还没有战绩。", None
        left, right = await self._player(binding), await self._player(target)
        top = {s.char_id for recs in (mine, theirs) for s in analysis.operator_stats(recs)[:10]}
        await self._prefetch(assets.card_urls(resource, records=mine + theirs, char_ids=top, players=[left, right]))
        image = await asyncio.to_thread(self._render, "对比", resource, left, mine, right, theirs)
        return "", image

    async def _weekly_command(self, chat: Chat, arg: str):
        if arg in ON | OFF:
            enabled = arg in ON
            self.store.set_weekly(chat.bot_id, chat.group_id, enabled)
            if enabled:
                return f"已开启本群周报，每周一 {self.settings.weekly_hour}:00 后发上周战况。", None
            return "已关闭本群周报。", None
        weeks_ago = 1 if arg in {"上周", "last"} else 0
        image = await self._weekly_image(chat, weeks_ago)
        return ("本群还没有绑定后用过 /卫戍 指令的博士。", None) if image is None else ("", image)

    async def _weekly_image(self, chat: Chat, weeks_ago: int, now: float | None = None, skip_empty: bool = False):
        moment = datetime.fromtimestamp(now or time.time(), GAME_TIMEZONE)
        start, end, _ = analysis.week_bounds(moment, weeks_ago)
        resource, _, members = await self._group_records(chat, max_age=1800, max_fetch=10)
        if not members or resource is None:
            return None
        rows, awards = analysis.weekly([(b.nickname, b.user_id, records) for b, records in members], start, end)
        if skip_empty and not any(row.games for row in rows):
            return None
        players = {b.user_id: await self._player(b) for b, _ in members}
        await self._prefetch(assets.card_urls(resource, players=list(players.values())))
        label = "上周" if weeks_ago else "本周"
        return await asyncio.to_thread(self._render, "周报", resource, rows, awards, players, start, end, label)

    async def weekly_once(self, now: float | None = None):
        """每周一到点后，给开了周报的群发上周战况；没人打就不发。"""
        moment = datetime.fromtimestamp(now or time.time(), GAME_TIMEZONE)
        if moment.weekday() != 0 or moment.hour < self.settings.weekly_hour:
            return
        _, _, week_id = analysis.week_bounds(moment, 1)
        for bot_id, group_id, last in self.store.weekly_groups():
            if last == week_id:
                continue
            chat = Chat(bot_id, 0, group_id)
            if not self.allowed(chat):
                continue
            try:
                image = await self._weekly_image(chat, 1, now, skip_empty=True)
                if image is not None:
                    await self.send(chat, "卫戍协议 · 上周群周报", image)
                self.store.mark_weekly(bot_id, group_id, week_id)
            except Exception as exc:  # noqa: BLE001 - 一个群失败不影响别的群
                logger.warning("卫戍周报发送失败 (%s)", type(exc).__name__)

    # ---------- 给 AstrBot 模型用的战绩摘要 ----------
    async def tool_summary(self, chat: Chat, who: str = "") -> str:
        if chat.temporary_group is not None:
            return "临时会话里查不了卫戍战绩，请在群里或好友私聊里问。"
        who = (who or "").strip().lstrip("@")
        if not who or who in {"我", "自己", str(chat.user_id)}:
            target = self.store.get(chat)
            if target is None:
                return "提问的人还没绑定森空岛，可以让他发送 /卫戍 绑定。"
        elif chat.group_id is None:
            return "私聊里只能查提问者自己的卫戍战绩。"
        else:
            target = self._find_member(chat, [who], ())
            if target is None:
                return f"没找到「{who}」：对方没绑定，或者还没在本群用过 /卫戍 指令。"
        try:
            resource, season, records, _ = await self._records(target, 300)
        except SklandAuthError:
            return f"{target.nickname} 的森空岛凭证已失效，需要重新绑定。"
        if not records:
            return f"{target.nickname} 本赛季还没有卫戍协议战绩。"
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
            f"{analysis.difficulty_label(last, season)} {'成功' if analysis.is_win(last) else '中断'}，"
            f"奖杯 {analysis.trophy_delta(last):+d}"
        ) + (f"，高光：{'，'.join(marks)}" if marks else "")
        streak = f"{s['streak']} 连{'胜' if s['streak_win'] else '败'}"
        return (
            f"{target.nickname}（{target.channel}）卫戍协议 {version.get('phaseName') or season} 本赛季战绩：\n"
            f"共 {s['total']} 局，成功 {s['wins']}，中断 {s['losses']}，胜率 {s['win_rate']:.0%}；"
            f"当前奖杯 {s['current_trophy']}，赛季最高 {s['best_trophy']}；目前 {streak}；最近 5 局：{recent}。\n"
            f"常用分队：{fav_bands or '暂无'}；本命干员：{ops or '暂无'}；已获得成就：{earned or '暂无'}。\n"
            f"最近一局：{last_line}。\n"
            f"（数据来自森空岛，更新于 {datetime.now(GAME_TIMEZONE):%m-%d %H:%M}。"
            "请用你自己的口吻简短回答，不要编造这里没有的数据。）"
        )

    # ---------- 新对局播报 ----------
    async def _poll_loop(self):
        await asyncio.sleep(15)
        while True:
            try:
                await self.poll_once()
            except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
                logger.warning("卫戍轮询失败 (%s)", type(exc).__name__)
            try:
                await self.weekly_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning("卫戍周报检查失败 (%s)", type(exc).__name__)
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
        season = ((self._resource_cache[1].get("versionInfo") or {}).get("seasonId") if self._resource_cache else "")
        season = season or b.season
        if not season:
            return True
        interval = analysis.poll_interval(now, self.store.latest_end(b.uid, season), b.since, base)
        last = self.store.last_fetch(b.uid, season)
        return interval <= base or not last or now - last >= interval - 30

    async def poll_once(self):
        groups = defaultdict(list)
        now = time.time()
        for b in self.store.subscriptions():
            if not self.allowed(b.destination) or not self._poll_due(b, now):
                continue
            try:
                resource, season, records = await self._history(b)
                if not self._current(b):
                    continue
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
                        await self.send(Chat(b.bot_id, b.user_id), EXPIRED, None)
            except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
                logger.warning("卫戍战绩拉取失败 (%s)", type(exc).__name__)
            await asyncio.sleep(1.2)

        sent = 0
        for key, candidates in sorted(groups.items(), key=lambda pair: end_time(pair[1][0][1])):
            items = [item for item in candidates if self._current(item[0])]
            if not items:
                continue
            b, record, resource, _, season = items[0]
            try:
                players = [(await self._player(member), rec) for member, rec, *_ in items]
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
                    for (member, *_), member_marks in zip(items, marks, strict=True):
                        if member_marks:
                            label += f"\n{short_name(member.nickname)}：{'，'.join(member_marks)}"
                members = [item[0] for item in items]
                if not all(self._current(member) for member in members):
                    continue
                await self.send(b.destination, label, image)
                self.store.record_delivery(key, members, int(time.time()))
            except Exception as exc:  # noqa: BLE001 - isolate OneBot, storage and upstream failures
                logger.warning("卫戍播报失败 (%s)", type(exc).__name__)
                continue
            sent += 1
            if sent >= self.settings.weishu_max_push:
                break
