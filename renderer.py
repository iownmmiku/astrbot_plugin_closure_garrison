"""卫戍协议的资源、字体、赛季统计、战绩列表和组队战报。"""

import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont

from . import analysis, assets, emote
from .bonds import active_bonds, chess_grade, equipment_ids
from .render_support import validate_dimensions

# Keep the Chinese glyphs available in headless Linux containers as well as Windows.
FONT_PATH = Path(__file__).resolve().parent / "fonts" / "NotoSansSC.ttf"
GAME_TIMEZONE = timezone(timedelta(hours=8))

PANEL = (24, 26, 58)
DIVIDER = (51, 55, 94)
GOLD_HI = (255, 218, 66)
GREEN = (87, 245, 210)
RED = (255, 124, 162)
TEAL = (144, 147, 255)


# 随包字体是只含 GB2312 常用字、假名和符号的子集；charset.txt 列出它有的字。
# 遇到子集里没有的字（生僻字昵称、装备名），整段文字改用系统里的完整中文字体画。
CHARSET_PATH = FONT_PATH.with_name("charset.txt")
FALLBACK_FONTS = (
    ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"),
    (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    ),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"),
    (
        "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
    ),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    ("/usr/share/fonts/wqy-microhei/wqy-microhei.ttc", "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc"),
    ("/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/PingFang.ttc"),
)


@lru_cache(maxsize=1)
def supported_chars() -> frozenset[str]:
    try:
        return frozenset(CHARSET_PATH.read_text(encoding="utf-8")) | {" ", "\n"}
    except OSError:
        return frozenset()  # 没有清单就当完整字体用，不做回退


def _font_source():
    """Windows 上按路径加载时，FreeType 在字体对象活着期间一直映射着这个文件，AstrBot 更新插件、
    手动覆盖插件文件夹时就换不掉它（有的盘上连删都删不掉），所以先读进内存再交给 Pillow。
    别的系统照旧按路径加载：映射的文件能删能换，也不用每个字号各占一份内存。"""
    if sys.platform == "win32":
        return BytesIO(FONT_PATH.read_bytes())
    return str(FONT_PATH)


@lru_cache(maxsize=64)
def font(size, bold=False):
    try:
        face = ImageFont.truetype(_font_source(), size)
    except OSError as exc:
        raise OSError("无法加载卫戍中文字体，请检查安装包中的 fonts/NotoSansSC.ttf") from exc
    face.set_variation_by_axes([700 if bold else 400])
    face.weishu_size = (size, bold)  # 缺字时按它挑同字号的系统字体
    return face


@lru_cache(maxsize=64)
def fallback_font(size, bold=False):
    for regular, heavy in FALLBACK_FONTS:
        path = heavy if bold else regular
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return None


def release_fonts() -> None:
    """插件停止时丢掉缓存的字体，别让旧插件的字体对象一直留在 AstrBot 进程里。"""
    from .match_card import artwork, display

    font.cache_clear()
    fallback_font.cache_clear()
    display.cache_clear()
    artwork.cache_clear()


def pick_font(face, text):
    """text 里有子集没有的字时，换成同字号的系统字体；找不到系统字体就照旧（会显示方框）。"""
    chars = supported_chars()
    meta = getattr(face, "weishu_size", None)
    if not chars or meta is None or not text or set(str(text)) <= chars:
        return face
    return fallback_font(*meta) or face


class Draw(ImageDraw.ImageDraw):
    """量字和写字前先挑字体，缺字的文字自动换成系统字体。"""

    def text(self, xy, text, fill=None, font=None, *args, **kwargs):
        return super().text(xy, text, fill, pick_font(font, text) if font else font, *args, **kwargs)

    def textbbox(self, xy, text, font=None, *args, **kwargs):
        return super().textbbox(xy, text, pick_font(font, text) if font else font, *args, **kwargs)

    def textlength(self, text, font=None, *args, **kwargs):
        return super().textlength(text, pick_font(font, text) if font else font, *args, **kwargs)


def text_w(draw, text, f):
    box = draw.textbbox((0, 0), str(text), font=f)
    return box[2] - box[0]


def cut(draw, text, f, max_w):
    text = str(text)
    if text_w(draw, text, f) <= max_w:
        return text
    while text and text_w(draw, text + "…", f) > max_w:
        text = text[:-1]
    return text + "…"


def fmt_date(ts, fmt="%m-%d %H:%M"):
    try:
        v = int(str(ts))
        if v > 10**12:
            v //= 1000
        return datetime.fromtimestamp(v, GAME_TIMEZONE).strftime(fmt)
    except Exception:  # noqa: BLE001
        return "未知"


def duration_sec(record):
    if not record.get("gameStartTs") or not record.get("gameEndTs"):
        return 0
    return analysis.duration(record)


def fmt_dur(sec):
    m, s = divmod(max(0, int(sec)), 60)
    if m < 60:
        return f"{m}分{s:02d}秒"
    if m < 24 * 60:
        return f"{m // 60}时{m % 60}分"
    return f"{m // 1440}天{m % 1440 // 60}时"  # 中途离开、隔天才结算的局


def _circle(img, size):
    img = img.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _rounded(img, size, radius=8):
    img = img.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size, size), radius, fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _tint(img, color):
    solid = Image.new("RGBA", img.size, color + (255,))
    solid.putalpha(img.getchannel("A"))
    return solid


@lru_cache(maxsize=1)
def _boss_names():
    return json.loads(Path(__file__).with_name("boss_names.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=192)
def _decoded(path: str, mtime_ns: int):
    """解码过的缓存图在进程里共用；调用方只能读，不能原地改。"""
    with Image.open(path) as cached:
        validate_dimensions(cached)
        return cached.convert("RGBA")


def _png(image):
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _nice_step(raw):
    """坐标轴刻度取 1、2、5 乘 10 的幂。"""
    if raw <= 0:
        return 1
    magnitude = 10 ** (len(str(int(raw))) - 1)
    for factor in (1, 2, 5, 10):
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10 * magnitude


def _mix(color, amount, base=PANEL):
    return tuple(round(b + (c - b) * amount) for c, b in zip(color, base, strict=True))


def _day_color(day):
    if not day.games:
        return DIVIDER
    losses = day.games - day.wins
    base = GREEN if day.wins > losses else RED if losses > day.wins else TEAL
    level = 0.35 if day.games == 1 else 0.55 if day.games <= 3 else 0.75 if day.games <= 5 else 1.0
    return _mix(base, level)


class WeishuRenderer:
    def __init__(self, cache_dir: Path, client: httpx.Client, resource: dict, show_emote: bool = True):
        self.show_emote = show_emote
        self.cache_dir = cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.client = client
        self.download_deadline = time.monotonic() + 20
        self.images = {}
        self.boss_names = _boss_names()
        self.prefix = "/"  # 卡片上写的指令前缀，跟着 AstrBot 唤醒词（由 service 设置）
        self.set_resource(resource)

    # ---------- 资源映射 ----------
    def set_resource(self, resource: dict):
        self.resource = resource
        self.chars = {c.get("charId"): c for c in resource.get("chars") or []}
        self.items = {i.get("itemId"): i for i in resource.get("items") or []}
        self.strategies = {s.get("strategyId"): s for s in resource.get("strategies") or []}
        self.bonds = {b.get("bondId"): b for b in resource.get("bonds") or []}
        self.version = resource.get("versionInfo") or {}
        self.season_bg_url = self.season_logo_url = ""
        imgs = resource.get("image") or []
        if imgs:
            img = imgs[0]
            self.season_bg_url = img.get("backgroundPc") or img.get("backgroundMobile") or ""
            self.season_logo_url = img.get("logoPc") or img.get("logoMobile") or ""

    def season_label(self) -> str:
        v = self.version
        return f"{v.get('phaseName') or '序列'} · {v.get('versionId') or ''}".strip(" ·")

    def played_label(self, record) -> str:
        """单局卡上的版本：不是当前版本打的局写它自己的版本号（森空岛只给当前版本的阶段名）。"""
        played = str(record.get("versionId") or "")
        if played and played != self.version.get("versionId"):
            return played
        return self.season_label()

    def mode_label(self, record) -> str:
        return analysis.mode_label(record)

    def diff_label(self, record) -> str:
        return analysis.difficulty_label(record, self.version.get("seasonId") or "")

    def diff_detail(self, record) -> str:
        """单局上写的难度：单人模拟写确切的规程等级；难度分布这类统计用 diff_label 的档位。"""
        return analysis.difficulty_detail(record, self.version.get("seasonId") or "")

    def band_label(self, band_id) -> str:
        s = self.strategies.get(band_id) or {}
        init = s.get("initiatorName") or band_id or "未知分队"
        name = s.get("name") or ""
        return f"{init} · {name}" if name else init

    def bond_name(self, bond_id) -> str:
        return (self.bonds.get(bond_id) or {}).get("name") or str(bond_id)

    def is_success(self, record) -> bool:
        return bool(record.get("completeState"))

    def trophy_delta(self, record) -> int:
        try:
            return int(record.get("trophyAfter") or 0) - int(record.get("trophyBefore") or 0)
        except Exception:  # noqa: BLE001
            return 0

    def squad(self, record) -> list:
        return record.get("chessSquad") or []

    def squad_members(self, record) -> list:
        out = []
        for q in self.squad(record):
            info = q.get("chessInfo") or {}
            cid = info.get("charId") or q.get("charId") or ""
            char = self.chars.get(cid) or {}
            equips = []
            for item_id in equipment_ids(q):
                item = self.items.get(item_id) or {}
                equips.append((item.get("name") or item_id, item.get("iconUrl")))
            merge_level = chess_grade(q)
            traits = char.get("traits") or []
            trait = None
            for tr in traits:
                try:
                    if int((tr or {}).get("mergeLevel") or 0) == merge_level:
                        trait = tr
                        break
                except (TypeError, ValueError):
                    continue
            level = trait.get("level") if trait else info.get("charLevel")
            evolve = trait.get("evolvePhase") if trait else info.get("evolvePhase")
            try:
                tier = int(info.get("chessLevel") or char.get("shopLevel") or 0)
            except (TypeError, ValueError):
                tier = 0
            out.append(
                {
                    "char_id": cid,
                    "name": char.get("name") or info.get("charName") or "未知",
                    "level": level,
                    "evolve": evolve,
                    "tier": tier,
                    "merge_level": merge_level,
                    "equips": equips,
                }
            )
        return out

    def _asset(self, url):
        if not url or not url.startswith("https://"):
            return None
        if url in self.images:
            return self.images[url]
        path = assets.cache_file(self.cache_dir, url)
        image = None
        try:
            if path.exists():
                image = _decoded(str(path), path.stat().st_mtime_ns)
                assets.touch(path)
            elif time.monotonic() < self.download_deadline:
                # 兜底：预取漏掉的图在这里逐张下载
                with self.client.stream("GET", url) as response:
                    response.raise_for_status()
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > assets.MAX_BYTES:
                            raise ValueError("图片过大")
                image = assets.decode(bytes(body))
                assets.save(self.cache_dir, url, bytes(body))
        except (httpx.HTTPError, OSError, ValueError, Image.DecompressionBombError):
            pass
        self.images[url] = image
        return image

    def _bond_icon(self, bond_id, size, color=GOLD_HI):
        img = self._asset((self.bonds.get(bond_id) or {}).get("iconUrl"))
        if img is None:
            return None
        return _tint(_rounded(img, size, radius=int(size * 0.22)), color)

    def _band_icon(self, band_id, size):
        img = self._asset((self.strategies.get(band_id) or {}).get("iconUrl"))
        if img is None:
            return None
        return _rounded(img, size, radius=int(size * 0.22))

    def render_stats_card(self, player, records) -> bytes:
        from . import terminal_ui as ui

        info = analysis.summary(records)
        total = info["total"]
        mood = emote.for_rate(info["win_rate"], total)
        p = ui.Sheet(self, "赛季总览   /   OVERVIEW")
        p.header(
            "赛季统计",
            f"胜率  {info['win_rate']:.1%}     /     {info['wins']} 胜   {info['losses']} 负",
            mood,
            emote.line(mood, f"{player.get('uid')}:{total}:{info['last_end']}"),
        )
        p.identity(player, f"当前奖杯  {info['current_trophy']}     /     最高  {info['best_trophy']}")
        p.facts(
            [
                ("总场次", total),
                ("平均时长", f"{info['avg_duration'] / 60:.1f} 分"),
                ("平均击杀", f"{info['avg_kills']:.0f}"),
                ("领袖击杀", f"{info['boss_kills']} / {info['boss_total']}"),
            ]
        )
        streak = f"{info['streak']} 连{'胜' if info['streak_win'] else '败'}" if info["streak"] >= 2 else ""
        for i, (title, values) in enumerate(
            [("难度", map(self.diff_label, records)), ("模式", map(self.mode_label, records))]
        ):
            p.stripe(i, 55)
            p.t(62, 28, title, 22, ui.CYAN)
            p.t(
                153,
                28,
                "     ".join(f"{name}  {n} 局" for name, n in Counter(values).most_common(5)) or "暂无",
                22,
                w=990,
            )
        longest = info["max_duration"]
        p.section("奖杯走势", f"{info['lowest_trophy']} — {info['best_trophy']}     {streak}")
        self._trend(p, analysis.trophy_series(records))
        weeks = analysis.calendar(records, datetime.now(GAME_TIMEZONE).date(), weeks=20)
        p.section("对局日历", "最近 20 周")
        self._calendar(p, weeks, records)
        achs = analysis.achievements(records, self.boss_names)
        p.section("赛季成就", f"已获得  {sum(a.earned for a in achs)} / {len(achs)}")
        for j in range(0, len(achs), 4):
            p.row(110)
            for i, ach in enumerate(achs[j : j + 4]):
                x = 40 + i * 283
                color = ui.GOLD if ach.earned else ui.DIM
                p.rect(x, 0, 271, 100, ui.ALT if ach.earned else ui.PANEL)
                if ach.earned:
                    ui.glint(p.d, x + 29, 32, 16, color)
                else:
                    p.t(x + 29, 32, "?", 22, color, a="m")
                p.t(x + 55, 32, ach.name, 24, color, 208)
                p.t(x + 16, 72, (ach.detail if ach.earned else "") or ach.hint, 18, ui.DIM, 242)
        bands = Counter(r.get("bandId") for r in records)
        band_rows = []
        for key, n in bands.most_common(5):
            wins = sum(self.is_success(r) for r in records if r.get("bandId") == key)
            band_rows.append((key, n, f"{n} 局     胜率  {wins / n:.0%}"))
        layers = defaultdict(list)
        for r in records:
            for b in r.get("bondInfo") or ():
                if b.get("activate") and int(b.get("layer") or 0) > 0:
                    layers[b.get("bondId")].append(int(b["layer"]))
        bonds = sorted(((k, sum(v) / len(v), len(v)) for k, v in layers.items()), key=lambda v: -v[1])
        bond_rows = [(k, avg, f"{n} 局     平均  {avg:.0f} 层") for k, avg, n in bonds[:5]]
        for title, rows, icon, name, color, extra in [
            ("常用分队", band_rows, self._band_icon, self.band_label, ui.GOLD, "按出战场次"),
            ("常用盟约", bond_rows, self._bond_icon, self.bond_name, ui.CYAN, "按平均叠层"),
        ]:
            p.section(title, extra + "   /   TOP 5")
            if not rows:
                p.note("本赛季还没有相关记录")
            for i, (key, value, detail) in enumerate(rows):
                p.stripe(i, 62)
                p.blit(icon(key, 50), 53, 6, 50)
                p.t(124, 31, name(key), 23, w=348)
                p.rect(495, 25, 343, 12, ui.LINE)
                p.rect(495, 25, round(343 * value / rows[0][1]), 12, color)
                p.t(1136, 31, detail, 22, ui.WHITE, 287, "r")
        p.section("最近对局", f"最近 {min(6, total)} 局   /   共 {total} 局")
        self._record_table(p, records[:6])
        p.note(
            f"最长单局  {fmt_dur(longest)}       最高击杀  {info['max_kills']}       累计击杀  {info['total_kills']}"
        )
        return p.finish()

    def _trend(self, p, series):
        from . import terminal_ui as ui

        if len(series) < 2:
            p.note("对局还太少，画不出走势")
            return
        p.row(288, p.panel)
        values = [v for _, v in series]
        low, high = min(values), max(values)
        pad = max(10, (high - low) * 0.12)
        low, high = low - pad, high + pad

        def y(value):
            return 224 - round(183 * (value - low) / (high - low))

        step = _nice_step((high - low) / 4)
        tick = (int(low // step) + 1) * step
        while tick < high:
            p.rect(116, y(tick), 906, 1, ui.LINE)
            p.t(105, y(tick), int(tick), 18, p.dim, 82, "r")
            tick += step
        n = len(series)
        points = [(116 + round(i * 906 / (n - 1)), y(v)) for i, v in enumerate(values)]
        mask = Image.new("L", p.img.size, 0)
        ImageDraw.Draw(mask).polygon([(116, 224), *points, (1022, 224)], fill=86)
        p.img.paste(ui.gradient(1200, 288, "#00e6ff", ui.BLUE), (0, 0), mask)
        p.d.line(points, fill=ui.MINT, width=5, joint="curve")
        if n <= 40:
            for x, py in points:
                p.d.ellipse((x - 4, py - 4, x + 4, py + 4), ui.PANEL, ui.MINT, 2)
        peak = max(range(n), key=lambda i: (values[i], i))
        x, py = points[peak]
        ui.glint(p.d, x, py, 14, ui.GOLD)
        p.t(min(max(x, 184), 949), py - 28, f"最高  {values[peak]}", 21, ui.GOLD, 152, "m")
        p.t(1096, points[-1][1] - 14, "当前", 18, p.dim, 106, "m")
        p.t(1096, points[-1][1] + 16, values[-1], 28, p.accent, 108, "m", 900)
        for i in sorted({0, n // 2, n - 1}):
            p.t(points[i][0], 257, fmt_date(series[i][0], "%m-%d"), 19, p.dim, a="m")

    def _calendar(self, p, weeks, records):

        p.row(320, p.panel)
        for row, name in enumerate("一二三四五六日"):
            p.t(64, 64 + 36 * row, name, 18, p.dim, a="m")
        last = None
        run = best = days = most = 0
        for c, col in enumerate(weeks):
            x = 94 + c * 36
            if col[0].day.month != last:
                last = col[0].day.month
                p.t(x, 24, f"{last}月", 17, p.dim)
            for i, day in enumerate(col):
                run = run + 1 if day.games else 0
                best = max(run, best)
                days += bool(day.games)
                most = max(most, day.games)
                p.rect(x, 49 + i * 36, 30, 30, _day_color(day))
        weekday = Counter(analysis.local_time(r).weekday() for r in records)
        fav = "周" + "一二三四五六日"[weekday.most_common(1)[0][0]] if weekday else "—"
        for i, (name, value) in enumerate(
            [
                ("出战天数", f"{days} 天"),
                ("最长连打", f"{best} 天"),
                ("最爱周几", fav),
                ("最多一天", f"{most} 局"),
            ]
        ):
            p.t(850, 48 + 54 * i, name, 21, p.dim)
            p.t(1136, 48 + 54 * i, value, 26, p.text, 166, "r")
        for i, (name, color) in enumerate([("胜多", GREEN), ("持平", TEAL), ("败多", RED)]):
            p.rect(850 + i * 105, 268, 18, 18, color)
            p.t(876 + i * 105, 277, name, 19, p.dim)

    def _record_table(self, p, rows):
        from . import terminal_ui as ui

        p.heads(
            [
                (60, "序号"),
                (145, "时间"),
                (310, "模式 / 难度"),
                (540, "结果"),
                (675, "分队"),
                (922, "击杀"),
                (1005, "奖杯"),
                (1090, "用时"),
            ]
        )
        for i, r in enumerate(rows):
            p.stripe(i, 84)
            ok = self.is_success(r)
            delta = self.trophy_delta(r)
            color = ui.MINT if ok else ui.ROSE
            p.rect(40, 0, 5, 84, color)
            p.t(84, 42, f"{i + 1:02}", 26, p.dim, 62, "m")
            p.t(145, 27, fmt_date(r.get("gameEndTs"), "%m-%d"), 24, w=129)
            p.t(145, 59, fmt_date(r.get("gameEndTs"), "%H:%M"), 20, p.dim)
            p.t(310, 27, self.mode_label(r), 22, w=206)
            p.t(310, 59, self.diff_detail(r), 19, p.dim, 206)
            p.rect(525, 21, 83, 43, color)
            p.t(567, 42, "成功" if ok else "中断", 22, ui.NIGHT, a="m", bold=900)
            name = self.band_label(r.get("bandId")).split(" · ", 1)
            for j, part in enumerate(name):
                p.t(
                    646,
                    42 if len(name) == 1 else 26 + 32 * j,
                    part,
                    22 if not j else 19,
                    p.text if not j else p.dim,
                    254,
                )
            p.t(945, 42, r.get("killCnt") or 0, 23, w=78, a="m")
            p.t(1029, 42, f"{delta:+}", 24, ui.MINT if delta >= 0 else ui.ROSE, 82, "m", 900)
            sec = max(0, duration_sec(r))
            elapsed = fmt_dur(sec) if sec >= 86400 else f"{sec // 60:02}:{sec % 60:02}"
            p.t(1121, 42, elapsed, 19, p.text, 78, "m")
        if not rows:
            p.note("还没有对局记录")

    def render_list_card(self, player, records, limit=10) -> bytes:
        from . import terminal_ui as ui

        rows = records[:limit]
        passed = sum(map(self.is_success, rows))
        rate = passed / len(rows) if rows else 0
        mood = emote.for_rate(rate, len(rows))
        p = ui.Sheet(self, "对局回放   /   HISTORY", style="air")
        p.header(
            "最近战绩",
            f"最近 {len(rows)} 局     /     通过率  {rate:.0%}",
            mood,
            emote.line(mood, f"{player.get('uid')}:list:{len(records)}"),
        )
        p.identity(player, f"本赛季  {len(records)} 局")
        p.facts(
            [
                ("通过", passed),
                ("中断", len(rows) - passed),
                ("总击杀", sum(int(r.get("killCnt") or 0) for r in rows)),
                ("奖杯变化", f"{sum(map(self.trophy_delta, rows)):+}"),
            ]
        )
        self._record_table(p, rows)
        return p.finish()

    def render_match_card(self, player, record, highlights=(), quip="", losing_streak=0) -> bytes:
        from .match_styles import render_random

        return render_random(self, player, record, highlights, quip, losing_streak)

    def render_multi_match_card(self, players_records, highlights=None, quip="") -> bytes:
        from . import terminal_ui as ui

        first = players_records[0][1]
        size = len(players_records)
        wins = sum(self.is_success(r) for _, r in players_records)
        mood = emote.for_team(wins, size)
        title = "组队成功" if wins == size else "部分成功" if wins else "组队中断"
        p = ui.Sheet(self, f"{size} 人同局   /   CO-OP", style="air")
        p.header(
            title,
            f"{self.diff_detail(first)}     /     {self.mode_label(first)}     /     {fmt_date(first.get('gameEndTs'))}",
            mood,
            quip or emote.line(mood, first.get("sceneId") or first.get("gameEndTs")),
            played=first,
        )
        bosses = first.get("acBossInfo") or []
        p.facts(
            [
                ("通过人数", f"{wins} / {size}"),
                ("时长", fmt_dur(duration_sec(first))),
                ("领袖击杀", f"{sum(bool(b.get('isKilled')) for b in bosses)} / {len(bosses)}"),
                ("对局 ID", str(first.get("sceneId") or "-")[:14]),
            ]
        )
        for start in range(0, len(bosses), 2):
            p.row(112)
            for j, b in enumerate(bosses[start : start + 2]):
                x = 40 + j * 568
                name, hidden = analysis.boss_name(self.boss_names, b)
                ok = b.get("isKilled")
                p.rect(x, 0, 552, 100, "#252654" if ok else "#3e203d")
                if name != analysis.UNKNOWN_BOSS:
                    p.blit(ui.artwork(ui.MEDIA / "boss" / (name + ".png")), x, 0, 100)
                p.t(x + 119, 32, name, 24, w=420, bold=900)
                p.t(
                    x + 119,
                    73,
                    ("已击败" if ok else "未击败") + ("     /     隐藏领袖" if hidden else ""),
                    21,
                    ui.MINT if ok else ui.ROSE,
                )
        for i, ((player, r), marks) in enumerate(zip(players_records, highlights or [()] * size, strict=True)):
            ok = self.is_success(r)
            color = ui.MINT if ok else ui.ROSE
            p.section(
                f"P{i + 1:02}    " + ("模拟成功" if ok else "模拟中断"), self.band_label(r.get("bandId"))
            )
            p.row(108, p.panel)
            p.face(player, 47, 18, 72, color)
            p.t(139, 35, player.get("nickname") or "博士", 28, w=440, bold=900)
            p.t(139, 76, f"UID {player.get('uid', '')}   /   {player.get('channel', '官服')}", 20, p.dim, 441)
            p.t(
                1156,
                35,
                f"奖杯   {r.get('trophyBefore', '—')}  →  {r.get('trophyAfter', '—')}    {self.trophy_delta(r):+}",
                28,
                color,
                532,
                "r",
                900,
            )
            p.t(1156, 77, "   /   ".join(list(marks)[:3]), 20, ui.GOLD, 552, "r")
            p.facts(
                [
                    (s, r.get(key) or 0)
                    for s, key in [
                        ("击杀", "killCnt"),
                        ("同步", "syncCnt"),
                        ("金币", "coinCost"),
                        ("回合", "passRound"),
                    ]
                ]
                + [("用时", fmt_dur(duration_sec(r)))]
            )
            members = self.squad_members(r)
            for offset in range(0, len(members), 8):
                p.row(193)
                for j, m in enumerate(members[offset : offset + 8]):
                    lv = f"Lv.{m['level']}" if m.get("level") is not None else ""
                    merged = m["merge_level"] > 0
                    p.tile(
                        40 + j * 141,
                        0,
                        133,
                        m["char_id"],
                        m["name"],
                        lv + ("  精锐" if merged else ""),
                        color=ui.GOLD if merged else color,
                        h=105,
                    )
            bonds = active_bonds(r, self.bonds, self.chars, self.version)
            note = "   /   人数档按结算阵容估算" if any(b.roster_based for b in bonds) else ""
            p.row(57, p.panel)
            p.t(46, 28, f"阵容  {len(members)} 人     /     激活盟约  {len(bonds)} 个" + note, 21, p.dim, 1108)
            for offset in range(0, len(bonds), 3):
                p.row(64, p.panel)
                for j, b in enumerate(bonds[offset : offset + 3]):
                    x = 48 + j * 375
                    p.blit(self._bond_icon(b.id, 46), x, 7, 46)
                    p.t(x + 58, 30, b.label, 21, ui.GOLD, 298)
        return p.finish()
