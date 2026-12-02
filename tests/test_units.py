"""边界情况的单元测试：时间戳格式、空数据、赛季切换与清理、周边界、高光门槛、轮询分档、
点评开销控制、报错分类、缺字回退。不依赖 AstrBot，不联网。

    <装了 Pillow / httpx / qrcode 的 python> -B tests/test_units.py
    （也能用 pytest 跑）
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import sys
import tempfile
import time
from datetime import datetime, timedelta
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
    settings = settings_mod.AppSettings.from_config({"poll_interval_seconds": 300, **config})
    sent = []

    async def send(chat, text, image):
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
