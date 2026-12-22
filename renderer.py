"""卫戍协议卡片渲染：赛季统计卡 / 单局详情卡 / 组队战报 / 战绩列表卡。

资源与图标来自森空岛 garrison resource 接口：
- 赛季背景/LOGO（bbs.hycdn.cn）
- 盟约图标（白色单色，渲染时着色）
- 分队头像（干员立绘）
页眉右侧是可露希尔和游戏内的「卫戍专用」表情（emotes/），按战况换表情，旁边的气泡写结果和一句话。
素材由 service 渲染前用 assets.prefetch 并发下好，这里优先读缓存；缺图时才逐张下载兜底。
"""
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import analysis, assets, emote
from .bonds import active_bonds, equipment_ids
from .render_support import validate_dimensions, wrap_text

# Keep the Chinese glyphs available in headless Linux containers as well as Windows.
FONT_PATH = Path(__file__).resolve().parent / "fonts" / "NotoSansSC.ttf"
GAME_TIMEZONE = timezone(timedelta(hours=8))

# 卫戍协议官方视觉：深绿黑底 + 黄铜金，终端青呼应游戏内的卫戍专用表情
BG = (11, 14, 13)
HEADER = (8, 11, 10)
PANEL = (20, 26, 24)
PANEL2 = (26, 33, 30)
BORDER = (43, 54, 49)
BORDER_HI = (92, 82, 56)
DIVIDER = (32, 40, 36)
TEXT = (232, 236, 233)
DIM = (143, 160, 154)
GOLD = (201, 179, 126)
GOLD_HI = (230, 211, 163)
GREEN = (88, 199, 133)
RED = (226, 96, 90)
TEAL = (96, 190, 178)
TERMINAL = (120, 232, 196)  # 表情的荧光青



# 随包字体是只含 GB2312 常用字、假名和符号的子集；charset.txt 列出它有的字。
# 遇到子集里没有的字（生僻字昵称、装备名），整段文字改用系统里的完整中文字体画。
CHARSET_PATH = FONT_PATH.with_name("charset.txt")
FALLBACK_FONTS = (
    ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"),
    ("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc"),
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
    font.cache_clear()
    fallback_font.cache_clear()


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
    return analysis.duration(record)


def fmt_dur(sec):
    m, s = divmod(max(0, int(sec)), 60)
    if m < 60:
        return f"{m}分{s:02d}秒"
    if m < 24 * 60:
        return f"{m // 60}时{m % 60}分"
    return f"{m // 1440}天{m % 1440 // 60}时"  # 中途离开、隔天才结算的局


def _cover(img, w, h):
    scale = max(w / img.width, h / img.height)
    nw, nh = int(img.width * scale) + 1, int(img.height * scale) + 1
    img2 = img.resize((nw, nh), Image.LANCZOS)
    left = (nw - w) // 2
    top = (nh - h) // 2
    return img2.crop((left, top, left + w, top + h))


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
            # 卫戍的干员等级/精英化以「合成等级(mergeLevel)」对应的 traits 为准（官方卡片逻辑）
            try:
                merge_level = int(q.get("mergeLevel") or 0)
            except (TypeError, ValueError):
                merge_level = 0
            traits = char.get("traits") or []
            trait = None
            for tr in traits:
                try:
                    if int((tr or {}).get("mergeLevel") or 0) == merge_level:
                        trait = tr
                        break
                except (TypeError, ValueError):
                    continue
            if trait is None and char.get("isDiyChar") and not traits and merge_level in (0, 1):
                trait = {"evolvePhase": 2, "level": 1 if merge_level == 0 else 60}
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

    def _bond_layout(self, measure, record, max_width):
        bonds = active_bonds(record, self.bonds, self.chars, self.version)
        placements = []
        x = y = 0
        for bond in bonds:
            label = cut(measure, bond.label, font(17, True), max_width - 58)
            width = text_w(measure, label, font(17, True)) + 58
            if x and x + width > max_width:
                x = 0
                y += 48
            placements.append((x, y, width, bond.id, label))
            x += width + 10
        height = y + 42 if placements else 0
        summary = f"{len(bonds)} 个激活"
        if any(bond.roster_based for bond in bonds):
            summary += " · 人数档按结算阵容估算"
        return placements, height, summary

    def _draw_bond_chips(self, img, draw, origin, placements):
        for left, top, width, bond_id, label in placements:
            x, y = origin[0] + left, origin[1] + top
            draw.rounded_rectangle(
                (x, y, x + width, y + 42), 10, fill=PANEL2, outline=BORDER_HI, width=1
            )
            icon = self._bond_icon(bond_id, 28)
            if icon is not None:
                img.paste(icon, (x + 8, y + 7), icon)
            else:
                draw.ellipse((x + 10, y + 9, x + 34, y + 33), fill=BORDER)
            draw.text((x + 42, y + 9), label, font=font(17, True), fill=GOLD_HI)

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

    def _avatar(self, char_id, size):
        image = self._asset((self.chars.get(char_id) or {}).get("avatarUrl"))
        return _circle(image, size) if image is not None else None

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

    # ---------- 页眉 / 页脚 ----------
    def _header(self, img, draw, subtitle="", badge_text="", badge_color=GOLD, height=172,
                mood=None, quip=""):
        draw.rectangle((0, 0, img.width, height), fill=HEADER)
        bg = self._asset(self.season_bg_url)
        if bg is not None:
            img.paste(_cover(bg, img.width, height), (0, 0))
            overlay = Image.new("RGBA", (img.width, height), (5, 8, 7, 168))
            img.paste(overlay, (0, 0), overlay)
        lines = Image.new("RGBA", (img.width, height), (0, 0, 0, 0))
        line_draw = ImageDraw.Draw(lines)
        for ly in range(0, height, 4):
            line_draw.line((0, ly, img.width, ly), fill=TERMINAL + (10,))
        img.paste(lines, (0, 0), lines)
        draw.rectangle((0, 0, img.width, 3), fill=GOLD)
        logo = self._asset(self.season_logo_url)
        if logo is not None:
            lw = int(logo.width * 58 / logo.height)
            logo_s = logo.resize((lw, 58), Image.LANCZOS)
            img.paste(logo_s, (48, 40), logo_s)
        else:
            draw.text((48, 40), "卫戍协议 · 规程", font=font(40, True), fill=GOLD_HI)
        if subtitle:
            draw.text((50, 118), subtitle, font=font(16), fill=DIM)
        face = emote.image(mood) if (mood and self.show_emote) else None
        if face is not None:
            self._emote(img, draw, face, height, badge_text, badge_color, quip)
        elif badge_text:
            f = font(19, True)
            w = text_w(draw, badge_text, f) + 40
            draw.rounded_rectangle(
                (img.width - 48 - w, 56, img.width - 48, 106), 8,
                fill=(12, 16, 14), outline=badge_color, width=2,
            )
            draw.text((img.width - 48 - w + 20, 68), badge_text, font=f, fill=badge_color)

    def _emote(self, img, draw, face, height, title, color, text):
        """页眉右侧：「全能的」可露希尔在终端屏幕里，官方表情从屏幕左下角冒出来表态；
        再往左是气泡，写结果和一句话。"""
        host = emote.image("closure")
        if host is not None:
            hx, hy = img.width - 36 - host.width, (height - host.height) // 2 + 2
            img.paste(host, (hx, hy), host)
            size = 86
            fx, fy = hx - size // 2 + 6, height - size - 4
            anchor_x, anchor_y = fx - 6, fy + size // 2
        else:
            size = 124
            fx, fy = img.width - 48 - size, (height - size) // 2 + 4
            anchor_x, anchor_y = fx - 16, fy + size // 2
        art = face.resize((size, size), Image.LANCZOS) if face.width != size else face
        img.paste(art, (fx, fy), art)
        title_f, line_f = font(19, True), font(15)
        lines = wrap_text(draw, text, line_f, 300)[:2] if text else ()
        bubble_w = max([text_w(draw, title, title_f)] + [text_w(draw, x, line_f) for x in lines]) + 36
        bubble_h = 22 + (28 if title else 0) + 22 * len(lines) + (2 if lines else 0)
        right = anchor_x - 12
        top = max(16, min(anchor_y - bubble_h // 2, height - bubble_h - 12))
        left = right - bubble_w
        draw.rounded_rectangle((left, top, right, top + bubble_h), 12, fill=PANEL, outline=BORDER_HI, width=1)
        tail_y = min(max(anchor_y, top + 18), top + bubble_h - 18)
        draw.polygon([(right - 1, tail_y - 9), (right + 12, tail_y), (right - 1, tail_y + 9)], fill=PANEL)
        draw.line((right, tail_y - 9, right + 12, tail_y), fill=BORDER_HI, width=1)
        draw.line((right + 12, tail_y, right, tail_y + 9), fill=BORDER_HI, width=1)
        y = top + 11
        if title:
            draw.text((left + 18, y), title, font=title_f, fill=color)
            y += 30
        for row in lines:
            draw.text((left + 18, y), row, font=line_f, fill=TERMINAL)
            y += 22

    def _chips(self, img, draw, x, y, labels, max_x, color=GOLD_HI, fill=PANEL2, size=17):
        """一排圆角标签，放不下就换行，返回占用的高度。"""
        f = font(size, True)
        cx, cy = x, y
        for label in labels:
            w = text_w(draw, label, f) + 52
            if cx > x and cx + w > max_x:
                cx, cy = x, cy + 48
            draw.rounded_rectangle((cx, cy, cx + w, cy + 40), 20, fill=fill, outline=BORDER_HI, width=1)
            draw.text((cx + 16, cy + 9), "★", font=font(size - 2), fill=TEAL)
            draw.text((cx + 36, cy + 8), label, font=f, fill=color)
            cx += w + 10
        return (cy - y + 40) if labels else 0

    def _player_line(self, img, draw, y, player, extra="", width=None):
        width = width or img.width
        draw.rounded_rectangle((40, y, width - 40, y + 84), 12, fill=PANEL, outline=BORDER, width=1)
        draw.rectangle((40, y, 46, y + 84), fill=GOLD)
        avatar = self._asset(player.get("avatar_url"))
        p_av = _circle(avatar, 54) if avatar is not None else None
        if p_av is not None:
            img.paste(p_av, (62, y + 15), p_av)
            draw.ellipse((61, y + 14, 117, y + 70), outline=GOLD, width=2)
        else:
            av = Image.new("RGBA", (54, 54), (0, 0, 0, 0))
            d = Draw(av)
            d.ellipse((0, 0, 54, 54), fill=PANEL2, outline=GOLD, width=2)
            d.text((16, 8), (player.get("nickname") or "博")[:1], font=font(24, True), fill=GOLD_HI)
            img.paste(av, (62, y + 15), av)
        draw.text((134, y + 12), player.get("nickname") or "博士", font=font(25, True), fill=TEXT)
        draw.text(
            (136, y + 50),
            f"UID {player.get('uid', '')} · {player.get('channel', '官服')}"
            + (f" · {extra}" if extra else ""),
            font=font(16),
            fill=DIM,
        )

    def _section(self, draw, y, text, right=""):
        draw.rectangle((48, y + 8, 56, y + 26), fill=GOLD)
        draw.text((66, y), text, font=font(24, True), fill=TEXT)
        if right:
            draw.text(
                (66 + text_w(draw, text, font(24, True)) + 16, y + 8),
                right,
                font=font(16),
                fill=DIM,
            )

    def _footer(self, draw, img, y, source="森空岛 · 卫戍协议战绩接口"):
        draw.line((40, y, img.width - 40, y), fill=BORDER, width=1)
        brand = "可露希尔的卫戍终端"
        draw.text((48, y + 16), brand, font=font(15, True), fill=GOLD)
        draw.text(
            (48 + text_w(draw, brand, font(15, True)) + 14, y + 16),
            f"数据来源：{source}", font=font(15), fill=DIM,
        )
        draw.text(
            (img.width - 360, y + 16),
            f"生成于 {datetime.now(GAME_TIMEZONE).strftime('%Y-%m-%d %H:%M:%S')}",
            font=font(14),
            fill=DIM,
        )

    # ---------- 统计卡 ----------
    def render_stats_card(self, player, records) -> bytes:
        info = analysis.summary(records)
        total, success, fail = info["total"], info["wins"], info["losses"]
        win_rate = info["win_rate"] * 100
        band_cnt = Counter(r.get("bandId") for r in records)
        band_rows = []
        for bid, cnt in band_cnt.most_common(5):
            wins = sum(1 for r in records if r.get("bandId") == bid and self.is_success(r))
            band_rows.append((bid, self.band_label(bid), cnt, wins / cnt * 100 if cnt else 0))
        bond_layers = defaultdict(list)
        for r in records:
            for b in r.get("bondInfo") or []:
                if b.get("activate") and int(b.get("layer") or 0) > 0:
                    bond_layers[b.get("bondId")].append(int(b.get("layer") or 0))
        bond_rows = sorted(
            ((bid, self.bond_name(bid), sum(v) / len(v), len(v)) for bid, v in bond_layers.items()),
            key=lambda x: -x[2],
        )[:5]
        diff_cnt = Counter(self.diff_label(r) for r in records)
        mode_cnt = Counter(self.mode_label(r) for r in records)
        achs = analysis.achievements(records, self.boss_names)
        series = analysis.trophy_series(records)
        today = datetime.now(GAME_TIMEZONE).date()
        weeks = analysis.calendar(records, today, weeks=20)
        rows = records[:6]

        width = 1200
        band_h = 46 + max(1, len(band_rows)) * 52 + 18
        bond_h = 46 + max(1, len(bond_rows)) * 50 + 14
        table_h = 46 + (len(rows) + 1) * 50 + 12
        trend_h = 46 + 250 + 22
        calendar_h = 46 + 300 + 22
        ach_rows = (len(achs) + 3) // 4
        ach_h = 46 + ach_rows * 78 + 14
        height = 172 + 104 + 176 + 132 + trend_h + calendar_h + ach_h
        height += band_h + 22 + bond_h + 22 + table_h + 70
        img = Image.new("RGB", (width, height), BG)
        draw = Draw(img)
        mood = emote.for_rate(info["win_rate"], total)
        self._header(
            img, draw, f"STRONGHOLD PROTOCOL · {self.season_label()}",
            f"本赛季胜率 {win_rate:.0f}%", GOLD_HI, mood=mood,
            quip=emote.line(mood, f"{player.get('uid')}:{total}:{info['last_end']}"),
        )
        y = 172 + 18
        self._player_line(
            img, draw, y, player, f"当前奖杯 {info['current_trophy']} · 最高 {info['best_trophy']}", width
        )
        y += 104

        streak = f"{info['streak']} 连{'胜' if info['streak_win'] else '败'}" if info["streak"] >= 2 else ""
        stats = [
            ("总场次", str(total), streak or "协同 + 单人模拟", TEAL),
            ("成功 / 中断", f"{success} / {fail}", f"胜率 {win_rate:.1f}%", GREEN),
            ("平均时长", f"{info['avg_duration'] / 60:.1f} 分", f"最长 {info['max_duration'] / 60:.0f} 分", GOLD),
            ("平均击杀", f"{info['avg_kills']:.0f}", f"最高 {info['max_kills']}", RED),
        ]
        card_w = (width - 80 - 3 * 14) / 4
        for i, (label, value, sub, color) in enumerate(stats):
            x0 = 40 + i * (card_w + 14)
            draw.rounded_rectangle((x0, y, x0 + card_w, y + 156), 12, fill=PANEL, outline=BORDER, width=1)
            draw.rectangle((x0, y, x0 + card_w, y + 4), fill=color)
            draw.text((x0 + 20, y + 20), label, font=font(18), fill=DIM)
            draw.text((x0 + 20, y + 52), value, font=font(40, True), fill=GOLD_HI if color == GOLD else TEXT)
            draw.text((x0 + 20, y + 112), sub, font=font(16), fill=color)
        y += 176

        draw.rounded_rectangle((40, y, width - 40, y + 112), 12, fill=PANEL, outline=BORDER, width=1)
        draw.text((62, y + 14), "难度分布", font=font(15), fill=DIM)
        draw.text(
            (62, y + 40),
            cut(draw, " · ".join(f"{k} {v} 场" for k, v in diff_cnt.most_common(5)), font(17), 620),
            font=font(17),
            fill=TEXT,
        )
        draw.text((720, y + 14), "模式分布", font=font(15), fill=DIM)
        draw.text(
            (720, y + 40),
            cut(draw, " · ".join(f"{k} {v} 场" for k, v in mode_cnt.most_common()), font(17), 400),
            font=font(17),
            fill=TEXT,
        )
        draw.text(
            (62, y + 76),
            f"Boss 击杀累计 {info['boss_kills']} / {info['boss_total']} · 总击杀 {info['total_kills']}"
            f" · 奖杯区间 {info['lowest_trophy']} → {info['best_trophy']}",
            font=font(16),
            fill=DIM,
        )
        y += 132

        self._section(draw, y, "奖杯走势", f"{len(series)} 局")
        self._trend(img, draw, 40, y + 46, width - 80, 250, series)
        y += trend_h

        played_days = sum(1 for column in weeks for day in column if day.games)
        self._section(draw, y, "对局日历", f"最近 20 周 · 出战 {played_days} 天")
        self._calendar(draw, 40, y + 46, width - 80, 300, weeks, records)
        y += calendar_h

        self._section(draw, y, "成就", f"已获得 {sum(a.earned for a in achs)} / {len(achs)}")
        self._achievements(draw, 40, y + 46, width - 80, achs)
        y += ach_h

        self._section(draw, y, "常用分队", "TOP 5")
        y += 46
        max_cnt = max((c for _, _, c, _ in band_rows), default=1)
        for i, (bid, name, cnt, wr) in enumerate(band_rows):
            ry = y + i * 52
            draw.rounded_rectangle((40, ry, width - 40, ry + 46), 10, fill=PANEL, outline=BORDER, width=1)
            icon = self._band_icon(bid, 40)
            if icon is not None:
                img.paste(icon, (52, ry + 3), icon)
                tx = 104
            else:
                tx = 62
            draw.text((tx, ry + 11), cut(draw, name, font(19, True), 330), font=font(19, True), fill=TEXT)
            bar_w = int(340 * cnt / max_cnt) if max_cnt else 0
            draw.rectangle((tx + 360, ry + 18, tx + 360 + max(bar_w, 6), ry + 28), fill=GOLD)
            info_text = f"{cnt} 场 · 胜率 {wr:.0f}%"
            draw.text((width - 60 - text_w(draw, info_text, font(17)), ry + 12), info_text, font=font(17), fill=GOLD_HI)
        y += band_h - 46

        self._section(draw, y, "常用盟约", "平均叠层")
        y += 46
        max_layer = max((v for _, _, v, _ in bond_rows), default=1)
        if not bond_rows:
            draw.text((64, y + 10), "本赛季还没有激活过盟约", font=font(17), fill=DIM)
        for i, (bid, name, avg, cnt) in enumerate(bond_rows):
            ry = y + i * 50
            draw.rounded_rectangle((40, ry, width - 40, ry + 44), 10, fill=PANEL, outline=BORDER, width=1)
            icon = self._bond_icon(bid, 34)
            if icon is not None:
                img.paste(icon, (52, ry + 5), icon)
                tx = 100
            else:
                tx = 62
            draw.text((tx, ry + 10), cut(draw, name, font(19, True), 190), font=font(19, True), fill=TEXT)
            bar_w = int(540 * avg / max_layer) if max_layer else 0
            draw.rectangle((tx + 230, ry + 17, tx + 230 + max(bar_w, 6), ry + 27), fill=TEAL)
            info_text = f"层数 {avg:.0f} · {cnt} 局"
            draw.text((width - 60 - text_w(draw, info_text, font(17)), ry + 11), info_text, font=font(17), fill=GOLD_HI)
        y += bond_h - 46

        self._section(draw, y, "最近对局", f"最近 {len(rows)} 局 / 共 {total} 局")
        y += 46
        self._record_table(draw, y, width, rows, 50)
        self._footer(draw, img, height - 62)
        return _png(img)

    def _record_table(self, draw, y, width, rows, row_h):
        draw.rounded_rectangle(
            (40, y, width - 40, y + (len(rows) + 1) * row_h + 8), 12, fill=PANEL, outline=BORDER, width=1
        )
        heads = ["时间", "模式", "难度", "结果", "分队", "击杀", "奖杯", "时长"]
        xs = [58, 175, 290, 450, 570, 770, 870, 965]
        for i, h in enumerate(heads):
            draw.text((xs[i], y + 14 + (row_h - 50) // 2), h, font=font(16, True), fill=DIM)
        for i, r in enumerate(rows):
            ry = y + row_h * (i + 1)
            draw.line((58, ry - 4, width - 58, ry - 4), fill=DIVIDER, width=1)
            ok = self.is_success(r)
            delta = self.trophy_delta(r)
            vals = [
                fmt_date(r.get("gameEndTs")),
                self.mode_label(r),
                self.diff_detail(r),
                "成功" if ok else "中断",
                self.band_label(r.get("bandId")),
                str(r.get("killCnt") or 0),
                ("+" if delta >= 0 else "") + str(delta),
                fmt_dur(duration_sec(r)),
            ]
            for j, v in enumerate(vals):
                color = TEXT
                if j == 3:
                    color = GREEN if ok else RED
                elif j == 6:
                    color = GREEN if delta >= 0 else RED
                elif j == 0:
                    color = DIM
                draw.text(
                    (xs[j], ry + 8 + (row_h - 50) // 2),
                    cut(draw, v, font(16), 190 if j == 4 else 120),
                    font=font(16),
                    fill=color,
                )

    def _trend(self, img, draw, x, y, w, h, series):
        """奖杯折线：横轴按对局先后等距排列，标出最高点和当前值。"""
        draw.rounded_rectangle((x, y, x + w, y + h), 12, fill=PANEL, outline=BORDER, width=1)
        if len(series) < 2:
            draw.text((x + 24, y + h // 2 - 12), "对局还太少，画不出走势", font=font(17), fill=DIM)
            return
        left, right, top, bottom = x + 78, x + w - 40, y + 40, y + h - 44
        values = [v for _, v in series]
        low, high = min(values), max(values)
        pad = max(10, (high - low) * 0.12)
        low, high = low - pad, high + pad
        step = _nice_step((high - low) / 4)
        tick = (int(low // step) + 1) * step
        while tick < high:
            ty = bottom - (tick - low) / (high - low) * (bottom - top)
            draw.line((left, ty, right, ty), fill=DIVIDER, width=1)
            label = str(int(tick))
            draw.text((left - 12 - text_w(draw, label, font(14)), ty - 10), label, font=font(14), fill=DIM)
            tick += step
        n = len(series)
        points = [
            (left + i * (right - left) / (n - 1), bottom - (v - low) / (high - low) * (bottom - top))
            for i, (_, v) in enumerate(series)
        ]
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).polygon([(left, bottom), *points, (right, bottom)], fill=TEAL + (46,))
        img.paste(layer, (0, 0), layer)
        draw.line(points, fill=TEAL, width=3, joint="curve")
        if n <= 40:
            for px, py in points:
                draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=PANEL, outline=TEAL, width=2)
        peak = max(range(n), key=lambda i: (values[i], i))
        px, py = points[peak]
        draw.ellipse((px - 7, py - 7, px + 7, py + 7), fill=GOLD)
        label = f"最高 {values[peak]}"
        label_w = text_w(draw, label, font(15, True))
        lx = min(max(px - label_w / 2, left), right - label_w)
        draw.text((lx, py - 30), label, font=font(15, True), fill=GOLD_HI)
        if peak != n - 1:
            px, py = points[-1]
            draw.ellipse((px - 6, py - 6, px + 6, py + 6), fill=PANEL, outline=GOLD, width=3)
            label = f"当前 {values[-1]}"
            # 折线从左下方上来就把字放在点的左上，从左上方下来就放左下，避开线
            rising = points[-2][1] > py
            draw.text(
                (px - text_w(draw, label, font(14)) - 12, py - 30 if rising else py + 10),
                label, font=font(14), fill=DIM,
            )
        for i in sorted({0, n // 2, n - 1}):
            label = fmt_date(series[i][0], "%m-%d")
            lx = points[i][0] - text_w(draw, label, font(14)) / 2
            draw.text((min(max(lx, left - 20), right - 30), bottom + 12), label, font=font(14), fill=DIM)

    def _calendar(self, draw, x, y, w, h, weeks, records):
        """按天的出战格子：颜色深浅是场次，绿是胜多、红是败多、铜色是胜负持平。"""
        draw.rounded_rectangle((x, y, x + w, y + h), 12, fill=PANEL, outline=BORDER, width=1)
        cell, gap = 30, 6
        gx, gy = x + 64, y + 50
        for row, name in ((0, "一"), (2, "三"), (4, "五"), (6, "日")):
            draw.text((x + 30, gy + row * (cell + gap) + 4), name, font=font(14), fill=DIM)
        last_month = None
        for c, column in enumerate(weeks):
            cx = gx + c * (cell + gap)
            month = column[0].day.month
            if month != last_month:
                draw.text((cx, y + 18), f"{month}月", font=font(14), fill=DIM)
                last_month = month
            for r, day in enumerate(column):
                cy = gy + r * (cell + gap)
                draw.rounded_rectangle((cx, cy, cx + cell, cy + cell), 6, fill=_day_color(day))
        days = [day for column in weeks for day in column if day.games]
        best_run = run = 0
        for column in weeks:
            for day in column:
                run = run + 1 if day.games else 0
                best_run = max(best_run, run)
        weekday = Counter(analysis.local_time(r).weekday() for r in records)
        names = "一二三四五六日"
        info_x = gx + len(weeks) * (cell + gap) + 36
        facts = [
            ("出战天数", f"{len(days)} 天"),
            ("最长连打", f"{best_run} 天"),
            ("最爱周几", f"周{names[weekday.most_common(1)[0][0]]}" if weekday else "—"),
            ("最多一天", f"{max((d.games for d in days), default=0)} 局"),
        ]
        for i, (label, value) in enumerate(facts):
            fy = y + 26 + i * 52
            draw.text((info_x, fy), label, font=font(14), fill=DIM)
            draw.text((info_x, fy + 20), value, font=font(19, True), fill=TEXT)
        lx, ly = info_x, y + h - 42
        for label, color in (("胜多", _mix(GREEN, 0.8)), ("持平", _mix(TEAL, 0.8)), ("败多", _mix(RED, 0.8))):
            draw.rounded_rectangle((lx, ly, lx + 18, ly + 18), 4, fill=color)
            draw.text((lx + 24, ly - 1), label, font=font(14), fill=DIM)
            lx += 74

    def _achievements(self, draw, x, y, w, achs):
        per_row, gap = 4, 12
        tile_w = (w - gap * (per_row - 1)) / per_row
        for i, ach in enumerate(achs):
            tx = x + (i % per_row) * (tile_w + gap)
            ty = y + (i // per_row) * 78
            draw.rounded_rectangle(
                (tx, ty, tx + tile_w, ty + 66), 12,
                fill=PANEL2 if ach.earned else PANEL, outline=BORDER_HI if ach.earned else BORDER, width=1,
            )
            cx, cy = tx + 33, ty + 33
            if ach.earned:
                draw.ellipse((cx - 19, cy - 19, cx + 19, cy + 19), fill=GOLD)
                draw.text((cx, cy), "★", font=font(20, True), fill=BG, anchor="mm")
            else:
                draw.ellipse((cx - 19, cy - 19, cx + 19, cy + 19), outline=BORDER_HI, width=2)
                draw.text((cx, cy), "?", font=font(18, True), fill=BORDER_HI, anchor="mm")
            draw.text((tx + 62, ty + 10), ach.name, font=font(17, True), fill=GOLD_HI if ach.earned else DIM)
            sub = ach.detail if (ach.earned and ach.detail) else ach.hint
            draw.text((tx + 62, ty + 37), cut(draw, sub, font(13), tile_w - 74), font=font(13), fill=DIM)

    # ---------- 单局详情卡 ----------
    def render_match_card(self, player, record, highlights=(), quip="", losing_streak=0) -> bytes:
        members = self.squad_members(record)
        bosses = record.get("acBossInfo") or []
        events = record.get("events") or []
        ok = self.is_success(record)
        delta = self.trophy_delta(record)
        equipment_font = font(14)
        equipment_line_height = 18
        equipment_width = 86
        icon_size = 58
        equipment_label_top = icon_size + 3
        measure = Draw(Image.new("RGB", (1, 1)))
        equipment_layouts = []
        for member in members:
            tiles = []
            layout_height = 0
            slot_count = 2
            if member["char_id"] == "char_618_acrbot":  # “暴躁铁皮”
                is_elite = member["merge_level"] > 0 or member["level"] == 60
                slot_count = 6 if is_elite or len(member["equips"]) > 4 else 4
            items = member["equips"][:slot_count]
            items += [("", None)] * (slot_count - len(items))
            for start in range(0, len(items), 2):
                row = items[start : start + 2]
                labels = [
                    wrap_text(measure, name, equipment_font, equipment_width - 2) if name else ()
                    for name, _ in row
                ]
                for column, ((_, url), lines) in enumerate(zip(row, labels, strict=True)):
                    tiles.append((column * equipment_width, layout_height, url, lines))
                layout_height += equipment_label_top + max(map(len, labels)) * equipment_line_height + 5
            equipment_layouts.append((tiles, layout_height))
        row_offsets = []
        squad_height = 0
        for i in range(0, len(members), 5):
            row_offsets.append(squad_height)
            row_height = max(height for _, height in equipment_layouts[i : i + 5])
            squad_height += max(150, 104 + row_height)
        if not members:
            squad_height = 64
        width = 1200
        bond_chips, bond_height, bond_summary = self._bond_layout(measure, record, width - 80)
        bond_height = max(bond_height, 42)
        height = 172 + 100 + 22 + 2 * 104 + 22
        if highlights:
            height += 44 + 40 + 22
        height += 44 + squad_height + 10
        height += 44 + bond_height + 20
        if bosses:
            height += 44 + 20 + 40 * min(len(bosses), 10)
        if events:
            height += 44 + 28 * min(len(events), 8)
        height += 80
        img = Image.new("RGB", (width, height), BG)
        draw = Draw(img)
        record_broken = any(("新" in h or "首" in h or "突破" in h) for h in highlights)
        mood = emote.for_match(ok, losing_streak, delta, record_broken)
        self._header(
            img,
            draw,
            f"{fmt_date(record.get('gameEndTs'), '%Y-%m-%d %H:%M')} · {self.played_label(record)}",
            "模拟成功" if ok else "模拟中断",
            GREEN if ok else RED,
            mood=mood,
            quip=quip or emote.line(mood, f"{player.get('uid')}:{record.get('id') or record.get('gameEndTs')}"),
        )
        y = 172 + 14
        self._player_line(img, draw, y, player)
        y += 100

        info = [
            ("难度", self.diff_detail(record), GOLD_HI),
            ("模式", self.mode_label(record), TEXT),
            ("分队", self.band_label(record.get("bandId")), TEXT),
            ("奖杯变化", f"{record.get('trophyBefore')} → {record.get('trophyAfter')}（{'+' if delta >= 0 else ''}{delta}）", GOLD if delta >= 0 else RED),
            ("击杀", str(record.get("killCnt") or 0), TEXT),
            ("同步次数", str(record.get("syncCnt") or 0), TEXT),
            ("金币消耗", str(record.get("coinCost") or 0), TEXT),
            ("回合", str(record.get("passRound") or 0), TEXT),
            ("时长", fmt_dur(duration_sec(record)), TEXT),
            ("Boss 击杀", f"{sum(1 for b in bosses if b.get('isKilled'))} / {len(bosses)}", TEXT),
        ]
        cell_w = (width - 80 - 4 * 14) / 5
        for i, (k, v, color) in enumerate(info):
            col = i % 5
            row = i // 5
            x0 = int(40 + col * (cell_w + 14))
            y0 = int(y + row * 104)
            draw.rounded_rectangle((x0, y0, x0 + cell_w, y0 + 92), 12, fill=PANEL, outline=BORDER, width=1)
            draw.rectangle((x0, y0, x0 + 3, y0 + 92), fill=GOLD if row == 0 else BORDER_HI)
            draw.text((x0 + 16, y0 + 12), k, font=font(14), fill=DIM)
            if k == "分队":
                band_icon = self._band_icon(record.get("bandId"), 26)
                vx = x0 + 16
                if band_icon is not None:
                    img.paste(band_icon, (x0 + 14, y0 + 36), band_icon)
                    vx = x0 + 48
                s = self.strategies.get(record.get("bandId")) or {}
                init = s.get("initiatorName") or v
                name = s.get("name") or ""
                draw.text((vx, y0 + 32), cut(draw, init, font(15, True), cell_w - (vx - x0) - 16), font=font(15, True), fill=color)
                if name:
                    draw.text((vx, y0 + 58), cut(draw, name, font(13), cell_w - (vx - x0) - 16), font=font(13), fill=DIM)
            else:
                draw.text((x0 + 16, y0 + 40), cut(draw, v, font(18, True), cell_w - 28), font=font(18, True), fill=color)
        y += 2 * 104 + 22

        if highlights:
            self._section(draw, y, "本局高光")
            self._chips(img, draw, 40, y + 44, list(highlights)[:3], width - 40)
            y += 44 + 40 + 22

        self._section(draw, y, "本局阵容", f"{len(members)} 名干员")
        y += 44
        draw.rounded_rectangle((40, y, width - 40, y + squad_height + 6), 12, fill=PANEL, outline=BORDER, width=1)
        if not members:
            draw.text((64, y + 24), "这局没有记录到阵容数据", font=font(17), fill=DIM)
        for i, m in enumerate(members):
            col = i % 5
            row = i // 5
            cx = 62 + col * 224
            cy = y + 16 + row_offsets[row]
            av = self._avatar(m["char_id"], 70)
            if av is not None:
                img.paste(av, (cx, cy), av)
                draw.ellipse((cx, cy, cx + 70, cy + 70), outline=GOLD, width=2)
            else:
                draw.ellipse((cx, cy, cx + 70, cy + 70), fill=PANEL2, outline=GOLD, width=2)
                draw.text((cx + 22, cy + 18), m["name"][:1], font=font(26, True), fill=GOLD_HI)
            ev = m.get("evolve")
            ev_txt = ""
            if ev is not None:
                try:
                    ev_txt = ["精0", "精1", "精2"][min(2, max(0, int(ev)))]
                except (TypeError, ValueError):
                    ev_txt = ""
            draw.text((cx + 84, cy + 2), cut(draw, m["name"], font(18, True), 124), font=font(18, True), fill=TEXT)
            lv = f"Lv{m['level']}" if m.get("level") is not None else ""
            extra = ""
            if int(m.get("merge_level") or 0) >= 1:
                extra = " · 合体"
            elif ev_txt:
                extra = f" · {ev_txt}"
            draw.text((cx + 84, cy + 28), cut(draw, lv + extra, font(13), 138), font=font(13), fill=GOLD_HI)
            tier = int(m.get("tier") or 0)
            if tier > 0:
                stars = "★" * min(6, tier)
                draw.text((cx + 84, cy + 46), stars, font=font(12), fill=GOLD)
            for left, top, url, lines in equipment_layouts[i][0]:
                center_x = cx + left + equipment_width // 2
                tile_y = cy + 78 + top
                icon_x = center_x - icon_size // 2
                draw.rounded_rectangle(
                    (icon_x, tile_y, icon_x + icon_size, tile_y + icon_size),
                    radius=6,
                    fill=PANEL2,
                    outline=BORDER,
                )
                icon = self._asset(url)
                if icon is not None:
                    icon = ImageOps.contain(icon, (icon_size - 6, icon_size - 6), Image.Resampling.LANCZOS)
                    icon_pos = (center_x - icon.width // 2, tile_y + (icon_size - icon.height) // 2)
                    img.paste(icon, icon_pos, icon)
                elif not lines:
                    middle_y = tile_y + icon_size // 2
                    draw.line((center_x - 5, middle_y, center_x + 5, middle_y), fill=BORDER)
                label_y = tile_y + equipment_label_top
                for line_index, line in enumerate(lines):
                    draw.text(
                        (center_x, label_y + line_index * equipment_line_height),
                        line,
                        anchor="mt",
                        font=equipment_font,
                        fill=TEAL,
                    )
        y += squad_height + 10

        self._section(draw, y, "本局盟约", bond_summary)
        y += 44
        if bond_chips:
            self._draw_bond_chips(img, draw, (40, y), bond_chips)
        else:
            draw.text((64, y), "本局没有激活的盟约（对局中断或盟约未成形时常见）", font=font(17), fill=DIM)
        y += bond_height + 20

        if bosses:
            self._section(draw, y, "Boss 击杀明细", f"{sum(1 for b in bosses if b.get('isKilled'))} / {len(bosses)}")
            y += 44
            draw.rounded_rectangle((40, y, width - 40, y + 20 + 40 * min(len(bosses), 10)), 12, fill=PANEL, outline=BORDER, width=1)
            for i, b in enumerate(bosses[:10]):
                ry = y + 14 + i * 40
                bname, hidden = analysis.boss_name(self.boss_names, b)
                draw.text((64, ry), cut(draw, bname, font(17, True), 300), font=font(17, True), fill=TEXT)
                color = GREEN if b.get("isKilled") else RED
                draw.text((400, ry), "已击杀" if b.get("isKilled") else "未击杀", font=font(17, True), fill=color)
                if hidden:
                    draw.text((520, ry), "隐藏 Boss", font=font(15), fill=DIM)
            y += 20 + 40 * min(len(bosses), 10) + 16

        if events:
            self._section(draw, y, "对局事件")
            y += 44
            for ev in events[:8]:
                draw.text((64, y), cut(draw, str(ev), font(15), width - 120), font=font(15), fill=DIM)
                y += 28
            y += 8

        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 同局多人组队战报 ----------
    def render_multi_match_card(self, players_records, highlights=None, quip="") -> bytes:
        records = [record for _, record in players_records]
        width = 1400
        meta_h = 96
        measure = Draw(Image.new("RGB", (1, 1)))
        bond_layouts = [self._bond_layout(measure, record, width - 128) for record in records]
        panel_heights = [max(330, 302 + height) for _, height, _ in bond_layouts]
        first_rec = records[0]
        killed_names = []
        for b in first_rec.get("acBossInfo") or []:
            if b.get("isKilled"):
                killed_names.append(analysis.boss_name(self.boss_names, b)[0])
        boss_strip_h = 40 if killed_names else 0
        height = 172 + 18 + meta_h + boss_strip_h + sum(panel_heights) + 76
        img = Image.new("RGB", (width, height), BG)
        draw = Draw(img)
        ok_all = all(self.is_success(r) for r in records)
        ok_any = any(self.is_success(r) for r in records)
        badge = "组队成功" if ok_all else ("组队中断" if not ok_any else "部分成功")
        badge_color = GREEN if ok_all else (RED if not ok_any else GOLD)
        first = records[0]
        mood = emote.for_team(sum(self.is_success(r) for r in records), len(records))
        self._header(
            img,
            draw,
            f"{fmt_date(first.get('gameEndTs'), '%Y-%m-%d %H:%M')} · {self.played_label(first)} · {len(records)} 人同局",
            badge,
            badge_color,
            mood=mood,
            quip=quip or emote.line(mood, first.get("sceneId") or first.get("gameEndTs")),
        )
        highlights = highlights or [()] * len(records)

        y = 172 + 18
        # 公共信息条
        draw.rounded_rectangle((40, y, width - 40, y + meta_h - 16), 12, fill=PANEL, outline=BORDER, width=1)
        draw.rectangle((40, y, 46, y + meta_h - 16), fill=GOLD)
        boss_killed = sum(1 for b in first.get("acBossInfo") or [] if b.get("isKilled"))
        boss_total = len(first.get("acBossInfo") or [])
        meta = [
            ("难度", self.diff_detail(first)),
            ("模式", self.mode_label(first)),
            ("时长", fmt_dur(duration_sec(first))),
            ("Boss 击杀", f"{boss_killed} / {boss_total}"),
            ("对局ID", str(first.get("sceneId") or "-")[:14]),
        ]
        cx = 64
        for label, value in meta:
            draw.text((cx, y + 14), label, font=font(14), fill=DIM)
            draw.text((cx, y + 40), cut(draw, value, font(19, True), 150), font=font(19, True), fill=TEXT)
            cx += 186
        y += meta_h
        if killed_names:
            draw.rounded_rectangle((40, y, width - 40, y + 34), 10, fill=PANEL2, outline=BORDER_HI, width=1)
            draw.text(
                (64, y + 7),
                cut(draw, "击杀 Boss：" + "、".join(killed_names), font(16), width - 160),
                font=font(16),
                fill=GOLD_HI,
            )
            y += boss_strip_h

        # 每人一块
        for (player, record), (bond_chips, _, summary), panel_h, marks in zip(
            players_records, bond_layouts, panel_heights, highlights, strict=True
        ):
            top = y
            y += panel_h
            ok = self.is_success(record)
            delta = self.trophy_delta(record)
            draw.rounded_rectangle((40, top, width - 40, top + panel_h - 16), 14, fill=PANEL, outline=BORDER, width=1)
            draw.rectangle((40, top, 46, top + panel_h - 16), fill=GREEN if ok else RED)
            # 头像
            avatar = self._asset(player.get("avatar_url"))
            p_av = _circle(avatar, 76) if avatar is not None else None
            px, py = 64, top + 18
            if p_av is not None:
                img.paste(p_av, (px, py), p_av)
                draw.ellipse((px - 1, py - 1, px + 77, py + 77), outline=GOLD, width=2)
            else:
                draw.ellipse((px, py, px + 76, py + 76), fill=PANEL2, outline=GOLD, width=2)
                draw.text((px + 24, py + 18), (player.get("nickname") or "博")[:1], font=font(30, True), fill=GOLD_HI)
            draw.text((px + 92, py + 2), cut(draw, player.get("nickname") or "博士", font(24, True), 300), font=font(24, True), fill=TEXT)
            draw.text((px + 94, py + 34), f"UID {player.get('uid', '')} · {player.get('channel', '官服')}", font=font(15), fill=DIM)
            draw.text((px + 94, py + 56), cut(draw, self.band_label(record.get("bandId")), font(17), 330), font=font(17), fill=GOLD_HI)
            # 结果和奖杯
            draw.text((px + 470, py + 2), "模拟成功" if ok else "模拟中断", font=font(22, True), fill=GREEN if ok else RED)
            draw.text(
                (px + 470, py + 36),
                f"奖杯 {record.get('trophyBefore')} → {record.get('trophyAfter')}（{'+' if delta >= 0 else ''}{delta}）",
                font=font(17),
                fill=GOLD if delta >= 0 else RED,
            )
            # 数据
            stats = [
                ("击杀", str(record.get("killCnt") or 0)),
                ("同步", str(record.get("syncCnt") or 0)),
                ("金币", str(record.get("coinCost") or 0)),
                ("回合", str(record.get("passRound") or 0)),
                ("时长", fmt_dur(duration_sec(record))),
            ]
            sx = px + 470
            sy = py + 76
            for label, value in stats:
                draw.text((sx, sy), label, font=font(13), fill=DIM)
                draw.text((sx, sy + 20), value, font=font(17, True), fill=TEXT)
                sx += 120
            # 这个人的本局高光，靠右
            hx = width - 64
            for mark in reversed(list(marks)[:3]):
                f = font(15, True)
                w = text_w(draw, mark, f) + 40
                hx -= w
                draw.rounded_rectangle((hx, py + 2, hx + w, py + 34), 16, fill=PANEL2, outline=BORDER_HI, width=1)
                draw.text((hx + 12, py + 8), "★", font=font(13), fill=TEAL)
                draw.text((hx + 28, py + 7), mark, font=f, fill=GOLD_HI)
                hx -= 8

            # 阵容（紧凑头像行）
            members = self.squad_members(record)
            mx, my = 64, top + 146
            draw.text((mx, top + 118), f"阵容 {len(members)}", font=font(14), fill=DIM)
            for i, m in enumerate(members[:10]):
                cell = mx + i * 128
                avi = self._avatar(m["char_id"], 48)
                if avi is not None:
                    img.paste(avi, (cell, my), avi)
                    draw.ellipse((cell, my, cell + 48, my + 48), outline=GOLD, width=1)
                else:
                    draw.ellipse((cell, my, cell + 48, my + 48), fill=PANEL2, outline=GOLD, width=1)
                draw.text((cell, my + 54), cut(draw, m["name"], font(12), 100), font=font(12), fill=TEXT)
                lv = f"Lv{m['level']}" if m.get("level") is not None else ""
                if int(m.get("merge_level") or 0) >= 1:
                    lv += " 合体"
                draw.text((cell, my + 70), lv, font=font(11), fill=GOLD_HI)

            # 盟约
            bx, by = 64, top + 244
            draw.text((bx, by), f"盟约 · {summary}", font=font(14), fill=DIM)
            self._draw_bond_chips(img, draw, (bx, by + 26), bond_chips)

        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 战绩列表卡 ----------
    def render_list_card(self, player, records, limit=10) -> bytes:
        rows = records[:limit]
        passed = sum(1 for r in rows if self.is_success(r))
        failed = len(rows) - passed
        pass_rate = passed / len(rows) * 100 if rows else 0
        width = 1200
        height = 172 + 100 + 76 + 40 + (len(rows) + 1) * 54 + 70
        img = Image.new("RGB", (width, height), BG)
        draw = Draw(img)
        mood = emote.for_rate(passed / len(rows) if rows else 0, len(rows))
        self._header(
            img,
            draw,
            f"共 {len(records)} 局 · 显示最近 {len(rows)} 局 · {self.season_label()}",
            f"最近通过率 {pass_rate:.0f}%",
            GOLD_HI,
            mood=mood,
            quip=emote.line(mood, f"{player.get('uid')}:list:{len(records)}"),
        )
        y = 172 + 14
        self._player_line(img, draw, y, player)
        y += 100
        # 通过次数汇总
        draw.rounded_rectangle((40, y, width - 40, y + 62), 12, fill=PANEL, outline=BORDER, width=1)
        draw.rectangle((40, y, 46, y + 62), fill=GOLD)
        draw.text((64, y + 10), f"最近 {len(rows)} 局", font=font(16), fill=DIM)
        draw.text((64, y + 32), f"通过 {passed} 次", font=font(22, True), fill=GREEN)
        draw.text((220, y + 34), f"失败 {failed} 次", font=font(18), fill=RED)
        draw.text((360, y + 34), f"通过率 {pass_rate:.0f}%", font=font(18), fill=GOLD_HI)
        draw.text(
            (560, y + 34),
            f"总击杀 {sum(int(r.get('killCnt') or 0) for r in rows)}",
            font=font(18),
            fill=DIM,
        )
        y += 76
        draw.rounded_rectangle((40, y, width - 40, y + (len(rows) + 1) * 54 + 8), 12, fill=PANEL, outline=BORDER, width=1)
        heads = ["时间", "模式", "难度", "结果", "分队", "击杀", "奖杯", "时长"]
        xs = [58, 175, 290, 450, 570, 770, 870, 965]
        for i, h in enumerate(heads):
            draw.text((xs[i], y + 16), h, font=font(16, True), fill=DIM)
        for i, r in enumerate(rows):
            ry = y + 54 * (i + 1)
            draw.line((58, ry - 4, width - 58, ry - 4), fill=DIVIDER, width=1)
            ok = self.is_success(r)
            delta = self.trophy_delta(r)
            vals = [
                fmt_date(r.get("gameEndTs")),
                self.mode_label(r),
                self.diff_detail(r),
                "成功" if ok else "中断",
                self.band_label(r.get("bandId")),
                str(r.get("killCnt") or 0),
                ("+" if delta >= 0 else "") + str(delta),
                fmt_dur(duration_sec(r)),
            ]
            for j, v in enumerate(vals):
                color = TEXT
                if j == 3:
                    color = GREEN if ok else RED
                elif j == 6:
                    color = GREEN if delta >= 0 else RED
                elif j == 0:
                    color = DIM
                draw.text((xs[j], ry + 10), cut(draw, v, font(16), 190 if j == 4 else 120), font=font(16), fill=color)
        self._footer(draw, img, height - 62)
        return _png(img)
