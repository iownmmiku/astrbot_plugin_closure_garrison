"""边界情况的单元测试：时间戳格式、空数据、赛季切换与清理、周边界、高光门槛、轮询分档、
点评开销控制、报错分类、缺字回退。不依赖 AstrBot，不联网。

    <装了 Pillow / httpx / qrcode 的 python> -B tests/test_units.py
    （也能用 pytest 跑）
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import inspect
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import ModuleType, SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
PKG = ROOT.name


class StubLogger:
    """插件只从 astrbot.api 拿 logger。单元测试不加载 AstrBot（加载会建数据目录），用它代替，只记下调用。"""

    def __init__(self):
        self.records: list[tuple[str, str, dict]] = []

    def __getattr__(self, level):
        def record(message, *args, **kwargs):
            self.records.append((level, message % args if args else message, kwargs))

        return record


STUB_LOGGER = StubLogger()
_astrbot, _api = ModuleType("astrbot"), ModuleType("astrbot.api")
_api.logger = STUB_LOGGER
_astrbot.api = _api
sys.modules["astrbot"], sys.modules["astrbot.api"] = _astrbot, _api

analysis = importlib.import_module(f"{PKG}.analysis")
store_mod = importlib.import_module(f"{PKG}.store")
astr_store = importlib.import_module(f"{PKG}.astr_store")
service_mod = importlib.import_module(f"{PKG}.service")
settings_mod = importlib.import_module(f"{PKG}.settings")
skland = importlib.import_module(f"{PKG}.skland")
renderer = importlib.import_module(f"{PKG}.renderer")
cards = importlib.import_module(f"{PKG}.cards")
gamedata = importlib.import_module(f"{PKG}.gamedata")
sys.path.insert(0, str(ROOT / "tests"))
fake_gamedata = importlib.import_module("fake_gamedata")
TZ = analysis.GAME_TIMEZONE
NOW = int(time.time())


def rec(i, end, *, ok=True, trophy=None, kills=300, diff="NORMAL", mode="SINGLE", bosses=(), squad=None, ms=False):
    after = 1000 + i if trophy is None else trophy
    return {
        "id": f"r{i}", "sceneId": f"s{i}", "modeType": mode, "modeDifficulty": diff, "completeState": ok,
        "gameStartTs": (end - 1200) * (1000 if ms else 1), "gameEndTs": end * (1000 if ms else 1),
        "trophyBefore": after - (20 if ok else -20), "trophyAfter": after, "killCnt": kills,
        "acBossInfo": list(bosses), "bondInfo": [], "chessSquad": squad if squad is not None else [],
    }


def make_store():
    """和插件里一样用 AstrStore（多了会话路由表）。"""
    tmp = tempfile.TemporaryDirectory()
    return tmp, astr_store.AstrStore(Path(tmp.name))


def binding(uid="100", user=1, since=0, season="act3autochess", push=True):
    return store_mod.Binding(
        bot_id=9, user_id=user, cred=f"cred-{uid}", uid=uid, nickname=f"博士{uid}", channel="官服",
        season=season, friend=False, push=push, push_group=None, since=since, revision=1,
    )


# ---------- 时间戳与空数据 ----------
def test_millisecond_and_second_timestamps_agree():
    a, b = rec(1, NOW), rec(1, NOW, ms=True)
    assert store_mod.end_time(a) == store_mod.end_time(b) == NOW
    assert analysis.duration(a) == analysis.duration(b) == 1200
    assert analysis.local_time(b).tzinfo == TZ


def test_empty_records_everywhere():
    s = analysis.summary([])
    assert s["total"] == 0 and s["win_rate"] == 0 and s["current_trophy"] == 0 and s["streak"] == 0
    assert not any(a.earned for a in analysis.achievements([], {}))
    assert analysis.trophy_series([]) == []
    assert analysis.operator_stats([]) == []
    assert all(day.games == 0 for column in analysis.calendar([], datetime.now(TZ).date()) for day in column)
    rows, awards = analysis.weekly([("甲", 1, [])], 0, NOW)
    assert rows[0].games == 0 and awards == {}
    assert [m.left for m in analysis.compare([], [], {})][:2] == [0, 0]
    assert analysis.highlights(rec(1, NOW), [], {}) == []
    assert "还没有对局" in analysis.calibration([], {})


def test_games_settled_days_later_do_not_skew_durations():
    short, longer = rec(1, NOW), rec(2, NOW - 3600)
    longer["gameStartTs"] = NOW - 3600 - 2400
    left = rec(3, NOW - 7200)
    left["gameStartTs"] = NOW - 7200 - (91 * 3600 + 60)  # 中途离开，91 小时后才结算
    assert analysis.play_time(short) == 1200 and analysis.play_time(left) is None
    s = analysis.summary([short, longer, left])
    assert (s["avg_duration"], s["max_duration"], s["long_games"]) == (1800, 2400, 1)
    empty = analysis.summary([])
    assert (empty["avg_duration"], empty["max_duration"], empty["long_games"]) == (0.0, 0, 0)
    assert renderer.duration_sec(rec(1, NOW, ms=True)) == 1200, "毫秒时间戳和秒一样算"
    assert [renderer.fmt_dur(x) for x in (59, 3661, 91 * 3600 + 60)] == ["0分59秒", "1时1分", "3天19时"]
    tmp, store = make_store()
    with tmp:
        service, _ = make_service(store)
        assert "用时 20 分钟" in service._describe(short, {}, "act3autochess", [])
        assert "中途离开过，91 小时后才结算" in service._describe(left, {}, "act3autochess", [])


def test_match_card_header_names_the_version_the_match_was_played_in():
    import httpx

    resource = {"versionInfo": {"seasonId": "act3autochess", "versionId": "V3_1_1", "phaseName": "序列I"}}
    with tempfile.TemporaryDirectory() as tmp, httpx.Client() as client:
        c = cards.WeishuCards(Path(tmp), client, resource)
        assert c.played_label({"versionId": "V3_1"}) == "V3_1", "旧版本的局不写成当前阶段"
        assert c.played_label({"versionId": "V3_1_1"}) == c.played_label({}) == "序列I · V3_1_1"


def test_single_match_shows_the_exact_level_but_stats_keep_the_range():
    import httpx

    season = "act3autochess"
    exact = dict(rec(1, NOW, diff="ABYSS"), mode="规程等级20")
    assert analysis.difficulty_detail(exact, season) == "规程等级 20"
    assert analysis.difficulty_label(exact, season) == "规程等级 15–20"
    for other in (rec(1, NOW, diff="ABYSS"), dict(exact, mode=None), dict(exact, mode="规程等级"), dict(exact, mode="极速模拟")):
        assert analysis.difficulty_detail(other, season) == "规程等级 15–20", other.get("mode")
    team = dict(rec(1, NOW, diff="ABYSS", mode="MULTI"), mode="终极模拟")
    assert analysis.difficulty_detail(team, season) == analysis.difficulty_label(team, season)
    history = [dict(rec(i, NOW - i * 3600, diff="ABYSS"), mode="规程等级19") for i in range(1, 30)]
    marks = analysis.highlights(dict(rec(50, NOW, diff="ABYSS"), mode="规程等级20"), history, {}, season)
    assert not any("首次通过" in m for m in marks), "同一档里换等级不算首次通过"
    resource = {"versionInfo": {"seasonId": season}}
    with tempfile.TemporaryDirectory() as tmp, httpx.Client() as client:
        c = cards.WeishuCards(Path(tmp), client, resource)
        assert (c.diff_detail(exact), c.diff_label(exact)) == ("规程等级 20", "规程等级 15–20")
    tmp, store = make_store()
    with tmp:
        service, _ = make_service(store)
        assert "难度：规程等级 20\n" in service._describe(exact, {}, season, [])


def test_records_without_end_time_are_ignored():
    broken = rec(1, NOW)
    broken["gameEndTs"] = None
    assert analysis.summary([broken])["total"] == 0
    tmp, store = make_store()
    with tmp:
        store.archive("u", "s1", [broken, rec(2, NOW)], NOW)
        assert [r["id"] for r in store.archived("u", "s1")] == ["r2"]


# ---------- 存档：去重、赛季隔离、清理 ----------
def test_archive_deduplicates_and_updates():
    tmp, store = make_store()
    with tmp:
        first = rec(1, NOW, kills=100)
        store.archive("u", "s1", [first], NOW)
        store.archive("u", "s1", [dict(first, killCnt=150), rec(2, NOW - 60)], NOW)
        rows = store.archived("u", "s1")
        assert [r["id"] for r in rows] == ["r1", "r2"] and rows[0]["killCnt"] == 150
        assert store.latest_end("u", "s1") == NOW and store.latest_end("u", "nope") == 0


def test_seasons_are_isolated_and_pruned_to_latest_two():
    tmp, store = make_store()
    with tmp:
        for k, season in enumerate(("old", "mid", "new")):
            store.archive("u", season, [rec(k, NOW - (3 - k) * 86400 * 60)], NOW)
            store.save_comment("u", f"r{k}", f"点评{k}")
        store.archive("other", "old", [rec(9, NOW)], NOW)
        assert len(store.archived("u", "mid")) == 1
        assert store.prune_seasons("u", keep=2) == 1
        assert store.archived("u", "old") == [] and store.last_fetch("u", "old") == 0
        assert store.comment("u", "r0") is None and store.comment("u", "r2") == "点评2"
        assert store.archived("other", "old"), "别人的存档不受影响"
        assert store.prune_seasons("u", keep=2) == 0


def test_expire_fetch_and_forget_uid():
    tmp, store = make_store()
    with tmp:
        store.archive("u", "s1", [rec(1, NOW)], NOW)
        store.expire_fetch("u")
        assert store.last_fetch("u", "s1") == 0
        store.save(binding("u"))
        store.forget_uid("u")
        assert store.archived("u", "s1"), "还有绑定在用时不删"
        store.remove(store_mod.Chat(9, 1))
        store.forget_uid("u")
        assert store.archived("u", "s1") == []


# ---------- 周边界 ----------
def test_week_bounds_edges():
    monday = datetime(2026, 11, 30, 0, 0, tzinfo=TZ)
    start, end, week = analysis.week_bounds(monday)
    assert start == int(monday.timestamp()) and end - start == 7 * 86400 and week == "2026-W49"
    sunday_night = monday - timedelta(seconds=1)
    assert analysis.week_bounds(sunday_night)[2] == "2026-W48"
    assert analysis.week_bounds(monday, weeks_ago=1)[0] == start - 7 * 86400
    rows, _ = analysis.weekly([("甲", 1, [rec(1, start), rec(2, start - 1), rec(3, end)])], start, end)
    assert rows[0].games == 1, "周一 0 点算本周，周日最后一秒和下周一不算"


# ---------- 高光门槛 ----------
def test_highlights_need_enough_history():
    history = [rec(i, NOW - 3600 * (i + 1), trophy=1000, ok=False) for i in range(2)]
    new = rec(9, NOW, trophy=2000, kills=999)
    assert analysis.highlights(new, history, {}) == [], "历史太少不判断新高 / 首次 / 纪录"


def test_highlights_streak_gate_first_clear_hidden_boss_and_kills():
    names = {"boss_8": {"name": "假想敌：胄", "hidden": True}}
    history = [rec(i, NOW - 3600 * (i + 1), trophy=980 - i, kills=300, ok=i < 2, diff="FUNNY") for i in range(6)]
    new = rec(9, NOW, trophy=1003, kills=400, diff="HARD", bosses=[{"bossId": "boss_8", "isKilled": True}])
    marks = analysis.highlights(new, history, names)
    assert marks[0] == "三连胜" and "奖杯突破 1000" in marks and "首次通过绝境模拟" in marks
    assert len(marks) == 3, "最多三条"
    more = analysis.highlights(dict(new, modeDifficulty="FUNNY", trophyAfter=900), history, names)
    assert "首杀隐藏 Boss「假想敌：胄」" in more and "击杀新纪录 400" in more
    losing = [rec(i, NOW - 3600 * (i + 1), ok=False) for i in range(3)]
    assert analysis.highlights(rec(9, NOW, ok=False), losing, {})[0] == "四连败"


def test_achievement_thresholds_follow_constants():
    hint = {a.id: a.hint for a in analysis.achievements([], {})}
    assert str(analysis.ACH_HUNTER) in hint["hunter"] and str(analysis.ACH_DAILY_CLIMB) in hint["climb"]


# ---------- 轮询分档 ----------
def test_poll_interval_tiers():
    base = 300
    assert analysis.poll_interval(NOW, NOW - 600, 0, base) == base
    assert analysis.poll_interval(NOW, NOW - 5 * 3600, 0, base) == 900
    assert analysis.poll_interval(NOW, NOW - 3 * 86400, 0, base) == 3600
    assert analysis.poll_interval(NOW, NOW - 3 * 86400, NOW - 60, base) == base, "刚开推送按活跃算"
    assert analysis.poll_interval(NOW, 0, 0, 600) == 7200


class FakeClient:
    def __init__(self):
        self.history_calls = []

    async def get_garrison_resource(self, cred, uid, season_id="", version_id=""):
        return {"versionInfo": {"seasonId": "act3autochess"}}

    async def get_garrison_history(self, cred, uid, season_id):
        self.history_calls.append(uid)
        return []

    async def get_player_info(self, cred, uid):
        return {}

    async def close(self):
        pass


def make_service(store, **config):
    settings = settings_mod.AppSettings.from_config({"poll_interval_seconds": 300, "gamedata_url": "", **config})
    sent = []

    async def send(chat, text, image, mention=None):
        sent.append((chat, text, image))

    service = service_mod.WeishuService(settings, store, send, lambda chat: True)
    service.client = FakeClient()
    return service, sent


def test_poll_skips_idle_players_until_their_tier_is_due():
    async def run():
        tmp, store = make_store()
        with tmp:
            service, _ = make_service(store)
            idle, active = binding("idle", 1), binding("active", 2, since=NOW - 60)
            store.save(idle)
            store.save(active)
            store.archive("idle", "act3autochess", [rec(1, NOW - 3 * 86400)], NOW - 600)
            store.archive("active", "act3autochess", [rec(2, NOW - 86400)], NOW - 30)
            service._resource_cache = (time.monotonic(), await service.client.get_garrison_resource("", ""))
            original_sleep = asyncio.sleep
            service_mod.asyncio.sleep = lambda *_: original_sleep(0)
            try:
                await service.poll_once()
                assert service.client.history_calls == ["active"], service.client.history_calls
                store.archive("idle", "act3autochess", [], NOW - 4000)  # 上次拉取已过一小时
                await service.poll_once()
                assert service.client.history_calls.count("idle") == 1
            finally:
                service_mod.asyncio.sleep = original_sleep
    asyncio.run(run())


# ---------- 点评开销 ----------
def test_comment_scope_and_daily_limit():
    async def run():
        tmp, store = make_store()
        with tmp:
            calls = []

            async def commenter(umo, system, prompt):
                calls.append(umo)
                return "「这把漂亮」"

            service, _ = make_service(store, ai_comment_scope="只点评有高光的对局", ai_comment_daily_limit=2)
            service.commenter = commenter
            res = {"chars": [], "strategies": []}
            assert await service._comment("g1", "u", rec(1, NOW), res, "s", []) == ""
            assert calls == [], "没有高光不调模型"
            assert await service._comment("g1", "u", rec(2, NOW), res, "s", ["三连胜"]) == "这把漂亮"
            assert await service._comment("g1", "u", rec(2, NOW), res, "s", ["三连胜"]) == "这把漂亮"
            assert len(calls) == 1, "同一局用缓存"
            await service._comment("g1", "u", rec(3, NOW), res, "s", ["三连胜"])
            assert await service._comment("g1", "u", rec(4, NOW), res, "s", ["三连胜"]) == ""
            assert len(calls) == 2, "每个会话每天上限 2 次"
            assert await service._comment("g2", "u", rec(5, NOW), res, "s", ["三连胜"]) == "这把漂亮"
    asyncio.run(run())


def test_comment_pauses_when_the_model_keeps_failing():
    async def run():
        tmp, store = make_store()
        with tmp:
            calls, mode = [], {"fail": None}
            not_found = type("NotFoundError", (Exception,), {"status_code": 404})

            async def commenter(umo, system, prompt):
                calls.append(umo)
                if mode["fail"] == "lasting":
                    raise service_mod.CommentError("坏模型", not_found("model not found"))
                if mode["fail"] == "flaky":
                    raise service_mod.CommentError("抽风模型", RuntimeError("502"))
                if mode["fail"] == "slow":
                    await asyncio.sleep(1)
                return "好"

            service, _ = make_service(store, ai_comment_daily_limit=5)
            service.commenter = commenter
            res = {"chars": [], "strategies": []}
            today = datetime.now(TZ).strftime("%Y-%m-%d")
            before = len(STUB_LOGGER.records)

            # 模型不存在 / 没权限：30 分钟内不再调用，也不占当天条数
            mode["fail"] = "lasting"
            assert await service._comment("g1", "u", rec(1, NOW), res, "s", []) == ""
            assert await service._comment("g1", "u", rec(2, NOW), res, "s", []) == ""
            assert calls == ["g1"], calls
            warning = [m for level, m, _ in STUB_LOGGER.records[before:] if level == "warning"][-1]
            assert "NotFoundError" in warning and "坏模型" in warning and "30 分钟" in warning, warning
            assert service._comment_budget.get(("g1", today), 0) == 0
            assert service._comment_pause["g1"][0] - time.time() > 29 * 60
            mode["fail"] = None
            assert await service._comment("g2", "u", rec(3, NOW), res, "s", []) == "好", "别的会话照常"
            service._comment_pause["g1"] = (time.time() - 1, "NotFoundError", "坏模型")  # 暂停期过了
            assert await service._comment("g1", "u", rec(4, NOW), res, "s", []) == "好"
            assert "g1" not in service._comment_pause and service._comment_budget[("g1", today)] == 1

            # 别的错误：连续 3 次才歇 10 分钟，失败的这几次照样占条数
            mode["fail"], calls[:] = "flaky", []
            for i in range(5, 9):
                assert await service._comment("g3", "u", rec(i, NOW), res, "s", []) == ""
            assert calls == ["g3"] * 3, calls
            assert 9 * 60 < service._comment_pause["g3"][0] - time.time() <= 10 * 60
            assert service._comment_budget[("g3", today)] == 3

            # 等不到就不等了
            mode["fail"] = "slow"
            original = service_mod.COMMENT_WAIT
            service_mod.COMMENT_WAIT = 0.05
            try:
                started = time.perf_counter()
                assert await service._comment("g4", "u", rec(10, NOW), res, "s", []) == ""
                assert time.perf_counter() - started < 0.5
            finally:
                service_mod.COMMENT_WAIT = original
            info = [m for level, m, _ in STUB_LOGGER.records[before:] if level == "info" and "点评" in m]
            assert any("TimeoutError" in m and "等了" in m for m in info), info
            assert "g4" not in service._comment_pause, "一次超时不暂停"

            status = service._comment_status()
            assert "跟随各会话当前的聊天模型" in status and "暂停中 1 处" in status, status
            assert "最近一次失败" in status and "TimeoutError" in status, status
    asyncio.run(run())


def test_lasting_failures_are_told_apart():
    lasting = service_mod.lasting_failure
    assert lasting(type("PermissionDeniedError", (Exception,), {})())
    assert lasting(type("ProviderNotFoundError", (Exception,), {})())
    assert lasting(type("APIStatusError", (Exception,), {"status_code": 401})())
    assert lasting(type("ClientError", (Exception,), {"code": 403})())
    assert not lasting(TimeoutError())
    assert not lasting(type("APIStatusError", (Exception,), {"status_code": 503})())
    assert not lasting(type("APIError", (Exception,), {"code": "model_overloaded"})())


# ---------- 报错分类 ----------
def test_error_messages_are_specific():
    import httpx

    request = httpx.Request("GET", "https://zonai.skland.com/x")
    text = service_mod.WeishuService._error_text
    assert text(skland.SklandAuthError("x")) == service_mod.EXPIRED
    assert text(httpx.ReadTimeout("t", request=request)) == service_mod.TIMEOUT
    assert text(httpx.ConnectError("c", request=request)) == service_mod.OFFLINE
    status = httpx.HTTPStatusError("s", request=request, response=httpx.Response(502, request=request))
    assert "HTTP 502" in text(status)
    assert "维护中" in text(skland.SklandError("森空岛接口失败: 维护中 (code=1)"))
    before = len(STUB_LOGGER.records)
    assert text(ZeroDivisionError()) == service_mod.INTERNAL
    level, message, extra = STUB_LOGGER.records[-1]
    assert len(STUB_LOGGER.records) == before + 1 and level == "warning", "内部错误要经 astrbot.api.logger 记下"
    assert "ZeroDivisionError" in message and isinstance(extra.get("exc_info"), ZeroDivisionError)


# ---------- 字体子集与缺字回退 ----------
def test_subset_font_and_fallback():
    chars = renderer.supported_chars()
    assert len(chars) > 8000 and "卫" in chars and "★" in chars and "Ⅱ" in chars
    face = renderer.font(18, True)
    assert renderer.pick_font(face, "卫戍协议 · 规程Ⅱ") is face
    rare = "䶮"
    assert rare not in chars
    fallback = renderer.fallback_font(18, True)
    if fallback is not None:
        assert renderer.pick_font(face, f"博士{rare}") is fallback
    # 源码里写到的界面文字都在子集里
    for path in ROOT.glob("*.py"):
        missing = {c for c in path.read_text(encoding="utf-8") if ord(c) > 0x7F and c not in chars}
        assert not missing, (path.name, missing)


def test_plugin_font_file_is_not_held_while_cards_render():
    """Windows 上按路径加载字体时 FreeType 一直映射着文件，AstrBot 更新插件或手动覆盖插件文件夹时换不掉它。"""
    import shutil

    from PIL import Image

    original = renderer.FONT_PATH
    with tempfile.TemporaryDirectory() as tmp:  # 纯英文路径：Pillow 只对带中文的路径自己先读进内存
        copy = Path(tmp) / "fonts" / "NotoSansSC.ttf"
        copy.parent.mkdir()
        shutil.copy(original, copy)
        renderer.font.cache_clear()
        renderer.FONT_PATH = copy
        try:
            face = renderer.font(23, True)
            renderer.Draw(Image.new("RGB", (240, 60))).text((0, 0), "卫戍协议 䶮", font=face)
            fallback = renderer.fallback_font(23, True)
            if fallback is not None:
                assert renderer.pick_font(face, "博士䶮") is fallback, "缺字照样换系统字体"
            shutil.copy(original, copy)  # 插件更新时覆盖旧文件
            os.replace(copy, copy.with_suffix(".old"))
            assert renderer.font(23, True) is face, "已经加载的字体照常用"
            renderer.release_fonts()
            assert renderer.font.cache_info().currsize == 0 and renderer.fallback_font.cache_info().currsize == 0, \
                "插件停止时丢掉缓存的字体"
        finally:
            renderer.FONT_PATH = original
            renderer.font.cache_clear()


def test_match_styles_choose_once_and_render_every_variant_offline():
    from unittest.mock import patch

    from PIL import Image

    styles = importlib.import_module(f"{PKG}.match_styles")
    assert len(styles.STYLES) == len(set(styles.STYLES)) == 4
    squad = [{"charId": "char_618_acrbot", "mergeLevel": 1, "equips": ["a", "b"] * 3}]
    bosses = [{"bossId": "boss_17", "isKilled": True}, {"bossId": "boss_9", "isKilled": False}]
    record = rec(1, NOW, squad=squad, bosses=bosses, ms=True)
    record["bondInfo"] = [{"bondId": "b", "activate": True, "layer": 202}]
    resource = {
        "chars": [{"charId": "char_618_acrbot", "name": "暴躁铁皮", "halfBodyUrl": "https://example.invalid/portrait"}],
        "items": [{"itemId": "a", "name": "测试装备"}, {"itemId": "b", "name": "变形同构体"}],
        "bonds": [{"bondId": "b", "name": "测试盟约"}],
    }
    with tempfile.TemporaryDirectory() as tmp:
        # 不提供 HTTP 客户端，缓存中没有立绘时也不能在渲染阶段发请求。
        card = cards.WeishuCards(Path(tmp), None, resource)
        player = {"nickname": "博士䶮" * 12}
        for cls in styles.STYLES:
            model = cls(card, player, record)
            assert len(model.members[0]["equips"]) == 6
            assert model.pacts[0].layer == 202
            assert dict(model.stats)["用时"] == "20:00"
            with patch.object(styles, "choice", return_value=cls) as select:
                png = card.render_match_card(player, record, ["三连胜", "奖杯新高 1001"], "测试点评")
                select.assert_called_once_with(styles.STYLES)
                with Image.open(BytesIO(png)) as image:
                    assert image.format == "PNG" and image.width == 1200
                    image.verify()
            card.show_emote = False
            empty = rec(2, NOW, ok=False, squad=[])
            assert cls(card, player, empty, quip="隐藏点评").quip == ""
            with patch.object(styles, "choice", return_value=cls):
                with Image.open(BytesIO(card.render_match_card(player, empty, ["三连败"]))) as image:
                    image.verify()
            card.show_emote = True
    renderer.release_fonts()


def test_match_boss_portraits_follow_the_bundled_catalogue():
    styles = importlib.import_module(f"{PKG}.match_styles")
    with tempfile.TemporaryDirectory() as tmp:
        card = cards.WeishuCards(Path(tmp), None, {})
        report = styles.Terminal(card, {}, rec(1, NOW))
        for key, info in card.boss_names.items():
            name, hidden, icon, killed = report.boss({"bossId": key, "isKilled": True})
            assert name == info["name"] and hidden == info["hidden"] and killed
            assert icon.getbbox()
        assert report.boss({"bossId": "boss_2", "isHidden": True})[1]
        assert report.boss({"bossId": "unknown"}) == (analysis.UNKNOWN_BOSS, False, None, False)
    renderer.release_fonts()


def test_prefetch_uses_half_body_only_for_single_match():
    assets = renderer.assets
    resource = {
        "chars": [{"charId": "c", "avatarUrl": "avatar", "halfBodyUrl": "portrait"}],
        "items": [{"itemId": "a", "iconUrl": "item"}],
        "bonds": [{"bondId": "b", "iconUrl": "bond"}],
        "image": [{"backgroundPc": "bg", "logoPc": "logo"}],
    }
    record = {"chessSquad": [{"chessInfo": {"charId": "c"}, "equips": ["a"]}],
              "bondInfo": [{"bondId": "b", "activate": True}]}
    chars, items = assets.squad_ids([record])
    args = dict(records=[record], char_ids=chars, item_ids=items, players=[{"avatar_url": "player"}], bonds=True)
    shared = {"logo", "item", "bond", "player"}
    assert assets.card_urls(resource, **args, portraits=True) == shared | {"portrait"}
    assert assets.card_urls(resource, **args) == shared | {"avatar", "bg"}


def test_cards_render_with_rare_name_empty_squad_and_help():
    import httpx

    resource = {"versionInfo": {"seasonId": "act3autochess", "versionId": "V3_1"}, "chars": [], "items": [],
                "strategies": [], "bonds": [], "image": []}
    with tempfile.TemporaryDirectory() as tmp, httpx.Client() as client:
        c = cards.WeishuCards(Path(tmp), client, resource)
        player = {"uid": "1", "nickname": "䶮之博士#1", "channel": "官服"}
        for data in (
            c.render_match_card(player, rec(1, NOW, squad=[])),
            c.render_stats_card(player, []),
            c.render_operator_card(player, []),
            c.render_help_card(service_mod.HELP_SECTIONS),
        ):
            assert data[:4] == b"\x89PNG"


# ---------- 战绩分析：筛选、表现、拿手阵容 ----------
def test_scope_parsing_and_filter():
    scope, unknown = analysis.parse_scope(["单人", "近7天", "胡写"])
    assert scope == analysis.Scope("SINGLE", 7) and unknown == ["胡写"]
    assert scope.label == "单人模拟 · 近 7 天"
    assert analysis.parse_scope(["协同", "30d"])[0] == analysis.Scope("MULTI", 30)
    assert analysis.parse_scope(["999天"])[0].days == 365 and analysis.parse_scope([])[0].label == "全部模式 · 本赛季"
    rows = [rec(1, NOW - 3600), rec(2, NOW - 10 * 86400), rec(3, NOW - 3600, mode="MULTI")]
    assert [r["id"] for r in analysis.apply_scope(rows, analysis.Scope("SINGLE", 7), NOW)] == ["r1"]
    assert len(analysis.apply_scope(rows, analysis.Scope(), NOW)) == 3


def test_performance_best_worst_and_average_round():
    rows = []
    for i in range(8):
        r = rec(i, NOW - i * 3600, ok=i < 4)
        r["bandId"] = "good" if i < 4 else "bad"
        r["passRound"] = 10 + i if i % 2 == 0 else 0  # 有的局没有回合数
        rows.append(r)
    rows.append(dict(rec(9, NOW), bandId="rare"))
    perfs = analysis.performance(rows, analysis.band_keys)
    good = next(p for p in perfs if p.key == "good")
    assert (good.games, good.wins, good.win_rate) == (4, 4, 1.0)
    assert good.avg_round == 11.0, "没有回合数的局不算进平均回合"
    best, worst = analysis.best_and_worst(perfs)
    assert best.key == "good" and worst.key == "bad", "不足 3 局的 rare 不参评"
    assert analysis.best_and_worst([good]) == (None, None), "只有一项分不出高下"
    twin = analysis.Perf("twin", games=4, wins=4)
    assert analysis.best_and_worst([good, twin]) == (None, None), "胜率一样也分不出"
    assert analysis.average_round([rec(1, NOW)]) is None


def test_lineups_group_by_core_bonds():
    bonds = importlib.import_module(f"{PKG}.bonds")
    catalog = {
        "a": {"bondId": "a", "name": "甲", "activeCount": 2, "effect": "<在场2名【甲】干员>时生效；<在场4名【甲】干员>时强化"},
        "b": {"bondId": "b", "name": "乙", "activeCount": 1, "effect": "<在场1名【乙】干员>时生效"},
        "c": {"bondId": "c", "name": "丙", "activeCount": 1, "effect": "<在场1名【丙】干员>时生效"},
    }
    chars = {f"op{i}": {"charId": f"op{i}", "bonds": [{"bondId": "a"}]} for i in range(4)}
    chars["tank"] = {"charId": "tank", "bonds": [{"bondId": "b"}]}
    version = {"versionId": "V3_1"}
    squad = [{"chessInfo": {"charId": f"op{i}"}, "equips": ["sword"]} for i in range(4)] + [{"chessInfo": {"charId": "tank"}}]

    def game(i, ok, active):
        r = rec(i, NOW - i * 60, ok=ok, squad=squad)
        r["bondInfo"] = [{"bondId": b, "activate": True, "layer": layer} for b, layer in active]
        r["bandId"] = "band_x"
        return r

    rows = [game(1, True, [("a", 0), ("b", 0), ("c", 3)]), game(2, True, [("a", 0), ("b", 0)]),
            game(3, False, [("a", 0), ("b", 0)]), game(4, True, [("c", 9)])]
    core = lambda r: bonds.core_bonds(r, catalog, chars, version)  # noqa: E731
    assert core(rows[0]) == ("a", "c"), "甲 4 人强化到 Ⅱ 档排第一，其次层数最多的丙"
    assert core(rows[1]) == ("a", "b")
    found = analysis.lineups(rows, core)
    assert found[0].bonds == ("a", "b") and (found[0].games, found[0].wins) == (2, 1)
    assert found[0].operators["op0"] == 1, "核心干员只数赢下的局"
    assert found[0].items["sword"] == 4 and found[0].bands["band_x"] == 1
    assert [x.games for x in found[1:]] == [1, 1], "不足 2 局的排在后面"


def test_isomorph_carriers_count_toward_bonds_in_every_version_of_the_season():
    bonds = importlib.import_module(f"{PKG}.bonds")
    catalog = {"kjeragShip": {
        "bondId": "kjeragShip", "name": "谢拉格", "bondType": 1, "activeCount": 3,
        "effect": "<在场3名不同【谢拉格】干员>伤害提升\n<@ba.kw><在场6名不同【谢拉格】干员></>寒风",
    }}
    chars = {f"k{i}": {"charId": f"k{i}", "bonds": [{"bondId": "kjeragShip"}]} for i in range(2)}
    chars.update({f"o{i}": {"charId": f"o{i}", "bonds": []} for i in range(6)})
    iso, ice, hammer = "chess_item_6_03_e_a", "chess_item_4_10_e_b", "chess_item_1_01_e_a"
    squad = [{"chessInfo": {"charId": f"k{i}"}, "equips": []} for i in range(2)]
    squad += [{"chessInfo": {"charId": f"o{i}"}, "equips": [iso, ice]} for i in range(4)]
    squad.append({"chessInfo": {"charId": "o4"}, "equips": [iso, ice, hammer]})  # 两件都能给盟约，不猜
    squad.append({"chessInfo": {"charId": "o5"}, "equips": [ice]})  # 没带同构体

    def label(record_version, version):
        record = {"versionId": record_version, "chessSquad": squad,
                  "bondInfo": [{"bondId": "kjeragShip", "activate": True, "layer": 120}]}
        return [b.label for b in bonds.active_bonds(record, catalog, chars, version)]

    season = "act3autochess"
    assert label("V3_1_1", {"seasonId": season, "versionId": "V3_1_1"}) == ["谢拉格 Ⅱ · 6人 · 120层"], \
        "序列I（V3_1_1）里带同构体的 4 人也算谢拉格"
    assert label("V3_1", {"seasonId": season, "versionId": "V3_1"}) == ["谢拉格 Ⅱ · 6人 · 120层"]
    assert label("V3_1_1", {"versionId": "V3_1_1"}) == ["谢拉格 Ⅱ · 6人 · 120层"], "没给赛季时按版本号认"
    assert label("V4_1", {"seasonId": "act4autochess", "versionId": "V4_1"}) == ["谢拉格 Ⅰ · 120层"], \
        "别的赛季不套这张对应表"
    assert label("V3_1", {"seasonId": season, "versionId": "V3_1_1"}) == ["谢拉格 · 120层"], \
        "旧版本的对局只写层数"


def test_transfer_keeps_native_and_recorded_bonds_without_double_counting():
    bonds = importlib.import_module(f"{PKG}.bonds")
    version = {"seasonId": "act3autochess", "versionId": "V3_1_1"}
    catalog = {bid: {"name": name, "activeCount": 2, "effect": f"<在场3名不同【{name}】干员>"}
               for bid, name in (("arcaneShip", "奥术"), ("kjeragShip", "谢拉格"))}
    chars = {"caster": {"bonds": [{"bondId": "arcaneShip"}]}}
    carrier = {"chessInfo": {"charId": "caster"}, "equips": ["chess_item_6_03_e_a", "chess_item_4_10_e_b"]}
    record = {**version, "bondInfo": [{"bondId": bid, "activate": True} for bid in catalog],
              "chessSquad": [carrier, {"chessInfo": {"charId": "other", "bondIds": list(catalog)}}]}
    for reported in (["arcaneShip"], ["kjeragShip"], list(catalog)):
        carrier["chessInfo"]["bondIds"] = reported
        actual = {b.label for b in bonds.active_bonds(record, catalog, chars, version)}
        assert actual == {"谢拉格 Ⅰ · 2人", "奥术 Ⅰ · 2人"}


def test_selected_elite_in_history_and_all_match_styles():
    styles = importlib.import_module(f"{PKG}.match_styles")
    member = {"mergeLevel": 0, "chessId": "gold", "chessInfo": {"charId": "a", "goldenChessId": "gold"}}
    record = rec(1, NOW, squad=[member])
    record.update(mode="规程等级20", versionId="V3_1", gameStartTs=NOW - 91 * 3600)
    assert analysis.operator_stats([record])[0].elite == 1
    assert analysis.operator_keys(record) == {"a": 1}
    with tempfile.TemporaryDirectory() as tmp:
        card = cards.WeishuCards(Path(tmp), None, {"versionInfo": {"versionId": "V3_1_1"}})
        assert card.played_label(record) == "V3_1"
        for cls in styles.STYLES:
            model = cls(card, {}, record)
            assert model.members[0]["merge_level"] == 1
            assert "规程等级 20" in model.mode
            assert dict(model.stats)["用时"] == "3天19时"
    member["chessId"] = "normal"
    assert analysis.operator_stats([record])[0].elite == 0


# ---------- 免打扰、日报窗口、排名变化 ----------
def test_quiet_hours_parsing_and_windows():
    parse = settings_mod.parse_quiet_hours
    assert parse("0-8") == (0, 8) and parse("23~7") == (23, 7) and parse(" 22 至 6 ") == (22, 6)
    assert parse("") is None and parse("8-8") is None and parse("25-3") is None and parse("abc") is None
    assert parse("20-24") == (20, 0)
    assert settings_mod.AppSettings.from_config({"push_quiet_hours": "1-7"}).quiet_hours == (1, 7)
    at = lambda h, m=0: datetime(2026, 12, 2, h, m, tzinfo=TZ).timestamp()  # noqa: E731
    assert analysis.in_quiet(at(3), (0, 8)) and not analysis.in_quiet(at(8), (0, 8))
    assert analysis.in_quiet(at(23, 30), (23, 7)) and analysis.in_quiet(at(6), (23, 7)) and not analysis.in_quiet(at(12), (23, 7))
    assert analysis.quiet_window(at(9), (0, 8)) == (int(at(0)), int(at(8)))
    start, end = analysis.quiet_window(at(5), (23, 7))
    assert start == int(at(23) - 86400) and end == int(at(7)), "跨午夜的时段从前一天晚上算起"


def test_day_window_and_rank_change():
    at = lambda h: datetime(2026, 12, 2, h, 30, tzinfo=TZ)  # noqa: E731
    start, end, day = analysis.day_window(at(23), 23)
    assert end - start == 86400 and day == "2026-12-02" and datetime.fromtimestamp(end, TZ).hour == 23
    assert analysis.day_window(at(10), 23)[2] == "2026-12-01", "还没到点就算到昨天"
    old, new, passed = analysis.rank_change(1000, 1100, {"甲": 1050, "乙": 1200, "丙": 900, "丁": 1000})
    assert (old, new, passed) == (3, 2, ["甲"])
    assert analysis.rank_change(1000, 1050, {"甲": 1050})[:2] == (2, 1), "追平不算在前面，但不算超过"
    assert analysis.rank_change(1000, 1050, {"甲": 1050})[2] == []


# ---------- 存储：老库升级、隐身、群设置 ----------
def test_old_group_settings_table_is_upgraded():
    import sqlite3

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "bindings.sqlite3"
        with sqlite3.connect(path) as conn:
            conn.execute("""CREATE TABLE group_settings (bot_id INTEGER NOT NULL, group_id INTEGER NOT NULL,
                            weekly INTEGER NOT NULL DEFAULT 0, last_weekly TEXT NOT NULL DEFAULT '',
                            PRIMARY KEY (bot_id, group_id))""")
            conn.execute("INSERT INTO group_settings VALUES (9, 5, 1, '2026-W48')")
        conn.close()
        store = astr_store.AstrStore(Path(tmp))
        assert store.report_groups("weekly") == [(9, 5, "2026-W48")], "老数据保留"
        assert store.report_groups("daily") == [] and store.disabled_commands(9, 5) == set()
        store.set_report(9, 5, "daily", True)
        store.mark_report(9, 5, "daily", "2026-12-02")
        store.set_disabled(9, 5, {"排行", "对比"})
        assert store.report_groups("daily") == [(9, 5, "2026-12-02")] and store.disabled_commands(9, 5) == {"排行", "对比"}
        assert store.report_enabled(9, 5, "weekly") and store.stats()["daily"] == 1


def test_hidden_users_leave_group_lists():
    tmp, store = make_store()
    with tmp:
        for uid, user in (("a", 1), ("b", 2)):
            store.save(binding(uid, user))
            store.touch_member(9, 77, user)
        store.set_hidden(9, 2, True)
        assert [b.uid for b in store.group_bindings(9, 77)] == ["a"]
        assert len(store.group_bindings(9, 77, include_hidden=True)) == 2
        store.remove(store_mod.Chat(9, 2))
        assert not store.is_hidden(9, 2), "解绑时一起清掉"


# ---------- 百科 ----------
def test_wiki_search_and_clean():
    wiki = importlib.import_module(f"{PKG}.wiki")
    resource = {
        "bonds": [{"bondId": "swift", "name": "灵巧", "effect": "<@ba.kw><在场2名【灵巧】干员></>时生效",
                   "chars": [{"charId": "c2"}]}],
        "chars": [{"charId": "c1", "name": "灵巧近卫", "shopLevel": 2, "bonds": [{"bondId": "swift"}]},
                  {"charId": "c2", "name": "测试术师", "shopLevel": 4}],
        "items": [{"itemId": "i1", "name": "测试长剑", "desc": "攻击力<@ba.vup>+20%</>"}],
        "strategies": [{"strategyId": "s1", "initiatorName": "可露希尔", "name": "全能分队"}],
    }
    assert [e.label for e in wiki.search(resource, "灵巧")] == ["盟约「灵巧」"], "名字完全一样的优先"
    assert {e.id for e in wiki.search(resource, "测试")} == {"c2", "i1"}
    assert wiki.search(resource, "灵巧", "char")[0].id == "c1"
    assert wiki.search(resource, "可露希尔")[0].kind == "band" and wiki.search(resource, "全能分队")[0].id == "s1"
    assert wiki.search(resource, "  ") == [] and wiki.search(resource, "不存在") == []
    assert wiki.texts(resource["bonds"][0]) == [("效果", "在场2名【灵巧】干员时生效")]
    assert wiki.texts(resource["items"][0]) == [("说明", "攻击力+20%")]
    assert [c["charId"] for c in wiki.bond_members(resource, "swift")] == ["c1", "c2"]
    assert [b["name"] for b in wiki.char_bonds(resource, resource["chars"][0])] == ["灵巧"]


# ---------- 服务：权限、禁用指令、排名播报、免打扰汇总 ----------
def test_group_admin_switches_and_disabled_commands():
    async def run():
        tmp, store = make_store()
        with tmp:
            service, _ = make_service(store, admin_ids="555")
            member = store_mod.Chat(9, 1, 77, role="member")
            owner = store_mod.Chat(9, 2, 77, role="owner")
            assert (await service._command(member, "周报", ["开"]))[0] == service_mod.GROUP_ADMIN
            assert "已开启本群日报" in (await service._command(owner, "日报", ["开"]))[0]
            assert store.report_enabled(9, 77, "daily")
            assert (await service._command(member, "禁用", ["排行"]))[0] == service_mod.GROUP_ADMIN
            assert "已在本群关掉：排行" in (await service._command(store_mod.Chat(9, 555, 77), "禁用", ["rank"]))[0]
            assert "本群已关闭「排行」" in (await service._command(member, "排行", []))[0]
            assert "不能关" in (await service._command(owner, "禁用", ["帮助"]))[0]
            assert "本群已关闭「百科」" not in (await service._command(member, "百科", []))[0]
            await service._command(owner, "禁用", ["百科"])
            assert "本群已关闭「百科」" in (await service._command(member, "干员", ["近卫"]))[0], "干员带名字算百科"
            assert (await service._command(member, "干员", []))[0] == service_mod.UNBOUND, "不带名字是个人干员图鉴"
            await service._command(owner, "启用", ["排行", "百科"])
            assert store.disabled_commands(9, 77) == set()
            assert "已开启隐身" in (await service._command(member, "隐身", ["开"]))[0] and store.is_hidden(9, 1)
    asyncio.run(run())


def test_rank_lines_skip_hidden_members():
    tmp, store = make_store()
    with tmp:
        service, _ = make_service(store)
        season = "act3autochess"
        people = {}
        for uid, user, trophy in (("a", 1, 1050), ("b", 2, 1080), ("c", 3, 1200)):
            b = store_mod.Binding(**{**binding(uid, user).__dict__, "push_group": 77, "nickname": f"博士{uid}#1"})
            store.save(b)
            store.touch_member(9, 77, user)
            store.archive(uid, season, [rec(user, NOW - 600, trophy=trophy)], NOW)
            people[uid] = b
        game = dict(rec(9, NOW, trophy=1100), trophyBefore=1040)
        store.archive("a", season, [game], NOW)
        assert service._rank_lines(people["a"], [(people["a"], game)], season) == ["博士a 超过 博士b，升到本群奖杯第 2"]
        store.set_hidden(9, 2, True)
        assert service._rank_lines(people["a"], [(people["a"], game)], season) == [], "隐身的人不算名次"
        store.set_hidden(9, 1, True)
        assert service._rank_lines(people["a"], [(people["a"], game)], season) == []
        private = store_mod.Binding(**{**people["c"].__dict__, "push_group": None})
        assert service._rank_lines(private, [(private, game)], season) == [], "私聊播报不写排名"


def test_quiet_hours_hold_pushes_then_send_one_digest():
    class HistoryClient(FakeClient):
        def __init__(self, records):
            super().__init__()
            self.records = records

        async def get_garrison_history(self, cred, uid, season_id):
            self.history_calls.append(uid)
            return list(self.records)

    async def run():
        hour = datetime.now(TZ).hour
        holding = (hour, (hour + 2) % 24)
        finished = ((hour - 3) % 24, (hour - 1) % 24)
        start, _ = analysis.quiet_window(time.time(), finished)
        games = [rec(1, start + 600, trophy=1010), rec(2, start + 1800, trophy=1030), rec(3, start + 2400, ok=False)]
        original_sleep = asyncio.sleep
        service_mod.asyncio.sleep = lambda *_: original_sleep(0)
        try:
            for quiet, expected in ((holding, 0), (finished, 1)):
                tmp, store = make_store()
                with tmp:
                    service, sent = make_service(store, push_quiet_hours=f"{quiet[0]}-{quiet[1]}")
                    service.client = HistoryClient(games)
                    store.save(binding("u", since=start - 60, season="act3autochess"))
                    from unittest.mock import patch
                    with patch.object(store_mod.time, "time", return_value=start - 60):
                        store.set_push(store_mod.Chat(9, 1, 77), True)
                    await service.poll_once()
                    assert len(sent) == expected * 2, (quiet, len(sent))
                    if expected:
                        chat, text, image = sent[0]
                        assert text.startswith("卫戍协议 · 免打扰时段") and "博士u：3 局 2 胜，奖杯" in text, text
                        assert image[:4] == b"\x89PNG"
                        await service.poll_once()
                        assert [row[0].group_id for row in sent] == [None, 77], "各会话只汇总一次"
        finally:
            service_mod.asyncio.sleep = original_sleep
    asyncio.run(run())


def test_new_cards_render_with_sparse_resource():
    import httpx

    insight = importlib.import_module(f"{PKG}.insight_cards")
    wiki = importlib.import_module(f"{PKG}.wiki")
    resource = {"versionInfo": {"seasonId": "act3autochess", "versionId": "V3_1"}, "chars": [], "items": [],
                "strategies": [], "bonds": [{"bondId": "x", "name": "某盟约"}], "image": []}
    player = {"uid": "1", "nickname": "博士#1", "channel": "官服"}
    rows = [dict(rec(i, NOW - i * 3600, ok=i % 2 == 0), bondInfo=[{"bondId": "x", "activate": True, "layer": 2}])
            for i in range(5)]
    with tempfile.TemporaryDirectory() as tmp, httpx.Client() as client:
        c = insight.GarrisonCards(Path(tmp), client, resource)
        found = analysis.lineups(rows, c.core)
        for data in (
            c.render_analysis_card(player, rows, "全部模式 · 本赛季"),
            c.render_analysis_card(player, [], "单人模拟 · 近 7 天"),
            c.render_lineup_card(player, found, "全部模式 · 本赛季", len(rows)),
            c.render_lineup_card(player, [], "全部模式 · 本赛季", 0),
            c.render_profile_card(player, rows),
            c.render_profile_card(player, []),
            c.render_wiki_card(wiki.search(resource, "某盟约")[0]),
            c.render_weekly_card([], {}, {}, NOW - 86400, NOW, "今日", "群日报", "%m-%d %H:%M"),
        ):
            assert data[:4] == b"\x89PNG"


def test_unknown_bosses_show_placeholder_and_are_listed():
    names = {"boss_1": {"name": "已知 Boss", "hidden": False}}
    assert analysis.boss_name(names, {"bossId": "boss_99"}) == ("未知 Boss", False)
    assert analysis.boss_name(names, {"bossId": "boss_99", "isHidden": True}) == ("未知 Boss", True)
    # 历史胜负交替、奖杯更高，新局只会有首杀这一条高光
    history = [rec(i, NOW - 3600 * (i + 1), ok=i % 2 == 0, trophy=1100) for i in range(6)]
    new = rec(9, NOW, trophy=950, bosses=[{"bossId": "boss_99", "isKilled": True, "isHidden": True}])
    assert analysis.highlights(new, history, names) == ["首杀隐藏 Boss"]
    records = [new, rec(8, NOW - 60, bosses=[{"bossId": "boss_1"}, {"bossId": "boss_42"}, {}])]
    assert analysis.unknown_bosses(records, names) == ["boss_42", "boss_99"]
    assert analysis.unknown_bosses(records[1:], {**names, "boss_42": {"name": "x"}}) == []


def test_astrbot_admin_can_diagnose_in_private_and_unknown_bosses_listed():
    async def run():
        tmp, store = make_store()
        with tmp:
            service, _ = make_service(store)  # 没填 admin_ids
            store.save(binding("u", 1))
            store.archive("u", "act3autochess", [rec(1, NOW - 60, bosses=[{"bossId": "boss_77", "isKilled": True}])], NOW)
            denied = "仅限授权管理员在私聊中使用。"
            assert (await service._command(store_mod.Chat(9, 5), "诊断", []))[0] == denied
            assert (await service._command(store_mod.Chat(9, 5, 77, role="admin"), "诊断", []))[0] == denied, \
                "群里的管理员身份不能用私聊管理指令"
            report = (await service._command(store_mod.Chat(9, 5, role="admin"), "诊断", []))[0]
            assert report.startswith("可露希尔的卫戍终端") and "boss_names.json 没收录的 Boss：boss_77" in report, report
            listing = (await service._command(store_mod.Chat(9, 5, role="admin"), "用户", []))[0]
            assert "博士u" in listing
    asyncio.run(run())


def test_expired_credentials_notify_once_in_the_right_place_after_quiet_hours():
    class ExpiredClient(FakeClient):
        async def get_garrison_history(self, cred, uid, season_id):
            raise skland.SklandAuthError("测试：凭证失效")

    async def run():
        hour = datetime.now(TZ).hour
        original_sleep = asyncio.sleep
        service_mod.asyncio.sleep = lambda *_: original_sleep(0)
        try:
            tmp, store = make_store()
            with tmp:
                service, _ = make_service(store, push_quiet_hours=f"{hour}-{(hour + 2) % 24}")
                service.client = ExpiredClient()
                calls = []

                async def send(chat, text, image, mention=None):
                    calls.append((chat, text, mention))

                service.send = send
                in_group = store_mod.Binding(**{**binding("g", 1).__dict__, "push_group": 77})
                friend = store_mod.Binding(**{**binding("f", 2).__dict__, "friend": True})
                rebound = store_mod.Binding(**{**binding("r", 3).__dict__, "friend": True})
                blocked = store_mod.Binding(**{**binding("b", 4).__dict__, "push_group": 88})
                for b in (in_group, friend, rebound, blocked):
                    store.save(b)
                store.set_disabled(9, 88, {"推送"})
                store.set_push(store_mod.Chat(9, 1, 88), True)
                store.set_push(store_mod.Chat(9, 2, 77), True)

                await service.poll_once()
                assert not store.subscriptions()
                assert calls == [], "免打扰时段内先不提醒"
                assert all(not store.get(store_mod.Chat(9, u)).push for u in (1, 2, 3, 4)), "失效的人播报都关掉"
                store.save(store_mod.Binding(**{**rebound.__dict__, "cred": "cred-new", "push": False}))

                service.settings = dataclasses.replace(service.settings, quiet_hours=None)
                await service.poll_once()
                assert len(calls) == 2, calls
                group_call = next(c for c in calls if c[0].group_id == 77)
                assert group_call[1] == service_mod.EXPIRED_PUSH and group_call[2] == 1, "群里 @本人"
                private_call = next(c for c in calls if c[0].group_id is None)
                assert private_call[0].user_id == 2 and private_call[2] is None, "好友绑定的发私聊，不 @"
                await service.poll_once()
                assert len(calls) == 2, "只提醒一次"
        finally:
            service_mod.asyncio.sleep = original_sleep
    asyncio.run(run())


def test_commands_in_replies_and_cards_follow_the_wake_prefix():
    async def run():
        tmp, store = make_store()
        with tmp:
            service, sent = make_service(store)
            chat = store_mod.Chat(9, 1, 77)
            assert service.prefix(chat) == "/", "没给唤醒词时按 /"
            service._wake_prefix = lambda c: "+"
            assert service.localize(chat, "请先 /卫戍 解绑，再 /卫戍 绑定。") == "请先 +卫戍 解绑，再 +卫戍 绑定。"
            await service.handle(chat, "帮助 文字")
            assert "+卫戍 排行" in sent[-1][1] and "/卫戍" not in sent[-1][1]
            text, image = await service._help_card(chat)
            assert image[:4] == b"\x89PNG" and "/卫戍" in text, "文字在发出时才换前缀"
            for broken in (lambda c: "", lambda c: "  ", lambda c: None, lambda c: 1 / 0):
                service._wake_prefix = broken
                assert service.prefix(chat) == "/"
    asyncio.run(run())


def test_undeliverable_pushes_and_reports_are_given_up_after_a_while():
    class HistoryClient(FakeClient):
        async def get_garrison_history(self, cred, uid, season_id):
            self.history_calls.append(uid)
            return [rec(1, NOW - 60, trophy=1010)]

    async def run():
        original_sleep = asyncio.sleep
        service_mod.asyncio.sleep = lambda *_: original_sleep(0)
        try:
            tmp, store = make_store()
            with tmp:
                service, _ = make_service(store)
                service.client = HistoryClient()
                attempts = []

                async def broken_send(chat, text, image, mention=None):
                    attempts.append(chat)
                    raise RuntimeError("找不到卫戍播报会话")

                service._send_raw = broken_send
                store.save(binding("u", 1, since=NOW - 3600))
                await service.poll_once()
                await service.poll_once()
                assert len(attempts) == 2, "两小时内每轮照常重试"
                (key,) = [k for k in service._failing if k[0] == 9]
                service._failing[key] -= service_mod.GIVE_UP_SECONDS + 1  # 假装已经失败了两个多小时
                await service.poll_once()
                assert len(attempts) == 3 and store.delivered(key) and key not in service._failing
                await service.poll_once()
                assert len(attempts) == 3, "放弃后不再重新出图重试"

                store.set_report(9, 77, "daily", True)

                async def make(chat):
                    return b"\x89PNG"

                await service._scheduled_reports("daily", "2026-12-03", make, "日报")
                assert store.report_groups("daily") == [(9, 77, "")], "发不出去先不记为已发"
                report_key = ("report", "daily", 9, 77, "2026-12-03")
                service._failing[report_key] -= service_mod.GIVE_UP_SECONDS + 1
                await service._scheduled_reports("daily", "2026-12-03", make, "日报")
                assert store.report_groups("daily") == [(9, 77, "2026-12-03")], "失败两小时后记为已发，这期不再重试"

                service._wake_prefix = None
                report = await service._diagnose(store_mod.Chat(9, 5))
                assert "最近发不出去的会话" in report and "· 私聊 1 · " in report and "已放弃 1 条" in report, report
                assert "· 群 77 · " in report, report

                async def good_send(chat, text, image, mention=None):
                    attempts.append(chat)

                service._send_raw = good_send
                service._send_ok(("report", "daily", 9, 77, "x"), store_mod.Chat(9, 0, 77))
                assert "群 77" not in service._send_errors, "这个会话发成功一次就从诊断里去掉"
        finally:
            service_mod.asyncio.sleep = original_sleep
    asyncio.run(run())


def test_each_command_logs_one_line_without_ids_or_arguments():
    async def run():
        tmp, store = make_store()
        with tmp:
            service, sent = make_service(store)
            before = len(STUB_LOGGER.records)
            await service.handle(store_mod.Chat(9, 12345, 77), "帮助 文字")
            await service.handle(store_mod.Chat(9, 12345), "查询")
            await service.handle(store_mod.Chat(9, 12345, 77), "乱打的字 秘密参数")
            lines = [m for level, m, _ in STUB_LOGGER.records[before:] if level == "info" and m.startswith("卫戍指令")]
            assert len(lines) == 3, lines
            assert lines[0].startswith("卫戍指令 帮助 · 群聊 · 文字 · ") and lines[0].endswith(" ms")
            assert lines[1].startswith("卫戍指令 查询 · 私聊 · 文字 · "), lines[1]
            assert lines[2].startswith("卫戍指令 其他 · 群聊 · "), lines[2]
            assert not any("12345" in line or "77" in line.split(" · ")[1] or "秘密" in line for line in lines)
    asyncio.run(run())


def test_mistyped_commands_get_the_closest_one():
    suggest = service_mod.suggest
    assert suggest("战技") == ["战绩"] and suggest("排行版") == ["排行"] and suggest("histroy") == ["战绩"]
    assert suggest("对象") == ["对局", "对比"], "一样像的都给"
    assert suggest("今天打得怎么样") == []
    assert not {"查", "查统计", "用户", "诊断"} & set(service_mod.SUGGESTABLE.values()), "不提示管理员指令"

    async def run():
        tmp, store = make_store()
        with tmp:
            service, sent = make_service(store)
            service._wake_prefix = lambda chat: "+"
            for text in ("战技", "对象", "今天打得怎么样"):
                await service.handle(store_mod.Chat(9, 1, 77), text)
            one, two, none = (text for _, text, _ in sent)
            assert one == "没有「战技」这个指令，是想用 +卫戍 战绩 吗？发送 +卫戍 帮助 查看全部指令。", one
            assert "+卫戍 对局 还是 +卫戍 对比 吗" in two, two
            assert none == service_mod.HELP.replace("/卫戍", "+卫戍"), "猜不到就照旧给文字帮助"
    asyncio.run(run())


def test_bind_result_tells_how_to_turn_on_pushes():
    hint = service_mod.WeishuService._bound_hint
    group, friend, temporary = store_mod.Chat(9, 1, 77), store_mod.Chat(9, 1), store_mod.Chat(9, 1, temporary_group=77)
    assert hint(group, False) == hint(friend, False) and "/卫戍 推送 开" in hint(group, False)
    assert hint(temporary, False).startswith("回到群里发送"), "临时会话里用不了查询和推送"
    assert "已开启" in hint(friend, True) and "推送 开" not in hint(friend, True)


def test_chat_tool_logs_one_line_and_explains_failures():
    import httpx

    async def run():
        tmp, store = make_store()
        with tmp:
            service, _ = make_service(store)
            store.save(binding("100", 13579))
            store.save(binding("200", 24680))
            store.touch_member(9, 77, 24680)
            group = store_mod.Chat(9, 13579, 77)

            async def history(cred, uid, season):
                return [dict(rec(1, NOW - 600, diff="ABYSS"), mode="规程等级20")]

            async def broken(cred, uid, season):
                raise httpx.ReadTimeout("slow")

            service.client.get_garrison_history = history
            before = len(STUB_LOGGER.records)
            mine = await service.tool_summary(group, "")
            assert "规程等级 20" in mine, mine
            assert (await service.tool_summary(group, "博士200")).startswith("博士200（官服）")
            assert "没找到「没这人」" in await service.tool_summary(group, "没这人")
            assert "还没绑定" in await service.tool_summary(store_mod.Chat(9, 5, 77), "我")
            service.client.get_garrison_history = broken
            store.archive("100", "act3autochess", [], 1000)  # 上次拉取是很久以前
            stale = await service.tool_summary(group, "")
            assert "规程等级 20" in stale and "森空岛响应超时，先用" in stale, stale
            store.forget_uid("100")
            store.remove(store_mod.Chat(9, 13579))
            store.forget_uid("100")
            store.save(binding("100", 13579))
            assert await service.tool_summary(group, "") == service_mod.TIMEOUT, "没有存档就回一句说明，不抛给 AstrBot"
            lines = [m for level, m, _ in STUB_LOGGER.records[before:] if level == "info" and m.startswith("卫戍工具")]
            heads = [line.rsplit(" · ", 1)[0] if "（存档" not in line else line.split("（存档")[0].rsplit(" · ", 1)[0] for line in lines]
            assert heads == [
                "卫戍工具 战绩（自己） · 群聊 · 已回答", "卫戍工具 战绩（群友） · 群聊 · 已回答",
                "卫戍工具 战绩（群友） · 群聊 · 没找到", "卫戍工具 战绩（自己） · 群聊 · 未绑定",
                "卫戍工具 战绩（自己） · 群聊 · 用存档回答", "卫戍工具 战绩（自己） · 群聊 · 出错（ReadTimeout）",
            ], lines
            assert not any(word in line for line in lines for word in ("13579", "24680", "博士200", "没这人")), lines
    asyncio.run(run())


timing = importlib.import_module(f"{PKG}.timing")


def test_phase_timings_merge_overlaps_and_follow_threads():
    async def run():
        with timing.phase("森空岛"):  # 不在指令里：什么也不记、也不报错
            pass
        with timing.measure() as phases:
            async def fetch():
                with timing.phase("森空岛"):
                    await asyncio.sleep(0.05)

            def render():
                with timing.phase("出图"):
                    time.sleep(0.02)

            await asyncio.gather(fetch(), fetch(), fetch())
            await asyncio.to_thread(render)
        assert 0.04 <= phases.totals["森空岛"] < 0.12, "同时拉三个人按重叠后的时长算，不是三倍"
        assert phases.totals["出图"] >= 0.015, "线程里的出图也记到这条指令上"
        summary = phases.summary()
        assert summary.startswith("森空岛 ") and " · 出图 " in summary and summary.endswith(" ms"), summary
        assert timing._current.get() is None
    asyncio.run(run())


def test_skland_reuses_connections_and_resends_once_when_a_reused_one_was_closed():
    import httpx

    assert "Connection" not in skland.build_sign("t", "/p", "", "cred"), "带 Connection: close 就没法复用"
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/api/v1/auth/refresh":
            return httpx.Response(200, json={"code": 0, "data": {"token": "t"}})
        if broken and len(calls) <= broken[0]:
            raise broken[1]("closed", request=request)
        return httpx.Response(200, json={"code": 0, "data": {"records": [{"id": 1}]}})

    async def run():
        client = skland.SklandClient()
        real = await client._get_client()
        assert (real.timeout.read, real.timeout.connect) == (15.0, 8.0)
        await real.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            assert await client.get_garrison_history("cred", "uid", "s") == [{"id": 1}]
            assert len(calls) == 3, calls
            calls.clear()
            broken[:] = [9, httpx.RemoteProtocolError]
            try:
                await client.get_garrison_history("cred", "uid", "s")
            except httpx.RemoteProtocolError:
                pass
            else:
                raise AssertionError("一直断开就该报错")
            assert len(calls) == 2, "只重发一次"
            calls.clear()
            broken[:] = [9, httpx.ReadTimeout]
            try:
                await client.get_garrison_history("cred", "uid", "s")
            except httpx.ReadTimeout:
                pass
            assert len(calls) == 1, "超时不重发，免得等两遍"
        finally:
            await client.close()
    broken = [2, httpx.RemoteProtocolError]
    asyncio.run(run())


def _group_service(store, failing, exc, avatars=None):
    """三个人都有存档的群；failing 里的人拉战绩时抛 exc。返回 (service, 出图记录, 请求记录)。"""
    import httpx

    season = "act3autochess"
    for user in (1, 2, 3):
        store.save(binding(f"u{user}", user))
        store.touch_member(9, 77, user)
        store.archive(f"u{user}", season, [rec(user, NOW - 5000, trophy=1000 * user)], NOW - 90000)
    service, sent = make_service(store)
    calls, drawn = [], []

    class Client(FakeClient):
        async def get_garrison_resource(self, cred, uid, season_id="", version_id=""):
            calls.append(("resource", uid))
            await asyncio.sleep(0.01)  # 真实请求总要等一会儿，别人这时在排队
            if uid in failing:
                raise exc
            return {"versionInfo": {"seasonId": season}}

        async def get_garrison_history(self, cred, uid, season_id):
            calls.append(("history", uid))
            if uid in failing:
                raise exc
            return [rec(int(uid[1:]), NOW - 5000, trophy=1000 * int(uid[1:]))]

        async def get_player_info(self, cred, uid):
            calls.append(("avatar", uid))
            if avatars is None:
                raise httpx.ConnectError("down")
            return {"status": {"avatar": {"url": avatars}}}

    service.client = Client()

    def render(kind, resource, *args, **kwargs):
        drawn.append((kind, args, kwargs))
        return b"png"

    service._render = render
    return service, drawn, calls


def test_one_failing_member_does_not_spoil_group_cards():
    import httpx

    expired, slow = service_mod.SklandAuthError("x"), httpx.ReadTimeout("slow")
    everyone = {"博士u3": "3000", "博士u2": "2000", "博士u1": "1000"}
    group = store_mod.Chat(9, 2, 77)

    async def rank(failing, exc, cached=False):
        tmp, store = make_store()
        with tmp:
            service, drawn, calls = _group_service(store, failing, exc)
            if cached:
                service._resource_cache = (time.monotonic() - 10**6, {"versionInfo": {"seasonId": "act3autochess"}})
            text, image = await service._rank(group, "")
            values = {e["player"]["nickname"]: e["value"] for e in drawn[0][1][0]}
            assert image and values == everyone, (failing, exc, values)
            return text, calls

    async def run():
        assert (await rank((), None))[0] == ""
        for failing in (("u1",), ("u3",), ("u1", "u2")):
            text, calls = await rank(failing, expired)
            assert all(f"博士{uid}" in text for uid in failing) and "之前存下的" in text, text
            assert not {("avatar", uid) for uid in failing} & set(calls), "刚失败过的人不再为头像等一次"
        text, _ = await rank(("u3",), slow)
        assert text.startswith("博士u3 的战绩") and "博士u1" not in text, text
        text, calls = await rank(("u1", "u2", "u3"), slow, cached=True)
        assert calls == [("resource", "u1")], ("一个人超时后，别人不再接着各等一遍", calls)
        text, _ = await rank(("u1", "u2", "u3"), expired, cached=True)
        assert "没有绑定" not in text, text

        tmp, store = make_store()
        with tmp:
            service, _, _ = _group_service(store, ("u1", "u2", "u3"), slow)
            try:
                await service._rank(group, "")
            except httpx.ReadTimeout:
                pass
            else:
                raise AssertionError("赛季都不知道时照实报错")
            assert (await service._rank(store_mod.Chat(9, 2, 78), ""))[0] == service_mod.NO_MEMBERS

            bug, _, _ = _group_service(store, ("u1",), KeyError("bug"))
            try:
                await bug._rank(group, "")
            except KeyError:
                pass
            else:
                raise AssertionError("插件自己的错误不能当成森空岛的问题盖过去")
            others = asyncio.all_tasks() - {asyncio.current_task()}
            await asyncio.gather(*others, return_exceptions=True)  # 等别人那几份写完再删临时目录
    asyncio.run(run())


def test_scheduled_reports_wait_for_skland_before_using_stored_matches():
    import httpx

    async def run():
        tmp, store = make_store()
        with tmp:
            service, drawn, _ = _group_service(store, ("u3",), httpx.ConnectError("down"))
            sent = []

            async def send(chat, text, image, mention=None):
                sent.append(text)

            service._send_raw = send
            store.set_report(9, 77, "daily", True)
            at = datetime.now(TZ).replace(hour=23, minute=5).timestamp()
            await service.daily_once(at)
            assert not sent and store.report_groups("daily")[0][2] == "", "先不发，也不记为已发"
            key = next(iter(service._failing))
            service._failing[key] = time.time() - service_mod.REPORT_PATIENCE - 1
            await service.daily_once(at)
            assert len(sent) == 1 and "博士u3 的战绩" in sent[0], sent
            assert not service._failing and store.report_groups("daily")[0][2], "发出去了就记下"

            made = await service._report_image(store_mod.Chat(9, 1, 77), 0, NOW, "今日", "群日报")
            assert made[0].startswith("博士u3") and made[1], "有人主动要时直接用存档"
    asyncio.run(run())


def test_personal_cards_use_stored_matches_when_skland_is_down():
    import httpx

    async def run():
        tmp, store = make_store()
        with tmp:
            slow = httpx.ReadTimeout("slow")
            service, drawn, calls = _group_service(store, ("u1",), slow)
            service._resource_cache = (time.monotonic() - 10**6, {"versionInfo": {"seasonId": "act3autochess"}})
            me = store.get(store_mod.Chat(9, 1))
            saved = service_mod.fmt_time(NOW - 90000)
            text, image = await service._query(me, "战绩", "")
            assert image and text.startswith(f"森空岛响应超时，先用 {saved} 存下的战绩。\n查看单局详情"), text
            assert ("avatar", "u1") not in calls, "森空岛都超时了，不再为头像等"
            text, _ = await service._query(me, "查询", "")
            assert text == f"森空岛响应超时，先用 {saved} 存下的战绩。", text
            store.expire_fetch("u1")
            assert "先用之前存下的战绩" in (await service._query(me, "查询", ""))[0]
            calls.clear()
            text, _ = await service._compare(store_mod.Chat(9, 1, 77), me, ["博士u2"], ())
            assert text.startswith("博士u1、博士u2 的战绩") and calls == [("resource", "u1")], (text, calls)
            service._resource_cache = (time.monotonic(), service._resource_cache[1])
            text, _ = await service._compare(store_mod.Chat(9, 1, 77), me, ["博士u2"], ())
            assert text.startswith("博士u1 的战绩"), "只有一个人拉不到时，另一个人照常更新"
            service._resource_cache = (time.monotonic() - 10**6, service._resource_cache[1])

            other = _group_service(store, ("u1",), service_mod.SklandError("维护中，请等待。(code=1)"))[0]
            other._resource_cache = service._resource_cache
            assert (await other._query(me, "查询", ""))[0].startswith("森空岛返回错误：维护中，先用")
            for exc in (service_mod.SklandAuthError("x"), KeyError("bug")):
                other = _group_service(store, ("u1",), exc)[0]
                other._resource_cache = service._resource_cache
                try:
                    await other._query(me, "查询", "")
                except type(exc):
                    pass
                else:
                    raise AssertionError("凭证失效要提示重新绑定，插件自己的错误要照实报")
    asyncio.run(run())


def test_avatar_never_holds_a_card_for_long():
    async def run():
        tmp, store = make_store()
        with tmp:
            service, _, calls = _group_service(store, (), None, avatars="https://a/new.png")
            b = store.get(store_mod.Chat(9, 1))
            assert (await service._player(b, ask=False))["avatar_url"] is None and not calls
            assert (await service._player(b))["avatar_url"] == "https://a/new.png"
            assert (await service._player(b))["avatar_url"] == "https://a/new.png" and len(calls) == 1, "一天内不再问"

            with store.connect() as conn:
                conn.execute("UPDATE profiles SET avatar_url='https://a/old.png', updated=0")

            async def hang(cred, uid):
                calls.append(("hang", uid))
                await asyncio.sleep(30)

            service.client.get_player_info = hang
            wait, service_mod.AVATAR_WAIT = service_mod.AVATAR_WAIT, 0.05
            try:
                started = time.perf_counter()
                assert (await service._player(b))["avatar_url"] == "https://a/old.png", "问不到就用上次的"
                assert time.perf_counter() - started < 1
                await service._player(b)
                assert calls.count(("hang", "u1")) == 1, "刚失败过，先不再问"
            finally:
                service_mod.AVATAR_WAIT = wait
            infos = await service._players([store.get(store_mod.Chat(9, u)) for u in (3, 1)], skip={"u3"})
            assert [p["uid"] for p in infos] == ["u3", "u1"]
    asyncio.run(run())


def test_skland_requests_are_timed_as_one_phase():
    import httpx

    def handler(request):
        if request.url.path == "/api/v1/auth/refresh":
            return httpx.Response(200, json={"code": 0, "data": {"token": "t"}})
        return httpx.Response(200, json={"code": 0, "data": {"records": [{"id": 1}]}})

    async def run():
        client = skland.SklandClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            with timing.measure() as phases:
                assert await client.get_garrison_history("cred", "uid", "s") == [{"id": 1}]
            assert set(phases.totals) == {"森空岛"}, phases.totals
        finally:
            await client.close()
    asyncio.run(run())


def test_command_log_says_where_the_time_went_and_bind_results_get_their_own_line():
    import httpx

    class SlowClient(FakeClient):
        async def get_garrison_history(self, cred, uid, season_id):
            with timing.phase("森空岛"):
                await asyncio.sleep(0.03)
            return [rec(1, NOW - 600), rec(2, NOW - 4000, ok=False)]

        async def get_arknights_binding(self, cred):
            return {"uid": "200", "nickname": "新博士#1", "channel": "官服"}

    async def run():
        tmp, store = make_store()
        with tmp:
            service, sent = make_service(store)
            service.client = SlowClient()
            quick = service._send_raw

            async def slow_send(chat, text, image, mention=None):
                await asyncio.sleep(0.02)
                await quick(chat, text, image, mention)

            service._send_raw = slow_send
            store.save(binding("100", 1))
            before = len(STUB_LOGGER.records)
            await service.handle(store_mod.Chat(9, 1, 77), "战绩")
            line = [m for _, m, _ in STUB_LOGGER.records[before:] if m.startswith("卫戍指令 战绩")][-1]
            head, _, detail = line.partition("（")
            assert " · 群聊 · 出图 · " in head and head.endswith(" ms"), line
            assert detail.startswith("森空岛 ") and "出图 " in detail and detail.endswith(" ms）"), line
            skland_ms = int(detail.split(" ")[1])
            assert 25 <= skland_ms < 1000, line
            names = [part.split(" ")[0] for part in detail.rstrip("）").split(" · ")]
            assert names == [n for n in timing.ORDER if n in names] and {"存档", "发送"} <= set(names), line

            originals = service_mod.qr_start, service_mod.qr_poll, service_mod.qr_finish

            async def down(proxy=""):
                raise httpx.ConnectError("down")

            async def start(proxy=""):
                return {"url": "https://example.invalid/scan", "scan_id": "s"}

            async def poll(scan_id, proxy=""):
                return "code"

            async def finish(code, proxy=""):
                return {"cred": "cred-new"}

            async def bind(user):
                await service.handle(store_mod.Chat(9, user, 77), "绑定")
                await asyncio.gather(*list(service.pending.values()))

            try:
                before = len(STUB_LOGGER.records)
                service_mod.qr_start = down
                await bind(24680)
                service_mod.qr_start, service_mod.qr_poll, service_mod.qr_finish = start, poll, finish
                await bind(13579)
            finally:
                service_mod.qr_start, service_mod.qr_poll, service_mod.qr_finish = originals
            lines = [m for level, m, _ in STUB_LOGGER.records[before:] if level == "info"]
            assert sum(m.startswith("卫戍指令 绑定 · 群聊 · 开始扫码 · ") for m in lines) == 2, lines
            assert any(m.startswith("卫戍绑定 · 群聊 · 失败（ConnectError） · ") for m in lines), lines
            assert any(m.startswith("卫戍绑定 · 群聊 · 绑定成功 · ") for m in lines), lines
            assert not any("24680" in m or "13579" in m for m in lines if m.startswith("卫戍")), "日志不记 QQ 号"
            assert store.get(store_mod.Chat(9, 13579, 77)).nickname == "新博士#1"
    asyncio.run(run())


# ---------- 百科：游戏数据（数值、天赋、卫戍效果） ----------
def test_gamedata_extracts_stats_talents_and_garrison_effects():
    t = fake_gamedata.tables()
    data = gamedata.extract(t["activity_table"], t["character_table"], t["battle_equip_table"])
    assert data["season"] == "act9autochess" and list(data["versions"]) == ["V9_1", "V9_2"], "没给赛季就用最近开的那期"
    char = data["versions"]["V9_2"]["chars"]["char_x"]
    normal, golden = sorted(char["levels"], key=lambda l: l["golden"])
    assert char["name"] == "测试医疗" and (normal["phase"], normal["level"], golden["phase"], golden["level"]) == (1, 40, 2, 30)
    assert normal["stats"] == [["生命", "1390"], ["攻击", "278"], ["防御", "89"], ["法抗", "0"], ["阻挡", "1"], ["攻击间隔", "2.85 秒"]]
    stats = dict(golden["stats"])
    assert (stats["生命"], stats["攻击"], stats["防御"], stats["法抗"]) == ("1733", "357", "113", "10"), "按等级插值再加 2 级模组"
    assert golden["module"] and not normal["module"]
    assert normal["talents"] == [["鼓舞", "攻击力+8%"]], "潜能 4 才有的、还没解锁的、隐藏的都不算"
    assert golden["talents"] == [["鼓舞", "攻击力+15%，且防御力+5%"]], "2 级模组升级天赋；改召唤物的那条不算"
    assert normal["effect"] == ["获得时：盟约层数+3", "战斗中：攻击力+5%"] and golden["effect"] == ["战斗中：攻击力+10%"]
    assert data["versions"]["V9_1"]["chars"]["char_x"]["levels"][0]["effect"][0] == "获得时：盟约层数+2", "每个版本的效果分开存"
    assert set(data["versions"]["V9_2"]["chars"]) == {"char_x"}, "自选干员（没有 charId）跳过"
    assert gamedata.extract(t["activity_table"], t["character_table"], {}, "act1autochess")["season"] == "act1autochess"
    assert gamedata.extract(t["activity_table"], t["character_table"], {}, "act5autochess") is None
    assert gamedata.fill("{-atk:0.0%} {cnt} {missing:0%}", [{"key": "ATK", "value": 0.125}, {"key": "cnt", "value": 3.0}]) \
        == "-12.5% 3 {missing:0%}"


def test_gamedata_rows_follow_skland_traits():
    t = fake_gamedata.tables()
    info = gamedata.extract(t["activity_table"], t["character_table"], t["battle_equip_table"])["versions"]["V9_2"]["chars"]["char_x"]
    rows = gamedata.rows([{"mergeLevel": 0, "evolvePhase": 1, "level": 40}, {"mergeLevel": 1, "evolvePhase": 2, "level": 60}], info)
    assert [r["label"] for r in rows] == ["普通", "精锐"]
    assert rows[0]["stats"] and rows[0]["talents"] and rows[0]["effect"]
    assert (rows[1]["stats"], rows[1]["talents"], rows[1]["effect"]) == ([], [], ["战斗中：攻击力+10%"]), \
        "精英阶段或等级对不上时只配卫戍效果"
    assert [r["label"] for r in gamedata.rows([], info)] == ["普通", "精锐"], "森空岛没给合成等级时用游戏数据的两档"
    assert gamedata.rows([{"mergeLevel": 0, "evolvePhase": 1, "level": 40}], None)[0]["stats"] == []


def test_gamedata_downloads_in_background_caches_and_retries_later():
    import httpx

    async def run():
        with tempfile.TemporaryDirectory() as tmp:
            path, calls = Path(tmp) / "gamedata.json", []
            gd = gamedata.GameData(path, url="https://mirror.test/excel",
                                   transport=fake_gamedata.transport(httpx, fake_gamedata.tables(), calls))
            want = {"seasonId": "act9autochess", "versionId": "V9_1"}
            assert gd.lookup("char_x", "", want) is None and gd.stale(want)
            assert gd.ensure(want) and gd.running and not gd.ensure(want), "正在下载时不重复开"
            assert "正在后台下载" in gd.note(want)
            await gd._task
            assert sorted(u.rsplit("/", 1)[-1] for u in calls) == ["activity_table.json", "battle_equip_table.json", "character_table.json"]
            assert all(u.startswith("https://mirror.test/excel/") for u in calls), calls
            assert gd.lookup("char_x", "", want)["levels"][0]["effect"][0] == "获得时：盟约层数+2", "按森空岛的版本取"
            assert gd.lookup("char_x", "", {"seasonId": "act9autochess", "versionId": "V9_9"})["levels"][0]["effect"][0] \
                == "获得时：盟约层数+3", "版本对不上时用最新的"
            assert gd.lookup("nope", "测试医疗", want) is not None, "编号对不上时按名字找"
            assert gd.lookup("char_x", "", {"seasonId": "act8autochess"}) is None
            assert not gd.stale(want) and gd.note(want) == "" and not gd.ensure(want)
            assert "act9autochess V9_1/V9_2 · 1 名干员" in gd.status()
            assert gamedata.GameData(path, url="https://mirror.test/excel").lookup("char_x", "", want), "摘录存在磁盘上，重启后直接用"

            calls.clear()
            new = {"seasonId": "act10autochess", "versionId": "V10_1"}
            assert gd.stale(new) and gd.ensure(new)
            await gd._task
            assert gd.error is None and "还没有这个赛季" in gd.note(new) and len(calls) == 3
            assert not gd.ensure(new), "数据表里还没有新赛季：几个小时内不再下载"
            assert gd.lookup("char_x", "", want) is not None, "旧摘录留着"

            broken = gamedata.GameData(Path(tmp) / "b.json", url="https://mirror.test/excel",
                                       transport=fake_gamedata.transport(httpx, {}, fail=True))
            assert broken.ensure()
            await broken._task
            assert broken.error[1] == "HTTPStatusError" and "下载失败" in broken.note() and "HTTPStatusError" in broken.status()
            assert not gamedata.GameData(Path(tmp) / "c.json", url="").ensure(), "地址清空就不下载"
            assert not list(Path(tmp).glob("gamedata-*")), "下载用的临时目录清理掉了"
    asyncio.run(run())


def test_wiki_char_card_gets_gamedata_after_background_download():
    import httpx
    from PIL import Image as PILImage

    async def run():
        tmp, store = make_store()
        with tmp:
            service, _ = make_service(store, gamedata_url="https://mirror.test/excel/")
            service.gamedata.transport = fake_gamedata.transport(httpx, fake_gamedata.tables())
            resource = {
                "versionInfo": {"seasonId": "act9autochess", "versionId": "V9_2"},
                "chars": [{"charId": "char_x", "name": "测试医疗", "shopLevel": 2, "traits": [
                    {"mergeLevel": 0, "evolvePhase": 1, "level": 40}, {"mergeLevel": 1, "evolvePhase": 2, "level": 30}]}],
            }
            service._resource_cache = (time.monotonic(), resource)
            text, first = await service._command(store_mod.Chat(9, 1, 77), "干员", ["测试医疗"])
            assert "正在后台下载" in text and first, "第一次先出不带数值的卡"
            await service.gamedata._task
            text, second = await service._command(store_mod.Chat(9, 1, 77), "干员", ["测试医疗"])
            assert text == "" and second

            def height(png):
                with PILImage.open(BytesIO(png)) as img:
                    return img.height

            assert height(second) > height(first) + 300, "补上卫戍效果、数值和天赋后卡片变长"
            report = (await service._command(store_mod.Chat(9, 5, role="admin"), "诊断", []))[0]
            assert "游戏数据：act9autochess V9_1/V9_2 · 1 名干员" in report, report
            await service.stop()
    asyncio.run(run())


def test_gamedata_fills_items_bonds_and_bands():
    t = fake_gamedata.tables()
    data = gamedata.extract(t["activity_table"], t["character_table"], t["battle_equip_table"])
    v = data["versions"]["V9_2"]
    item = v["items"]["chess_item_x_a"]
    assert item["name"] == "测试长剑" and set(item["ids"]) == {"chess_item_x_a", "chess_item_x_b", "trap_x"}
    assert gamedata.effect_blocks(item) == [("普通", ["攻击力+10%"]), ("精锐", ["攻击力+20%，卖掉时获得若干资金"])], \
        "对局里才定的数写成「若干」"
    assert gamedata.effect_blocks(v["bonds"]["bond_x"]) == [("", ["【迅捷】干员攻击速度提升", "在场3名【迅捷】干员：生命提升"])], \
        "门槛里嵌着富文本也能整段认出来"
    assert gamedata.effect_blocks(v["bands"]["band_x"]) == [("", ["被动效果：初始资金+3"])], "分队说明开头的【名字】去掉"
    same = {"levels": [{"golden": False, "effect": ["a"]}, {"golden": True, "effect": ["a"]}]}
    assert gamedata.effect_blocks(same) == [("", ["a"])] and gamedata.effect_blocks(None) == [], "两档一样只写一遍"

    gd = gamedata.GameData(Path("unused.json"), url="x")
    gd._data, gd._loaded = data, True
    want = {"seasonId": "act9autochess", "versionId": "V9_2"}
    assert gd.find("item", "trap_x", (), want)["name"] == "测试长剑", "森空岛用装置编号也能对上"
    assert gd.find("item", "item_1", ("测试长剑",), want) is not None, "编号对不上时按名字找"
    assert gd.find("band", "s1", ("可露希尔", "测试分队"), want) is not None
    assert gd.find("bond", "bond_x", (), want)["name"] == "迅捷"
    assert gd.find("item", "nope", ("没有这件",), want) is None


def test_wiki_items_bands_and_bonds_use_gamedata_only_without_skland_text():
    import httpx

    async def run():
        tmp, store = make_store()
        with tmp:
            service, _ = make_service(store, gamedata_url="https://mirror.test/excel/")
            service.gamedata.transport = fake_gamedata.transport(httpx, fake_gamedata.tables())
            service._resource_cache = (time.monotonic(), {
                "versionInfo": {"seasonId": "act9autochess", "versionId": "V9_2"}, "chars": [],
                "items": [{"itemId": "item_1", "name": "测试长剑"},
                          {"itemId": "item_2", "name": "带说明的装备", "desc": "森空岛给的说明"}],
                "strategies": [{"strategyId": "s1", "initiatorName": "可露希尔", "name": "测试分队"}],
                "bonds": [{"bondId": "bond_x", "name": "迅捷"}],
            })
            calls = []
            service._render = lambda kind, resource, *args, **kwargs: calls.append(kwargs) or b"png"
            chat = store_mod.Chat(9, 1, 77)
            text, image = await service._command(chat, "装备", ["测试长剑"])
            assert "装备的效果说明要用的游戏数据正在后台下载" in text and image and calls[-1]["effects"] == []
            await service.gamedata._task
            text, _ = await service._command(chat, "装备", ["测试长剑"])
            assert text == "" and calls[-1]["effects"] == [("普通", ["攻击力+10%"]), ("精锐", ["攻击力+20%，卖掉时获得若干资金"])]
            await service._command(chat, "分队", ["测试分队"])
            assert calls[-1]["effects"] == [("", ["被动效果：初始资金+3"])]
            await service._command(chat, "盟约", ["迅捷"])
            assert calls[-1]["effects"][0][1][1] == "在场3名【迅捷】干员：生命提升"
            await service._command(chat, "装备", ["带说明的装备"])
            assert calls[-1]["effects"] is None, "森空岛给了说明就不用游戏数据"
            await service.stop()
    asyncio.run(run())


def test_old_image_cache_and_old_season_deliveries_are_cleaned_daily():
    assets = importlib.import_module(f"{PKG}.assets")

    async def run():
        tmp, store = make_store()
        with tmp:
            service, _ = make_service(store)
            cache = store.path.parent / "assets"
            cache.mkdir()
            files = {name: cache / name for name in ("old", "used", "fresh", "tmpabc")}
            for path in files.values():
                path.write_bytes(b"x" * 100)
            ancient = time.time() - 40 * 86400
            for name in ("old", "used"):
                os.utime(files[name], (ancient, ancient))
            os.utime(files["tmpabc"], (time.time() - 2 * 86400,) * 2)
            assets.touch(files["used"])
            assert files["used"].stat().st_mtime > ancient + 86400, "出图用到时记一下"

            store.save(binding("u", 1, season="act3autochess"))
            store.archive("u", "act3autochess", [rec(1, NOW - 60)], NOW)
            for season in ("act1autochess", "act3autochess", "act4autochess"):
                store.record_delivery((9, "group:77", season, f"scene-{season}"), [], NOW)
            service._resource_cache = (time.monotonic(), {"versionInfo": {"seasonId": "act4autochess"}})
            assert await service.cleanup_once() == (2, 200, 1), "删掉很久没用的图、写一半的临时文件和旧赛季的播报记录"
            assert {path.name for path in cache.iterdir()} == {"used", "fresh"}
            assert not store.delivered((9, "group:77", "act1autochess", "scene-act1autochess"))
            assert store.delivered((9, "group:77", "act3autochess", "scene-act3autochess")), "存档里还有的赛季留着"
            assert store.delivered((9, "group:77", "act4autochess", "scene-act4autochess")), "当前赛季留着"
            assert await service.cleanup_once() is None, "一天只清一次"
            assert await service.cleanup_once(time.time() + 86400 + 5) == (0, 0, 0)
            report = (await service._command(store_mod.Chat(9, 5, role="admin"), "诊断", []))[0]
            assert "缓存清理：" in report and "0 条旧赛季播报记录" in report, report
    asyncio.run(run())


def test_season_resource_is_kept_on_disk_for_restarts_and_outages():
    season_resource = {"versionInfo": {"seasonId": "act3autochess", "versionId": "V3_1"},
                       "chars": [{"charId": "c1", "name": "测试近卫"}]}

    class CountingClient(FakeClient):
        def __init__(self, fail=False):
            super().__init__()
            self.resource_calls, self.fail = 0, fail

        async def get_garrison_resource(self, cred, uid, season_id="", version_id=""):
            self.resource_calls += 1
            if self.fail:
                raise skland.SklandAuthError("测试：凭证失效")
            return {**season_resource}

    def restart(fail=False):
        service, _ = make_service(store)
        service.client = CountingClient(fail)
        return service

    async def run():
        with tmp:
            store.save(binding("u", 1))
            b = store.get(store_mod.Chat(9, 1))
            first = restart()
            await first._resource(b)
            path = store.path.parent / "resource.json"
            assert path.exists() and first.client.resource_calls == 1
            saved = path.read_bytes()

            second = restart()
            assert (await second._resource(b))["chars"][0]["name"] == "测试近卫"
            assert second.client.resource_calls == 0, "重启后磁盘上那份够新，不用再问森空岛"

            old = time.time() - 3600
            os.utime(path, (old, old))
            third = restart(fail=True)
            assert (await third._any_resource(store_mod.Chat(9, 1, 77)))["chars"][0]["name"] == "测试近卫"
            assert third.client.resource_calls == 1, "旧了会去拉，拉不下来就用磁盘上的"
            _, image = await third._command(store_mod.Chat(9, 1, 77), "百科", ["测试近卫"])
            assert image, "凭证失效时百科照样能查"
            report = (await third._command(store_mod.Chat(9, 5, role="admin"), "诊断", []))[0]
            assert "用磁盘上存的 act3autochess" in report, report

            os.utime(path, (old, old))
            restart()._save_resource({**season_resource})
            assert path.read_bytes() == saved and path.stat().st_mtime > old + 60, "内容没变只更新修改时间"

            store.remove(store_mod.Chat(9, 1))
            assert (await restart()._any_resource(store_mod.Chat(9, 2, 77)))["chars"], "没人绑定了也能用存下的资源"
    tmp, store = make_store()
    asyncio.run(run())


def test_terminal_pages_cover_every_route_and_keep_emote_switch():
    from unittest.mock import patch

    from PIL import Image

    ui = importlib.import_module(f"{PKG}.terminal_ui")
    insight = importlib.import_module(f"{PKG}.insight_cards")
    wiki = importlib.import_module(f"{PKG}.wiki")
    resource = {
        "chars": [{"charId": "c", "name": "干员", "shopLevel": 4, "bonds": [{"bondId": "b"}]}],
        "bonds": [{"bondId": "b", "name": "盟约", "chars": [{"charId": "c"}]}],
        "strategies": [{"strategyId": "s", "name": "分队"}],
        "items": [{"itemId": "i", "name": "装备"}],
    }
    player = {"uid": "0", "nickname": "测试博士䶮" * 8}
    record = rec(8, NOW, squad=[{"charId": "c", "equips": ["i"]}] * 11,
                 bosses=[{"bossId": "future", "isKilled": False}], ms=True)
    record.update(bandId="s", bondInfo=[{"bondId": "b", "activate": True, "layer": 3}])
    assert renderer.duration_sec(record) == 1200
    records = [record, rec(7, NOW - 1300, ok=False)]
    rows, awards = analysis.weekly([("甲", 1, records), ("乙", 2, [])], NOW - 9000, NOW + 60)
    entries = [dict(player=player, summary=analysis.summary(records), week=2, value="50%")] * 5

    def check(data):
        with Image.open(BytesIO(data)) as image:
            assert image.width == 1200 and image.height > 328 and image.format == "PNG"
            image.verify()
            return image.height

    with tempfile.TemporaryDirectory() as tmp:
        c = insight.GarrisonCards(Path(tmp), None, resource, show_emote=False)
        with patch.object(ui.emote, "image", side_effect=AssertionError("关闭表情时不应读取表情")):
            check(c.render_stats_card(player, records))
            check(c.render_list_card(player, records))
            check(c.render_operator_card(player, records))
            check(c.render_help_card(service_mod.HELP_SECTIONS))
            check(c.render_rank_card(entries, "胜率"))
            check(c.render_compare_card(player, records, player, []))
            check(c.render_analysis_card(player, records, "本赛季"))
            check(c.render_lineup_card(player, analysis.lineups(records, c.core), "本赛季", 2))
            check(c.render_profile_card(player, records))
            for title in ("群日报", "群周报", "免打扰汇总"):
                check(c.render_weekly_card(rows, awards, {1: player}, NOW - 9000, NOW + 60, "本期", title))
            for entry in wiki.entries(resource):
                check(c.render_wiki_card(entry, effects=[("普通", ["测试效果" * 50])]))
            short = check(c.render_multi_match_card([(player, records[1])]))
            assert check(c.render_multi_match_card([(player, record), (player, records[1])])) > short
        c.show_emote = True
        plain = check(c.render_multi_match_card([(player, record)], quip="测试"))
        assert check(c.render_multi_match_card([(player, record)], quip="很长的点评" * 25)) > plain


def test_terminal_wiki_keeps_percentage_sequences_together():
    from PIL import Image

    insight = importlib.import_module(f"{PKG}.insight_cards")
    draw = renderer.Draw(Image.new("RGB", (1, 1)))
    face = renderer.font(25)
    values = "+20%/30%/40%"
    text = "攻击力、生命上限分别" + values
    lines = list(insight.GarrisonCards._paragraph(draw, text, face, 294))
    assert "".join(lines) == text and values in lines[-1]
    assert all(renderer.text_w(draw, line, face) <= 294 for line in lines)


def test_migrate_only_active_destinations_and_do_not_resurrect_them():
    import sqlite3
    from contextlib import closing

    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        with closing(sqlite3.connect(directory / "bindings.sqlite3")) as old, old:
            old.execute("""CREATE TABLE bindings (
                bot_id INTEGER, user_id INTEGER, cred TEXT NOT NULL, uid TEXT NOT NULL,
                nickname TEXT, channel TEXT, season TEXT, friend INTEGER, push INTEGER,
                push_group INTEGER, since INTEGER, revision INTEGER, last_push INTEGER,
                PRIMARY KEY (bot_id, user_id))""")
            old.executemany("INSERT INTO bindings VALUES (9, ?, 'test', 'u', '博士', '', 's', 0, ?, ?, 10, 22, ?)",
                            [(1, 1, 77, 31), (2, 1, None, 32), (3, 0, 88, 33)])
        store = astr_store.AstrStore(directory)
        store.touch_member(9, 88, 1)
        assert [(b.user_id, b.push_group, b.since, b.revision, b.last_push) for b in store.subscriptions()] == [
            (1, 77, 10, 22, 31), (2, None, 10, 22, 32)]
        assert not store.group_bindings(9, 88)[0].push
        for target in store.subscriptions():
            store.set_push(target.destination, False)
        assert not astr_store.AstrStore(directory).subscriptions()


def test_each_push_target_has_its_own_start_revision_and_last_delivery():
    from unittest.mock import patch

    tmp, store = make_store()
    with tmp:
        service, _ = make_service(store)
        store.save(binding())
        a, b, private = (store_mod.Chat(9, 1, group) for group in (77, 88, None))
        with patch.object(store_mod.time, "time", return_value=10):
            store.set_push(a, True)
        before = store.get(a)
        store.set_push(a, True)
        assert store.get(a) == before
        with patch.object(store_mod.time, "time", return_value=20):
            store.set_push(b, True)
        assert store.stats()["subscriptions"] == 3 and store.stats()["push"] == 1
        store.record_delivery((9, "group:77", "s", "a"), [before], 25)
        assert [store.get(t).last_push for t in (a, b, private)] == [25, 0, 0]
        store.set_push(a, False)
        assert not service._current(before) and store.get(b).push and store.get(private).push
        with patch.object(store_mod.time, "time", return_value=30):
            store.set_push(a, True)
        assert not service._current(before) and store.get(a).revision != before.revision
        store.record_delivery((9, "group:77", "s", "old"), [before], 40)
        assert store.get(a).last_push == 0
        store.set_season(store.get(store_mod.Chat(9, 1, 99)), "next")
        assert store.get(a).season == "act3autochess"
        store.set_season(store.get(b), "next", cutoff=24)
        assert [(store.get(t).season, store.get(t).since) for t in (a, b, private)] == [
            ("next", 30), ("next", 24), ("next", 24)]
        store.save(dataclasses.replace(binding(), bot_id=10))
        store.save(binding("200", user=2))
        store.remove(b)
        assert {t.destination.owner for t in store.subscriptions()} == {(10, 1), (9, 2)}


def test_push_block_and_send_failures_are_local_to_one_group():
    from unittest.mock import patch

    async def run():
        tmp, store = make_store()
        with tmp:
            service, _ = make_service(store)
            store.save(binding())
            a, b = store_mod.Chat(9, 1, 77), store_mod.Chat(9, 1, 88)
            store.set_push(a, True)
            store.set_push(b, True)
            store.set_disabled(9, 77, {"推送"})
            calls = []

            async def send(chat, text, image, mention=None):
                calls.append(chat.group_id)
                if chat == b and calls.count(88) == 1:
                    raise RuntimeError("mock")

            async def history(_):
                return {}, "act3autochess", [rec(1, NOW + 600)]

            service.send = send
            service._history = history
            with patch.object(service_mod.asyncio, "sleep"), patch.object(service, "_render", return_value=b"png"):
                await service.poll_once()
                assert calls == [None, 88], calls
                assert store.get(a).last_push == store.get(b).last_push == 0
                store.set_disabled(9, 77, set())
                await service.poll_once()
                assert calls == [None, 88, 88] and store.get(b).last_push > 0, calls
                await service.poll_once()
                assert calls == [None, 88, 88], calls
    asyncio.run(run())


if __name__ == "__main__":
    tests = [(name, fn) for name, fn in sorted(globals().items()) if name.startswith("test_") and inspect.isfunction(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"✓ {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"✗ {name}: {type(exc).__name__}: {exc}")
    print(f"{len(tests) - failed}/{len(tests)} 通过")
    sys.exit(1 if failed else 0)
