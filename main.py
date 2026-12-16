from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextvars import ContextVar

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import At, Image
from astrbot.api.star import Context, Star, StarTools, register

from .astr_store import AstrStore, qq_id
from .service import CommentError, WeishuService
from .settings import AppSettings
from .store import Chat

PLUGIN_NAME = "astrbot_plugin_closure_garrison"


def _parts(event: AstrMessageEvent) -> list[str]:
    return event.get_message_str().strip().removeprefix("/").split(maxsplit=1)


class WeishuCommandInput(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        return (
            bool(event.is_at_or_wake_command)
            and event.get_platform_name() == "aiocqhttp"
            and _parts(event)[:1] == ["卫戍"]
        )


def _group_role(event: AstrMessageEvent) -> str:
    """发消息的人在群里的身份（OneBot 群消息的 sender.role）；AstrBot 管理员按 admin 算。"""
    if event.is_admin():
        return "admin"
    raw = getattr(event.message_obj, "raw_message", None)
    sender = raw.get("sender") if isinstance(raw, Mapping) else None
    role = sender.get("role") if isinstance(sender, Mapping) else ""
    return role if role in {"owner", "admin", "member"} else ""


def _chat(event: AstrMessageEvent) -> Chat | None:
    user_id, bot_id = qq_id(event.get_sender_id()), qq_id(event.get_self_id())
    if user_id == bot_id:
        return None
    if not event.is_private_chat():
        # 能走到这里说明 AstrBot 已经认定这条消息是发给机器人的（唤醒词开头、@机器人或引用机器人），
        # 不再额外要求 @：AstrBot 默认用唤醒词 / 唤醒，群里大多直接发 /卫戍 查询
        if not event.get_group_id():
            return None
        return Chat(bot_id, user_id, group_id=qq_id(event.get_group_id()), role=_group_role(event))
    raw = getattr(event.message_obj, "raw_message", None)
    if isinstance(raw, Mapping) and raw.get("sub_type") == "group":
        sender = raw.get("sender")
        if (
            raw.get("message_type") != "private"
            or not isinstance(sender, Mapping)
            or qq_id(raw.get("user_id")) != user_id
            or ("user_id" in sender and qq_id(sender["user_id"]) != user_id)
            or ("self_id" in raw and qq_id(raw["self_id"]) != bot_id)
        ):
            return None
        return Chat(bot_id, user_id, temporary_group=qq_id(sender.get("group_id")))
    # 好友私聊：AstrBot 管理员（面板里设的管理员 ID）不用再填插件的 admin_ids 也能用管理指令
    return Chat(bot_id, user_id, role="admin" if event.is_admin() else "")


def _tool_chat(event: AstrMessageEvent) -> Chat:
    """模型工具调用时的提问者：群里不要求 @（能调到工具说明机器人已经被唤醒）。"""
    user_id, bot_id = qq_id(event.get_sender_id()), qq_id(event.get_self_id())
    if not event.is_private_chat() and event.get_group_id():
        return Chat(bot_id, user_id, group_id=qq_id(event.get_group_id()))
    raw = getattr(event.message_obj, "raw_message", None)
    if isinstance(raw, Mapping) and raw.get("sub_type") == "group":
        sender = raw.get("sender") if isinstance(raw.get("sender"), Mapping) else {}
        return Chat(bot_id, user_id, temporary_group=qq_id(sender.get("group_id") or 1))
    return Chat(bot_id, user_id)


@register(PLUGIN_NAME, "iownmmiku", "可露希尔的卫戍终端", "0.1.10")
class WeishuPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        settings = AppSettings.from_config(config)
        self.reply: ContextVar[tuple[Chat, AstrMessageEvent] | None] = ContextVar(
            "weishu_reply", default=None
        )
        self.settings = settings
        self.store = AstrStore(StarTools.get_data_dir(PLUGIN_NAME))
        self.service = WeishuService(
            settings, self.store, self._send, self._can_send, self._comment, self._wake_prefix
        )

    async def initialize(self):
        self.service.start()

    async def terminate(self):
        await self.service.stop()

    async def _comment(self, umo: str | None, system: str, prompt: str) -> str | None:
        """用 AstrBot 的聊天模型写一句可露希尔点评。"""
        provider_id = self.settings.ai_comment_provider
        if not provider_id and not umo:
            return None
        try:
            if not provider_id:
                provider_id = await self.context.get_current_chat_provider_id(umo)
            response = await self.context.llm_generate(
                chat_provider_id=provider_id, prompt=prompt, system_prompt=system
            )
        except Exception as exc:
            # 带上模型名，日志和 /卫戍 诊断 里才知道是哪个模型坏了
            raise CommentError(provider_id or "会话当前模型", exc) from exc
        return getattr(response, "completion_text", None)

    @filter.llm_tool(name="weishu_record")
    async def weishu_record(self, event: AstrMessageEvent, who: str = ""):
        """查询明日方舟「卫戍协议」本赛季战绩。用户问到自己或群友的卫戍协议战绩、胜率、奖杯、最近打得怎么样、本命干员时调用。

        Args:
            who(string): 要查谁。留空表示提问的人自己；也可以填群友的 QQ 号或游戏昵称。
        """
        if event.get_platform_name() != "aiocqhttp":
            return "卫戍战绩查询目前只支持 QQ（OneBot）。"
        try:
            chat = _tool_chat(event)
        except ValueError:
            return "无法识别提问者。"
        if chat.group_id is not None:
            self.store.touch_member(chat.bot_id, chat.group_id, chat.user_id)
        return self.service.localize(chat, await self.service.tool_summary(chat, who))

    @filter.custom_filter(WeishuCommandInput, False, priority=1000)
    async def weishu(self, event: AstrMessageEvent):
        """可露希尔的卫戍终端：卫戍协议战绩查询，发送 /卫戍 帮助 查看用法。"""
        event.should_call_llm(True)
        try:
            chat = _chat(event)
        except ValueError:
            return
        if chat is None or not event.unified_msg_origin:
            return
        origin = event.unified_msg_origin
        if chat.temporary_group is None:
            self.store.remember(chat, origin)
        if chat.group_id is not None:
            self.store.touch_member(chat.bot_id, chat.group_id, chat.user_id)
        mentions = tuple(
            int(qq)
            for part in event.get_messages() or ()
            if isinstance(part, At) and (qq := str(part.qq)).isdecimal() and int(qq) != chat.bot_id
        )
        token = self.reply.set((chat, event))
        try:
            parts = _parts(event)
            await self.service.handle(chat, parts[1] if len(parts) > 1 else "", mentions)
        finally:
            self.reply.reset(token)
            event.stop_event()

    def _wake_prefix(self, chat: Chat) -> str:
        """这个会话用的 AstrBot 唤醒词：正在回复的就看这条消息的会话，主动播报看记下的会话；
        有多个时取第一个，取不到返回空串（service 会退回 /）。"""
        reply = self.reply.get()
        umo = reply[1].unified_msg_origin if reply and reply[0] == chat else self.store.route(chat)
        prefixes = self.context.get_config(umo=umo).get("wake_prefix")
        if isinstance(prefixes, str):
            prefixes = [prefixes]
        return next((p for p in prefixes or () if isinstance(p, str) and p.strip()), "")

    def _can_send(self, chat: Chat) -> bool:
        reply = self.reply.get()
        if reply and reply[0] == chat:
            return True
        return chat.temporary_group is None and bool(self.store.route(chat))

    async def _send(self, chat: Chat, text: str, png: bytes | None, mention: int | None = None):
        chain = MessageChain()
        if mention and chat.group_id is not None:
            chain.chain.append(At(qq=str(mention)))
            text = " " + text if text else text
        if text:
            chain.message(text)
        if png:
            chain.chain.append(Image.fromBytes(png))
        reply = self.reply.get()
        if reply and reply[0] == chat:
            event = reply[1]
            if chat.temporary_group is not None:
                raw_send = getattr(getattr(event, "bot", None), "send_private_msg", None)
                if not callable(raw_send):
                    raise RuntimeError("当前 OneBot 会话无法回复")
                segments = []
                if text:
                    segments.append({"type": "text", "data": {"text": text}})
                if png:
                    segments.append({"type": "image", "data": {"file": chain.chain[-1].file}})
                result = await asyncio.wait_for(
                    raw_send(
                        group_id=chat.temporary_group,
                        user_id=chat.user_id,
                        self_id=chat.bot_id,
                        message=segments,
                    ),
                    timeout=12,
                )
                if not isinstance(result, Mapping) or not result.get("message_id"):
                    raise RuntimeError("OneBot 未确认临时私聊发送成功")
            else:
                await event.send(chain)
            return
        origin = self.store.route(chat)
        if not origin or not await self.context.send_message(origin, chain):
            logger.warning("卫戍播报会话不可用")
            raise RuntimeError("找不到卫戍播报会话")
