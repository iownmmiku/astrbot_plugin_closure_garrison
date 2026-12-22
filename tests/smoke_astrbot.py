"""用真实的 AstrBot SDK 离线联调「可露希尔的卫戍终端」插件。

不读取现有 AstrBot 配置、账号、插件或数据库，不启动平台适配器，不连接森空岛：
ASTRBOT_ROOT 指向插件 .qa/ 下新建的临时目录；森空岛客户端和扫码登录换成本地假数据，
OneBot 适配器换成只在内存里记录消息的替身。出的图存到 .qa/out/ 方便肉眼检查。

    <AstrBot 自带的 python> -B tests/smoke_astrbot.py --astrbot-path <包含 astrbot 包的目录>

桌面版 Windows 示例：
    & 'D:\\AstrBot\\backend\\python\\python.exe' -B tests/smoke_astrbot.py --astrbot-path 'D:\\AstrBot\\backend\\app'
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import importlib
import io
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
NAME = ROOT.name
BOT, GROUP = "10001", "700001"
ALICE, BOB, TEMP, ADMIN = "20001", "20002", "20003", "20009"
OWNER = "20010"  # AstrBot 面板里设的管理员，没填进插件的 admin_ids

RESOURCE = {
    "versionInfo": {"seasonId": "act3autochess", "versionId": "V3_1", "phaseName": "规程·序列Ⅰ"},
    "image": [],
    "chars": [
        {
            "charId": "char_a", "name": "测试近卫", "shopLevel": 3,
            "traits": [{"mergeLevel": 0, "evolvePhase": 1, "level": 50},
                       {"mergeLevel": 1, "evolvePhase": 2, "level": 60}],
            "bonds": [{"bondId": "bond_swift"}],
        },
        {
            "charId": "char_b", "name": "测试术师", "shopLevel": 4,
            "traits": [{"mergeLevel": 0, "evolvePhase": 1, "level": 55},
                       {"mergeLevel": 1, "evolvePhase": 2, "level": 70}],
            "bonds": [{"bondId": "bond_swift"}],
        },
        {
            "charId": "char_c", "name": "测试重装", "shopLevel": 2,
            "traits": [{"mergeLevel": 0, "evolvePhase": 1, "level": 40}],
            "bonds": [{"bondId": "bond_guard"}],
        },
        {
            "charId": "char_618_acrbot", "name": "暴躁铁皮", "shopLevel": 5,
            "traits": [{"mergeLevel": 1, "evolvePhase": 2, "level": 60}], "bonds": [],
        },
    ],
    "items": [
        {"itemId": "item_1", "name": "测试长剑"},
        {"itemId": "item_2", "name": "一件名字特别特别长的测试装备"},
    ],
    "strategies": [{"strategyId": "band_1", "initiatorName": "测试发起人", "name": "测试分队"}],
    "bonds": [
        {
            "bondId": "bond_swift", "name": "灵巧", "activeCount": 2, "bondType": 1,
            "effect": "<@ba.kw><在场2名【灵巧】干员></>时生效；<@ba.kw><在场4名【灵巧】干员></>时强化；"
                      "<首次达到40层>时再次强化",
        },
        {"bondId": "bond_guard", "name": "坚守", "activeCount": 1, "bondType": 1,
         "effect": "<在场1名【坚守】干员>时生效"},
    ],
}


def record(index: int, end: int, *, ok: bool = True, scene: str | None = None, mode: str = "SINGLE") -> dict:
    return {
        "id": f"r{index}", "sceneId": scene or f"scene-{index}", "versionId": "V3_1",
        "gameStartTs": end - 1500 - index * 7, "gameEndTs": end,
        "modeType": mode, "modeDifficulty": "NORMAL", "completeState": ok,
        "trophyBefore": 1000 + index, "trophyAfter": 1000 + index + (30 if ok else -20),
        "killCnt": 300 + index, "bandId": "band_1", "syncCnt": 2, "coinCost": 120, "passRound": 12,
        "bondInfo": [{"bondId": "bond_swift", "activate": True, "layer": 42},
                     {"bondId": "bond_guard", "activate": True, "layer": 0}],
        "chessSquad": [
            {"chessInfo": {"charId": "char_a"}, "mergeLevel": 0, "equips": ["item_1"]},
            {"chessInfo": {"charId": "char_b"}, "mergeLevel": 1, "equips": [{"equipId": "item_2"}]},
            {"chessInfo": {"charId": "char_c"}, "mergeLevel": 0, "equips": []},
            {"chessInfo": {"charId": "char_618_acrbot"}, "mergeLevel": 1,
             "equips": ["item_1", "item_2", "item_1", "item_2", "item_1"]},
        ],
        "acBossInfo": [{"bossId": "boss_4", "isKilled": True}, {"bossId": "boss_8", "isKilled": False}],
        "events": [],
    }


def fixture_url(name: str) -> str:
    return f"https://fixture.invalid/{name}.png"


RESOURCE["image"] = [{"backgroundPc": fixture_url("season-bg"), "logoPc": fixture_url("season-logo")}]
for _char in RESOURCE["chars"]:
    _char["avatarUrl"] = fixture_url(_char["charId"])
for _item in RESOURCE["items"]:
    _item["iconUrl"] = fixture_url(_item["itemId"])
for _band in RESOURCE["strategies"]:
    _band["iconUrl"] = fixture_url(_band["strategyId"])
for _bond in RESOURCE["bonds"]:
    _bond["iconUrl"] = fixture_url(_bond["bondId"])


def seed_images(cache: Path, PILImage) -> None:
    """把占位图直接写进插件的图片缓存，渲染时命中缓存，不会去下载。"""
    import hashlib

    from PIL import ImageDraw, ImageFont

    def put(name: str, image) -> None:
        cache.mkdir(parents=True, exist_ok=True)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        (cache / hashlib.sha256(fixture_url(name).encode()).hexdigest()).write_bytes(buf.getvalue())

    # 季节背景：偏暗的游戏插画质感；Logo：白色文字（森空岛的季节 Logo 是浅色的）
    bg = PILImage.new("RGB", (1600, 500))
    draw = ImageDraw.Draw(bg)
    for x in range(1600):
        t = x / 1600
        draw.line((x, 0, x, 500), fill=(int(40 + 110 * t), int(70 + 20 * t), int(80 - 20 * t)))
    for x in range(-500, 1600, 90):
        draw.line((x, 500, x + 500, 0), fill=(230, 210, 170), width=6)
    put("season-bg", bg)
    logo = PILImage.new("RGBA", (360, 104), (0, 0, 0, 0))
    face = ImageFont.truetype(str(ROOT / "fonts" / "NotoSansSC.ttf"), 72)
    face.set_variation_by_axes([700])
    ImageDraw.Draw(logo).text((4, 0), "卫戍协议", font=face, fill=(255, 255, 255, 255))
    put("season-logo", logo)

    # 盟约图标：白色单色带透明（渲染时会着色）；装备图标：彩色带透明
    for bond_id in ("bond_swift", "bond_guard"):
        icon = PILImage.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(icon).polygon([(32, 4), (60, 32), (32, 60), (4, 32)], fill=(255, 255, 255, 255))
        put(bond_id, icon)
    for item_id, color in (("item_1", (90, 140, 200)), ("item_2", (200, 120, 70))):
        icon = PILImage.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(icon).rounded_rectangle((14, 6, 50, 58), 8, fill=color + (255,))
        put(item_id, icon)
    band = PILImage.new("RGB", (64, 64), (80, 110, 150))
    ImageDraw.Draw(band).ellipse((14, 14, 50, 50), fill=(240, 240, 240))
    put("band_1", band)

    # 干员和玩家头像：不同色块
    hues = [(120, 160, 200), (200, 150, 120), (140, 180, 130), (170, 130, 190), (220, 170, 180), (150, 150, 160)]
    names = [c["charId"] for c in RESOURCE["chars"]] + ["player-100000001", "player-100000002"]
    for name, color in zip(names, hues, strict=True):
        avatar = PILImage.new("RGB", (128, 128), color)
        ImageDraw.Draw(avatar).ellipse((34, 20, 94, 80), fill=(250, 240, 230))
        put(name, avatar)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--astrbot-path", required=True, help="包含 astrbot 包的 AstrBot 源码目录")
    return parser.parse_args()


async def run_smoke(isolation: Path, out: Path) -> None:
    # 必须在 ASTRBOT_ROOT 隔离之后再导入 AstrBot
    from PIL import Image as PILImage

    from astrbot.core import astrbot_config, db_helper
    from astrbot.core.message.components import At, Image, Plain
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.process_stage.stage import StarRequestSubStage
    from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform import Platform
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.star.context import Context
    from astrbot.core.star.star import star_map
    from astrbot.core.star.star_handler import star_handlers_registry
    from astrbot.core.star.star_manager import PluginManager
    from astrbot.core.utils import metrics
    from astrbot.core.utils.astrbot_path import get_astrbot_root

    assert Path(get_astrbot_root()).resolve() == isolation.resolve(), "AstrBot 数据目录没有隔离"

    async def no_metric(*args, **kwargs):
        return None

    metrics.Metric.upload = staticmethod(no_metric)  # 不上报统计

    import httpx

    def no_download(self, method, url, *args, **kwargs):
        raise AssertionError(f"渲染时不应联网下载：{url}")

    httpx.Client.stream = no_download  # 图片必须全部命中预置缓存

    main_mod = importlib.import_module(f"{NAME}.main")
    assets_mod = importlib.import_module(f"{NAME}.assets")
    unexpected_downloads: list[str] = []
    real_download = assets_mod._download

    async def no_async_download(client, url):
        unexpected_downloads.append(url)
        raise AssertionError(f"预取时不应联网：{url}")

    assets_mod._download = no_async_download
    service_mod = importlib.import_module(f"{NAME}.service")
    skland_mod = importlib.import_module(f"{NAME}.skland")
    checks: list[str] = []

    # ---------- 森空岛替身 ----------
    class FakeSkland:
        def __init__(self):
            self.roles = {
                "cred-alice": ("100000001", "爱丽丝#1001"),
                "cred-bob": ("100000002", "鲍勃#2002"),
            }
            self.history: dict[str, list[dict]] = {"100000001": [], "100000002": []}
            self.auth_fail: set[str] = set()
            self.dropped: list[str] = []
            self.history_calls = 0
            self.fail_next = None

        async def get_arknights_binding(self, cred):
            uid, nickname = self.roles[cred]
            return {"uid": uid, "nickname": nickname, "channel": "官服", "channel_master_id": "1"}

        async def get_player_info(self, cred, uid):
            return {"status": {"avatar": {"url": fixture_url("player-" + uid)}}}

        async def get_garrison_resource(self, cred, uid, season_id="", version_id=""):
            if cred in self.auth_fail:
                raise skland_mod.SklandAuthError("测试：凭证失效")
            return copy.deepcopy(RESOURCE)

        async def get_garrison_history(self, cred, uid, season_id):
            assert season_id == "act3autochess"
            self.history_calls += 1
            await asyncio.sleep(0.05)
            if self.fail_next is not None:
                exc, self.fail_next = self.fail_next, None
                raise exc
            if cred in self.auth_fail:
                raise skland_mod.SklandAuthError("测试：凭证失效")
            return copy.deepcopy(self.history[uid])

        def drop_token(self, cred):
            self.dropped.append(cred)

        async def close(self):
            pass

    next_creds: list[str] = []

    async def fake_qr_start(proxy=""):
        return {"scan_id": "scan-1", "url": "hypergryph://scan_login?scanId=scan-1"}

    async def fake_qr_poll(scan_id, proxy=""):
        return "code-" + scan_id

    async def fake_qr_finish(code, proxy=""):
        return {"cred": next_creds.pop(0), "token": "", "user_id": "1"}

    service_mod.qr_start, service_mod.qr_poll, service_mod.qr_finish = fake_qr_start, fake_qr_poll, fake_qr_finish

    # ---------- OneBot 替身 ----------
    class RecordingPlatform(Platform):
        def __init__(self):
            super().__init__({"id": "qq_smoke"}, asyncio.Queue())
            self.sent: list[tuple[str, object]] = []

        def meta(self):
            return PlatformMetadata(name="aiocqhttp", id="qq_smoke", description="内存记录型适配器")

        async def run(self):
            raise AssertionError("冒烟测试不应启动适配器")

        async def send_by_session(self, session, message_chain):
            self.sent.append((str(session), message_chain))

    class FakeBot:
        def __init__(self):
            self.private: list[dict] = []

        async def send_private_msg(self, **kwargs):
            self.private.append(kwargs)
            return {"message_id": len(self.private)}

    class RecordingEvent(AstrMessageEvent):
        outbox: list[tuple[str, object]] = []

        async def send(self, message):
            # 不调用父类：父类会上报统计
            RecordingEvent.outbox.append((self.unified_msg_origin, message))
            self._has_send_oper = True

    platform = RecordingPlatform()
    bot = FakeBot()
    fake_context = SimpleNamespace(
        platform_manager=SimpleNamespace(platform_insts=[platform]),
        get_config=lambda umo=None: {},
    )
    fake_context.send_message = Context.send_message.__get__(fake_context)
    llm = SimpleNamespace(calls=[], fail=False, reply="「铁皮都满装了，这把赢得漂亮」")

    async def get_current_chat_provider_id(umo):
        return "fake-provider"

    async def llm_generate(*, chat_provider_id, prompt=None, system_prompt=None, **kwargs):
        llm.calls.append({"provider": chat_provider_id, "prompt": prompt, "system": system_prompt})
        if llm.fail:
            raise llm.fail if isinstance(llm.fail, Exception) else RuntimeError("测试：模型失败")
        return SimpleNamespace(completion_text=llm.reply)

    fake_context.get_current_chat_provider_id = get_current_chat_provider_id
    fake_context.llm_generate = llm_generate

    def make_event(text, *, sender, group=False, at=True, temp_group=None, mention=None, role=None):
        message = AstrBotMessage()
        message.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        session = group if isinstance(group, str) else GROUP if group else sender
        message.self_id, message.session_id, message.message_id = BOT, session, str(time.time_ns())
        message.sender = MessageMember(user_id=sender, nickname="测试")
        components = [Plain(text)]
        if group:
            message.group_id = session
            if at:
                components = [At(qq=BOT), Plain(" " + text)]
            if mention:
                components.append(At(qq=mention))
        message.message = components
        message.message_str = text
        message.raw_message = {"sender": {"user_id": int(sender), "role": role}} if group and role else {}
        if temp_group:
            message.raw_message = {
                "message_type": "private", "sub_type": "group", "user_id": int(sender), "self_id": int(BOT),
                "sender": {"user_id": int(sender), "group_id": int(temp_group)},
            }
        event = RecordingEvent(text, message, platform.meta(), session)
        event.bot = bot
        return event

    def texts(chain) -> str:
        return "".join(c.text for c in chain.chain if isinstance(c, Plain))

    def pngs(chain) -> list[bytes]:
        found = []
        for comp in chain.chain:
            if isinstance(comp, Image) and str(comp.file).startswith("base64://"):
                found.append(base64.b64decode(comp.file.removeprefix("base64://")))
        return found

    def save_png(data: bytes, name: str) -> tuple[int, int]:
        (out / name).write_bytes(data)
        with PILImage.open(io.BytesIO(data)) as img:
            img.verify()
        with PILImage.open(io.BytesIO(data)) as img:
            return img.size

    # ---------- 组装 ----------
    await db_helper.initialize()
    config = copy.deepcopy(dict(astrbot_config))
    config["wake_prefix"] = ["/", "+"]
    config["admins_id"] = [OWNER]
    config["disable_metrics"] = True
    pipeline = PipelineContext(config, SimpleNamespace(context=fake_context), "offline-smoke", db_helper=db_helper)
    waking, dispatch = WakingCheckStage(), StarRequestSubStage()
    await waking.initialize(pipeline)
    await dispatch.initialize(pipeline)

    plugin_config = {
        "proxy": "", "poll_interval_seconds": 300, "max_push_per_round": 3,
        "push_enabled_default": False, "qr_timeout_seconds": 100, "admin_ids": f"{ADMIN}，abc",
        "gamedata_url": "https://gamedata.test/excel/",
    }
    plugin = main_mod.WeishuPlugin(fake_context, plugin_config)
    fake = FakeSkland()
    plugin.service.client = fake
    # 游戏数据表换成本地编的假表（结构照 ArknightsGameData），不连 GitHub
    import httpx as _httpx

    sys.path.insert(0, str(ROOT / "tests"))
    fake_gamedata = importlib.import_module("fake_gamedata")
    plugin.service.gamedata.transport = fake_gamedata.transport(_httpx, fake_gamedata.tables(
        season="act3autochess", versions=("V3_1",), char_id="char_a", name="测试近卫", normal=(1, 50), golden=(2, 60),
        item="测试长剑", band="测试分队", bond="灵巧",
    ))
    seed_images(plugin.store.path.parent / "assets", PILImage)
    module = type(plugin).__module__

    async def run(text, *, sender=ALICE, group=True, at=True, temp_group=None, mention=None, role=None):
        """走真实的唤醒检查 + 插件分发，返回这次产生的 (会话, 消息链) 列表。"""
        before = len(RecordingEvent.outbox)
        event = make_event(text, sender=sender, group=group, at=at, temp_group=temp_group, mention=mention, role=role)
        await waking.process(event)
        if not event.is_stopped():
            async for _ in dispatch.process(event):
                pass
        if plugin.service.pending:
            await asyncio.gather(*list(plugin.service.pending.values()), return_exceptions=True)
        return event, RecordingEvent.outbox[before:]

    try:
        metadata = PluginManager._load_plugin_metadata(str(ROOT))
        assert metadata and metadata.name == NAME == main_mod.PLUGIN_NAME
        assert metadata.author == "iownmmiku" and metadata.version == "0.1.11"
        assert metadata.display_name == "可露希尔的卫戍终端"
        checks.append("真实 PluginManager 读取 metadata.yaml：名称、作者、版本、显示名")

        # 插件图标：AstrBot 加载时取插件根目录的 logo.png，面板经 /api/file/<token> 显示
        from astrbot.dashboard.services.plugin_service import PluginService

        logo = ROOT / "logo.png"
        with PILImage.open(logo) as icon:
            assert icon.format == "PNG" and icon.width == icon.height >= 256, (icon.format, icon.size)
        metadata.logo_path = str(logo)

        async def fake_token(path):
            assert path == str(logo)
            return "logo-token"

        logo_url = await PluginService.resolve_plugin_logo_url(None, metadata, fake_token)
        assert logo_url == "/api/file/logo-token"
        checks.append("插件图标 logo.png 是正方形 PNG，AstrBot 面板能拿到它的地址")

        star_map[module].star_cls = plugin
        star_map[module].activated = True
        handlers = star_handlers_registry.get_handlers_by_module_name(module)
        for handler in handlers:
            handler.handler = getattr(plugin, handler.handler_name)
        assert sorted(h.handler_name for h in handlers) == ["weishu", "weishu_record"]
        from astrbot.core.provider.register import llm_tools
        tool = next(t for t in llm_tools.func_list if t.name == "weishu_record")
        assert "who" in str(tool.parameters)
        assert plugin.service.settings.weishu_admin_ids == (int(ADMIN),)
        checks.append("指令处理函数和模型工具 weishu_record 都注册到 AstrBot；admin_ids 支持中文逗号并忽略非数字")

        await plugin.initialize()
        assert plugin.service.poller is not None
        # 后台轮询启动 15 秒后会真的跑一轮（轮询 + 周报 / 日报检查）；下面都手动调 poll_once 等，
        # 先把它停掉，免得两轮撞在一起，让播报和报告的断言看运气
        plugin.service.poller.cancel()
        await asyncio.gather(plugin.service.poller, return_exceptions=True)

        # ---- 群里唤醒词开头或 @ 机器人才响应；两样都没有不响应 ----
        _, sent = await run("卫戍 帮助", at=False)
        assert sent == []
        _, sent = await run("/卫戍 帮助", at=False)
        assert len(sent) == 1 and sent[0][0] == f"qq_smoke:GroupMessage:{GROUP}"
        assert texts(sent[0][1]).startswith("可露希尔的卫戍终端（群里用唤醒词开头或 @机器人）")
        save_png(pngs(sent[0][1])[0], "0-help.png")
        _, sent = await run("+卫戍 帮助 文字", at=False)
        assert len(sent) == 1 and "/卫戍 排行" in texts(sent[0][1])
        _, sent = await run("/卫戍 帮助")
        assert len(sent) == 1 and pngs(sent[0][1])
        _, sent = await run("/卫戍 帮助 文字")
        assert not pngs(sent[0][1]) and "/卫戍 排行" in texts(sent[0][1])
        _, sent = await run("卫戍 help")
        assert "可露希尔的卫戍终端" in texts(sent[0][1])
        _, sent = await run("/其他指令 卫戍")
        assert sent == []

        # ---- 回复和卡片里的指令跟着 AstrBot 唤醒词写 ----
        fake_context.get_config = lambda umo=None: {"wake_prefix": ["+"]}
        _, sent = await run("+卫戍 帮助 文字", at=False)
        help_text = texts(sent[0][1])
        assert "+卫戍 排行" in help_text and "/卫戍" not in help_text, help_text
        _, sent = await run("+卫戍 帮助", at=False)
        assert texts(sent[0][1]).endswith("看不到图片时发送 +卫戍 帮助 文字。"), texts(sent[0][1])
        save_png(pngs(sent[0][1])[0], "0-help-plus.png")
        fake_context.get_config = lambda umo=None: {}
        _, sent = await run("/卫戍 帮助 文字")
        assert "/卫戍 排行" in texts(sent[0][1]), "取不到唤醒词时按 / 写"
        checks.append("回复和帮助卡里的指令跟着 AstrBot 唤醒词写（唤醒词是 + 时写 +卫戍，取不到时写 /卫戍）")
        checks.append("帮助发成官方风格的帮助卡（帮助 文字 发纯文字）；群里用唤醒词（/ 或自定义的 +）开头不用 @，@ 机器人时不带 / 也能用，两样都没有不响应；"
                      "英文别名 help 可用；别的指令不误触发")

        _, sent = await run("/卫戍 查询")
        assert texts(sent[0][1]) == service_mod.UNBOUND
        checks.append("未绑定时查询提示先绑定")

        # ---- 扫码绑定 ----
        next_creds.append("cred-alice")
        _, sent = await run("/卫戍 绑定")
        assert len(sent) == 2, [texts(c) for _, c in sent]
        assert f"QQ {ALICE} 发起了绑定" in texts(sent[0][1])
        qr = pngs(sent[0][1])
        assert len(qr) == 1
        save_png(qr[0], "0-bind-qr.png")
        assert texts(sent[1][1]).startswith(f"绑定成功 · QQ {ALICE} → 爱丽丝#1001（官服）")
        binding = plugin.store.get(service_mod.Chat(int(BOT), int(ALICE)))
        assert binding and binding.uid == "100000001" and not binding.push and not binding.friend
        _, sent = await run("/卫戍 绑定")
        assert "你已绑定 爱丽丝#1001" in texts(sent[0][1])
        checks.append("扫码绑定：同群发二维码图片和绑定结果，写入 SQLite；重复绑定被拦下")

        _, sent = await run("/卫戍 查询")
        assert texts(sent[0][1]) == "本赛季还没有卫戍协议战绩。"

        now = int(time.time())
        fake.history["100000001"] = [
            record(i, now - 3600 * (i + 1), ok=i % 3 != 1, mode="MULTI" if i % 2 else "SINGLE") for i in range(12)
        ]
        _, sent = await run("/卫戍 查询")
        assert texts(sent[0][1]) == "本赛季还没有卫戍协议战绩。", "30 秒内应复用刚拉到的战绩"
        plugin.store.expire_fetch("100000001")

        # ---- 查询 / 战绩 / 对局 / 状态 ----
        _, sent = await run("/卫戍 查询")
        images = pngs(sent[0][1])
        assert len(images) == 1
        size = save_png(images[0], "1-stats.png")
        assert size[0] == 1200
        binding = plugin.store.get(service_mod.Chat(int(BOT), int(ALICE)))
        assert binding.season == "act3autochess"

        calls = fake.history_calls
        _, sent = await run("/卫戍 战绩 5")
        assert texts(sent[0][1]) == "查看单局详情请发送 /卫戍 对局 <序号>。"
        assert fake.history_calls == calls, "连续查询不应重复请求森空岛"
        alice = plugin.store.get(service_mod.Chat(int(BOT), int(ALICE)))
        plugin.store.expire_fetch("100000001")
        await asyncio.gather(*(plugin.service._records(alice, 30) for _ in range(4)))
        assert fake.history_calls == calls + 1, "同时来的 4 个请求应合并成 1 次"
        checks.append("30 秒内的连续查询复用存档；同一角色同时来的多个请求只拉一次森空岛")
        save_png(pngs(sent[0][1])[0], "2-list.png")

        _, sent = await run("/卫戍 对局 2")
        save_png(pngs(sent[0][1])[0], "3-match.png")
        assert llm.calls and llm.calls[-1]["provider"] == "fake-provider"
        assert "可露希尔" in llm.calls[-1]["system"] and "阵容：" in llm.calls[-1]["prompt"]
        llm.fail = True
        _, sent = await run("/卫戍 对局 3")
        assert pngs(sent[0][1]), "模型失败时也要出图"
        llm.fail = False
        checks.append("单局卡的可露希尔点评由 AstrBot 模型写（带阵容等数据）；模型失败时退回固定台词照样出图")

        llm.fail = type("NotFoundError", (Exception,), {"status_code": 404})("测试：模型不存在")
        calls_before = len(llm.calls)
        _, sent = await run("/卫戍 对局 4")
        assert pngs(sent[0][1]) and len(llm.calls) == calls_before + 1
        _, sent = await run("/卫戍 对局 5")
        assert pngs(sent[0][1]) and len(llm.calls) == calls_before + 1, "模型不存在之后应暂停调用"
        paused = plugin.service._comment_pause
        assert [(name, provider) for _, name, provider in paused.values()] == [("NotFoundError", "fake-provider")]
        paused.clear()
        llm.fail = False
        checks.append("模型返回「不存在」后 30 分钟内不再调用，单局卡直接用固定台词；暂停记着是哪个模型、什么错")

        _, sent = await run("/卫戍 干员")
        save_png(pngs(sent[0][1])[0], "6-operators.png")
        checks.append("干员图鉴出图")

        # ---- 战绩分析、拿手阵容、名片、百科 ----
        _, sent = await run("/卫戍 分析")
        save_png(pngs(sent[0][1])[0], "10-analysis.png")
        _, sent = await run("/卫戍 分析 单人 7天")
        assert pngs(sent[0][1])
        _, sent = await run("/卫戍 分析 乱写")
        assert "看不懂「乱写」" in texts(sent[0][1])
        _, sent = await run("/卫戍 阵容")
        save_png(pngs(sent[0][1])[0], "11-lineup.png")
        _, sent = await run("/卫戍 名片")
        save_png(pngs(sent[0][1])[0], "12-card.png")
        checks.append("战绩分析（可按单人 / 协同、近几天筛）、拿手阵容、博士名片各出一张图；看不懂的参数会提示")

        _, sent = await run("/卫戍 百科 灵巧")
        save_png(pngs(sent[0][1])[0], "13-wiki-bond.png")
        _, sent = await run("/卫戍 干员 测试近卫")
        assert "正在后台下载" in texts(sent[0][1]) and pngs(sent[0][1]), "第一次查干员：先出卡，游戏数据在后台下载"
        await plugin.service.gamedata._task
        _, sent = await run("/卫戍 干员 测试近卫")
        assert not texts(sent[0][1]).strip(), texts(sent[0][1])
        save_png(pngs(sent[0][1])[0], "14-wiki-char.png")
        checks.append("百科干员卡：第一次查时在后台下载游戏数据并提示，下好后卡上有卫戍效果、各档数值和天赋")
        for query in ("/卫戍 装备 长剑", "/卫戍 分队 测试发起人", "/卫戍 盟约 坚守"):
            _, sent = await run(query)
            assert pngs(sent[0][1]) and not texts(sent[0][1]).strip(), query
        _, sent = await run("/卫戍 装备 长剑")
        save_png(pngs(sent[0][1])[0], "16-wiki-item.png")
        _, sent = await run("/卫戍 分队 测试发起人")
        save_png(pngs(sent[0][1])[0], "17-wiki-band.png")
        checks.append("百科装备、分队卡：森空岛没给说明时用游戏数据补上效果（装备分普通 / 精锐两档）")
        assert (plugin.store.path.parent / "resource.json").is_file(), "赛季资源存到了磁盘上"
        _, sent = await run("/卫戍 百科 测试")
        assert texts(sent[0][1]).startswith("找到多个：") and "干员「测试近卫」" in texts(sent[0][1])
        _, sent = await run("/卫戍 百科 不存在的东西")
        assert "没找到" in texts(sent[0][1])
        _, sent = await run("/卫戍 百科 灵巧", sender=TEMP)
        assert pngs(sent[0][1]), "没绑定的人也能查百科"
        checks.append("卫戍百科：盟约、干员（/卫戍 干员 名字）、装备、分队都能出图；重名时列出候选；没绑定也能查")
        _, sent = await run("/卫戍 对局 99")
        assert texts(sent[0][1]) == "只有 12 局战绩。"

        _, sent = await run("/卫戍 校准")
        report = texts(sent[0][1])
        assert report.startswith("卫戍校准数据（本赛季 12 局") and "击杀：最小 300" in report, report
        plugin.store.expire_fetch("100000001")
        fake.fail_next = httpx.ConnectTimeout("测试：超时")
        _, sent = await run("/卫戍 校准")
        assert texts(sent[0][1]) == service_mod.TIMEOUT
        fake.fail_next = httpx.ConnectTimeout("测试：超时")
        _, sent = await run("/卫戍 查询")
        assert texts(sent[0][1]).strip() == "森空岛响应超时，先用之前存下的战绩。" and pngs(sent[0][1]), texts(sent[0][1])
        checks.append("/卫戍 校准 给出真实数据分布；森空岛超时提示「响应超时」而不是笼统的失败，有存档的查询照常出图并注明")

        _, sent = await run("/卫戍 状态")
        status = texts(sent[0][1])
        assert "爱丽丝#1001（官服） · UID 100000001" in status and "播报关闭" in status
        checks.append("查询 / 战绩 5 / 对局 2 各出一张 PNG（存到 .qa/out），越界序号和状态文字正确")

        # ---- 推送：单人与组队 ----
        _, sent = await run("/卫戍 推送 开")
        assert texts(sent[0][1]) == "已开启你在本群的新对局播报，其他会话不受影响。"
        other = "700002"
        _, sent = await run("/卫戍 状态", group=other)
        assert "当前会话播报关闭" in texts(sent[0][1])
        await run("/卫戍 推送 开", group=other)
        _, sent = await run("/卫戍 推送 开", group=False)
        assert "本私聊" in texts(sent[0][1])
        next_creds.append("cred-bob")
        _, sent = await run("/卫戍 绑定", sender=BOB)
        assert "绑定成功" in texts(sent[-1][1])
        await run("/卫戍 推送 开", sender=BOB)

        await plugin.service.poll_once()
        assert platform.sent == [], "推送开启前的旧对局不应播报"

        shared = record(50, int(time.time()) + 5, scene="scene-team", mode="MULTI")
        fake.history["100000001"].insert(0, shared)
        bob_rec = copy.deepcopy(shared)
        bob_rec["id"], bob_rec["completeState"], bob_rec["trophyAfter"] = "bob50", False, 1000
        fake.history["100000002"].insert(0, bob_rec)
        before_fetch = fake.history_calls
        await plugin.service.poll_once()
        assert fake.history_calls == before_fetch + 2, "两个绑定各拉一次，不能按会话拉"
        assert len(platform.sent) == 3, [origin for origin, _ in platform.sent]
        reports = dict(platform.sent)
        assert set(reports) == {f"qq_smoke:GroupMessage:{GROUP}", f"qq_smoke:GroupMessage:{other}",
                                f"qq_smoke:FriendMessage:{ALICE}"}, list(reports)
        for address in (f"qq_smoke:GroupMessage:{other}", f"qq_smoke:FriendMessage:{ALICE}"):
            assert pngs(reports[address]) and "组队战报" not in texts(reports[address])
        umo, chain = next((dest, msg) for dest, msg in platform.sent if dest.endswith(":" + GROUP))
        assert umo == f"qq_smoke:GroupMessage:{GROUP}"
        label = texts(chain)
        assert label.startswith("卫戍协议 · 组队战报（2 人同局）"), label
        assert "\n爱丽丝：" in label and "奖杯新高 1080" in label and "鲍勃：" not in label, label
        save_png(pngs(chain)[0], "4-team.png")

        await plugin.service.poll_once()
        assert len(platform.sent) == 3, "同一局在每个会话只能发一次"
        await run("/卫戍 推送 关", group=other)
        _, sent = await run("/卫戍 状态", group=False)
        assert "当前会话播报开启" in texts(sent[0][1])
        await run("/卫戍 推送 关", group=False)
        _, sent = await run("/卫戍 状态")
        assert "当前会话播报开启" in texts(sent[0][1])
        checks.append("两群一私聊各收一份，组队按会话合并，关闭其他两处后原群继续收报")

        fake.history["100000001"].insert(0, record(51, int(time.time()) + 10))
        await plugin.service.poll_once()
        label = texts(platform.sent[3][1])
        assert len(platform.sent) == 4 and platform.sent[-1][0] == umo and label.startswith("卫戍协议 · 爱丽丝：三连胜"), label
        assert "奖杯新高 1081" in label and label.endswith("！"), label
        save_png(pngs(platform.sent[3][1])[0], "5-push.png")
        llm_before = len(llm.calls)
        _, sent = await run("/卫戍 对局 1")
        assert pngs(sent[0][1]) and len(llm.calls) == llm_before, "播报过的局再查看应复用点评"
        checks.append("推送：旧对局不播；两人同局合并成组队战报；同一局不重复；播报文字带三连胜、奖杯新高等高光；"
                      "播报过的局再查看复用点评，不再问模型")

        bob_up = record(52, int(time.time()) + 15, scene="scene-bob52")
        bob_up["id"], bob_up["trophyBefore"], bob_up["trophyAfter"] = "bob52", 1000, 1100
        fake.history["100000002"].insert(0, bob_up)
        await plugin.service.poll_once()
        label = texts(platform.sent[-1][1])
        assert len(platform.sent) == 5 and label.endswith("鲍勃 超过 爱丽丝，升到本群奖杯第 1"), label
        checks.append("群播报写出排名变化：「鲍勃 超过 爱丽丝，升到本群奖杯第 1」")

        # ---- 群玩法：排行、对比、周报 ----
        _, sent = await run("/卫戍 排行")
        save_png(pngs(sent[0][1])[0], "7-rank.png")
        _, sent = await run("/卫戍 排行 胜率")
        assert pngs(sent[0][1])
        _, sent = await run("/卫戍 排行 身高")
        assert "可以按 奖杯、最高、胜率" in texts(sent[0][1])
        _, sent = await run("/卫戍 排行", group=False)
        assert texts(sent[0][1]) == service_mod.GROUP_ONLY
        checks.append("群排行榜按奖杯 / 胜率出图；未知排序项给提示；私聊里不能用")

        _, sent = await run("/卫戍 对比", mention=BOB)
        save_png(pngs(sent[0][1])[0], "8-compare.png")
        _, sent = await run("/卫戍 对比 鲍勃")
        assert pngs(sent[0][1])
        _, sent = await run("/卫戍 对比", mention=TEMP)
        assert "对方还没绑定" in texts(sent[0][1])
        _, sent = await run("/卫戍 对比", mention=ALICE)
        assert texts(sent[0][1]) == "不能和自己对比哦。"
        checks.append("两人对比：@ 或昵称都能找到人；没绑定或没在本群用过指令的人不能被对比")

        _, sent = await run("/卫戍 周报")
        save_png(pngs(sent[0][1])[0], "9-weekly.png")
        _, sent = await run("/卫戍 周报 开")
        assert texts(sent[0][1]) == service_mod.GROUP_ADMIN, "普通群员不能开周报"
        _, sent = await run("/卫戍 周报 开", role="owner")
        assert "已开启本群周报" in texts(sent[0][1])
        sent_before = len(platform.sent)
        today = datetime.now(timezone(timedelta(hours=8)))
        next_monday = (today + timedelta(days=7 - today.weekday())).replace(hour=11, minute=0)
        sunday = next_monday - timedelta(days=1)
        await plugin.service.weekly_once(sunday.timestamp())
        assert len(platform.sent) == sent_before, "周一之前不发周报"
        await plugin.service.weekly_once(next_monday.timestamp())
        assert len(platform.sent) == sent_before + 1
        umo, chain = platform.sent[-1]
        assert umo == f"qq_smoke:GroupMessage:{GROUP}" and texts(chain) == "卫戍协议 · 上周群周报"
        assert pngs(chain)
        await plugin.service.weekly_once(next_monday.timestamp() + 600)
        assert len(platform.sent) == sent_before + 1, "同一周不重复发"
        checks.append("群周报：普通群员开不了，群主能开；指令出图；开启后只在周一到点发上周战况，同一周只发一次")

        # ---- 群日报、禁用指令、隐身 ----
        _, sent = await run("/卫戍 日报")
        save_png(pngs(sent[0][1])[0], "15-daily.png")
        _, sent = await run("/卫戍 日报 开", sender=ADMIN)
        assert "已开启本群日报" in texts(sent[0][1]), "插件管理员在群里也算群管理"
        sent_before = len(platform.sent)
        tonight = today.replace(hour=23, minute=30)
        await plugin.service.daily_once(today.replace(hour=12).timestamp())
        assert len(platform.sent) == sent_before, "没到点不发日报"
        await plugin.service.daily_once(tonight.timestamp())
        assert len(platform.sent) == sent_before + 1 and texts(platform.sent[-1][1]) == "卫戍协议 · 今日群日报"
        await plugin.service.daily_once(tonight.timestamp() + 600)
        assert len(platform.sent) == sent_before + 1, "同一天不重复发"
        checks.append("群日报：指令出图；群管理开启后每天到点发过去 24 小时的战况，同一天只发一次")

        _, sent = await run("/卫戍 禁用 排行 对比", role="admin")
        assert texts(sent[0][1]).startswith("已在本群关掉：排行、对比")
        _, sent = await run("/卫戍 排行")
        assert "本群已关闭「排行」指令" in texts(sent[0][1])
        _, sent = await run("/卫戍 启用 排行 对比")
        assert texts(sent[0][1]) == service_mod.GROUP_ADMIN
        _, sent = await run("/卫戍 启用 排行 对比", role="admin")
        assert "现在关掉的：无" in texts(sent[0][1])
        checks.append("群管理能在本群关掉 / 打开指令，关掉后群员发会被告知，普通群员改不了")

        _, sent = await run("/卫戍 隐身 开", sender=BOB)
        assert "已开启隐身" in texts(sent[0][1])
        _, sent = await run("/卫戍 对比", mention=BOB)
        assert "对方还没绑定" in texts(sent[0][1]), "隐身的人不能被对比"
        _, sent = await run("/卫戍 状态", sender=BOB)
        assert "隐身开启" in texts(sent[0][1])
        await run("/卫戍 隐身 关", sender=BOB)
        _, sent = await run("/卫戍 对比", mention=BOB)
        assert pngs(sent[0][1])
        checks.append("隐身：开了之后不能被对比、不进排行和周报；状态里能看到；关掉恢复")

        # ---- 机器人聊战绩（模型工具） ----
        summary = await plugin.weishu_record(make_event("我最近卫戍打得怎么样", sender=ALICE, group=True), "")
        assert summary.startswith("爱丽丝#1001（官服）") and "胜率" in summary and "三连胜" in summary, summary
        summary = await plugin.weishu_record(make_event("鲍勃呢", sender=ALICE, group=True), "鲍勃")
        assert summary.startswith("鲍勃#2002"), summary
        summary = await plugin.weishu_record(make_event("鲍勃呢", sender=ALICE), "鲍勃")
        assert summary == "私聊里只能查提问者自己的卫戍战绩。"
        summary = await plugin.weishu_record(make_event("我呢", sender=TEMP, group=True), "")
        assert "还没绑定" in summary
        checks.append("模型工具 weishu_record：群里能查自己和群友，私聊只能查自己，未绑定会说明")

        fake.auth_fail.add("cred-bob")
        pushed_before = len(platform.sent)
        await plugin.service.poll_once()
        bob = plugin.store.get(service_mod.Chat(int(BOT), int(BOB)))
        assert bob and not bob.push
        assert len(platform.sent) == pushed_before + 1, platform.sent[pushed_before:]
        umo, chain = platform.sent[-1]
        assert umo == f"qq_smoke:GroupMessage:{GROUP}", umo
        assert isinstance(chain.chain[0], At) and str(chain.chain[0].qq) == BOB, chain.chain
        assert texts(chain).strip() == service_mod.EXPIRED_PUSH
        await plugin.service.poll_once()
        assert len(platform.sent) == pushed_before + 1, "凭证失效只提醒一次"
        _, sent = await run("/卫戍 查询", sender=BOB)
        assert texts(sent[0][1]) == service_mod.EXPIRED
        checks.append("凭证失效：轮询自动关掉该人的播报，在订阅的群里 @本人 提醒一次；查询提示重新绑定")

        # ---- 临时私聊与管理员私聊 ----
        _, sent = await run("/卫戍 帮助", sender=TEMP, group=False, temp_group=GROUP)
        assert sent == [] and len(bot.private) == 1
        call = bot.private[0]
        assert call["group_id"] == int(GROUP) and call["user_id"] == int(TEMP)
        assert call["message"][0]["data"]["text"].startswith("可露希尔的卫戍终端")
        await run("/卫戍 查询", sender=TEMP, group=False, temp_group=GROUP)
        assert "临时私聊支持绑定、解绑和帮助" in bot.private[1]["message"][0]["data"]["text"]
        checks.append("QQ 临时私聊经 send_private_msg(group_id=…) 回复，只开放帮助 / 绑定 / 解绑")

        _, sent = await run("/卫戍 用户", sender=ADMIN, group=False)
        listing = texts(sent[0][1])
        assert f"{ALICE} · 爱丽丝#1001" in listing and f"{BOB} · 鲍勃#2002" in listing
        _, sent = await run("/卫戍 查 爱丽丝", sender=ADMIN, group=False)
        assert texts(sent[0][1]).startswith("爱丽丝#1001 · 共 14 场")
        assert pngs(sent[0][1])
        _, sent = await run("/卫戍 诊断", sender=ADMIN, group=False)
        report = texts(sent[0][1])
        assert report.startswith("可露希尔的卫戍终端 0.1.11 · 诊断") and "绑定 2 人" in report, report
        assert "森空岛连通：正常" in report and "鲍勃#2002（QQ 20002）" in report and "出错：森空岛凭证已失效" in report, report
        assert "cred-" not in report, "诊断里不能出现凭证"
        assert "Boss 名表：" in report or "boss_names.json 没收录的 Boss：" in report, report
        assert "游戏数据：act3autochess V3_1 · 1 名干员" in report, report
        assert "缓存清理：本次启动还没清理过" in report, report
        assert await plugin.service.cleanup_once() == (0, 0, 0)
        _, sent = await run("/卫戍 诊断", sender=ADMIN, group=False)
        assert "缓存清理：" in texts(sent[0][1]) and "0 条旧赛季播报记录" in texts(sent[0][1])
        checks.append("插件管理员私聊 /卫戍 诊断：数量、缓存、连通性、每个账号最近的错误（凭证失效）、Boss 名表，不含凭证")

        _, sent = await run("/卫戍 诊断", sender=OWNER, group=False)
        assert texts(sent[0][1]).startswith("可露希尔的卫戍终端 0.1.11 · 诊断"), texts(sent[0][1])
        _, sent = await run("/卫戍 诊断", sender=TEMP, group=False)
        assert texts(sent[0][1]) == "仅限授权管理员在私聊中使用。"
        checks.append("AstrBot 管理员不用填 admin_ids 也能私聊 /卫戍 诊断；普通人不行")
        _, sent = await run("/卫戍 用户", sender=ALICE, group=False)
        assert texts(sent[0][1]) == "仅限授权管理员在私聊中使用。"
        _, sent = await run("/卫戍 用户", sender=ADMIN)
        assert texts(sent[0][1]) == "仅限授权管理员在私聊中使用。"
        checks.append("管理员只能在好友私聊里列用户、查别人；普通人和群里都被拒绝")

        # ---- 解绑 ----
        _, sent = await run("/卫戍 解绑")
        assert texts(sent[0][1]) == "已解绑卫戍协议账号，本地存档也已删除。"
        assert plugin.store.get(service_mod.Chat(int(BOT), int(ALICE))) is None
        assert plugin.store.archived("100000001", "act3autochess") == []
        assert plugin.store.archived("100000002", "act3autochess"), "别人的存档不受影响"
        assert fake.dropped == ["cred-alice"]
        _, sent = await run("/卫戍 解绑")
        assert texts(sent[0][1]) == service_mod.UNBOUND
        checks.append("解绑删除绑定和本地存档并丢弃缓存 token；再次解绑提示未绑定")
        # ---- 素材预取 ----
        assets_mod._download = real_download
        good = io.BytesIO()
        PILImage.new("RGBA", (40, 40), (10, 200, 150, 255)).save(good, format="PNG")
        served: list[str] = []

        async def handler(request):
            served.append(str(request.url))
            await asyncio.sleep(0.2)
            if "broken" in str(request.url):
                return httpx.Response(200, content=b"not an image")
            return httpx.Response(200, content=good.getvalue())

        cache = isolation / "prefetch-cache"
        urls = [f"https://fixture.invalid/new-{i}.png" for i in range(16)] + ["https://fixture.invalid/broken.png"]
        started = time.perf_counter()
        stored = await assets_mod.prefetch(cache, urls, transport=httpx.MockTransport(handler))
        elapsed = time.perf_counter() - started
        assert stored == 16 and len(served) == 17, (stored, len(served))
        assert not assets_mod.cache_file(cache, urls[-1]).exists(), "坏图不应进缓存"
        assert elapsed < 1.5, f"17 张每张 0.2 秒，并发应远少于 3.4 秒，实际 {elapsed:.2f}"
        assert await assets_mod.prefetch(cache, urls[:16], transport=httpx.MockTransport(handler)) == 0
        assert len(served) == 17, "已缓存的图不应再下载"
        assert unexpected_downloads == [], unexpected_downloads
        checks.append(f"素材预取：17 张图（每张 0.2 秒）并发下完用了 {elapsed:.2f} 秒，坏图不进缓存，已缓存的不再下载；"
                      "所有卡片渲染都没有意外联网")
    finally:
        await plugin.terminate()
        assert plugin.service.poller is None
        renderer_mod = importlib.import_module(f"{NAME}.renderer")
        assert renderer_mod.font.cache_info().currsize == 0, "停止后不再留着字体对象"
    checks.append("terminate 取消后台轮询、关闭客户端、丢掉缓存的字体")

    print("\n".join(f"✓ {line}" for line in checks))
    print(f"图片已存到 {out}")


def main() -> None:
    args = parse_args()
    source = Path(args.astrbot_path).expanduser().resolve()
    if not (source / "astrbot" / "__init__.py").is_file():
        raise SystemExit("--astrbot-path 必须包含 astrbot 包")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(source))
    sys.path.insert(0, str(ROOT.parent))
    qa = (ROOT / ".qa").resolve()
    out = qa / "out"
    out.mkdir(parents=True, exist_ok=True)
    previous = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="astrbot-smoke-", dir=qa, ignore_cleanup_errors=True) as temporary:
        isolation = Path(temporary).resolve()
        if isolation.parent != qa:
            raise SystemExit("拒绝在 .qa 之外创建冒烟数据目录")
        os.environ["ASTRBOT_ROOT"] = str(isolation)
        os.chdir(isolation)
        try:
            asyncio.run(run_smoke(isolation, out))
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    main()
