"""可露希尔单局战报。沿用正式战绩口径，排版阶段只读本地素材。"""

from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageFont, ImageOps

from . import analysis, assets, emote
from . import renderer as r
from .bonds import active_bonds
from .render_support import validate_dimensions, wrap_text

MEDIA = Path(__file__).with_name("terminal")
WHITE = "#f7f9ff"
NIGHT = "#0b0c23"
BLUE = "#3c47f7"
CYAN = "#36fafa"
PINK = "#ff399f"
GOLD = "#ffda42"


@lru_cache(maxsize=16)
def artwork(path):
    with Image.open(path) as source:
        validate_dimensions(source)
        return source.convert("RGBA")


@lru_cache(maxsize=12)
def display(size):
    face = ImageFont.truetype(r._font_source(), size)
    face.set_variation_by_axes([900])
    face.weishu_size = (size, True)
    return face


def label(draw, x, y, text, size, color, width=0, align="l", weight=700):
    """按墨迹中心对齐，长名称先缩字号，空间不足时明确用省略号。"""
    text = str(text)
    face = display(size) if weight == 900 else r.font(size, weight >= 600)
    if width and (length := r.text_w(draw, text, face)) > width:
        size = max(min(size, 18), int(size * width / length))
        face = r.font(size, weight >= 600)
        text = r.cut(draw, text, face, width)
    left, top, right, bottom = draw.textbbox((0, 0), text, font=face)
    dx = {"l": left, "m": (left + right) / 2, "r": right}[align]
    draw.text((round(x - dx), round(y - (top + bottom) / 2)), text, font=face, fill=color)


def paste(canvas, image, x, y, w, h, tint=None):
    if image is None:
        return
    scaled = ImageOps.contain(image, (int(w), int(h)), Image.Resampling.LANCZOS)
    xy = (int(x + (w - scaled.width) / 2), int(y + (h - scaled.height) / 2))
    canvas.paste(tint or scaled, xy + (xy[0] + scaled.width, xy[1] + scaled.height), scaled.getchannel("A"))


def gradient(width, height, first, last, horizontal=False):
    ramp = Image.linear_gradient("L")
    if horizontal:
        ramp = ramp.transpose(Image.Transpose.ROTATE_90)
    return ImageOps.colorize(ramp, first, last).resize((width, height))


def glint(draw, x, y, radius, color):
    a, b = radius, max(2, radius // 6)
    draw.polygon(
        [
            (x + a, y - b),
            (x + b, y + b),
            (x + b, y + a),
            (x - b, y + b),
            (x - a, y + b),
            (x - b, y - b),
            (x - b, y - a),
            (x + b, y - b),
        ],
        color,
    )


def badge(text, color, ink, size=40, width=224, height=76):
    sticker = Image.new("RGBA", (width + 10, height + 10))
    d = r.Draw(sticker)
    d.rectangle((7, 7, width + 6, height + 6), NIGHT)
    d.rectangle((0, 0, width, height), color, WHITE, 4)
    label(d, width / 2, height / 2 - 2, text, size, ink, width - 24, "m", 900)
    return sticker.rotate(8, Image.Resampling.BICUBIC, expand=True)


def bands(total, maximum):
    """平分最后两行，避免六个盟约挤成五加一。"""
    rows = (total + maximum - 1) // maximum
    start = 0
    for remaining in range(rows, 0, -1):
        count = (total - start + remaining - 1) // remaining
        yield range(start, start + count)
        start += count


def level(member):
    fields = []
    if member["level"] is not None:
        fields.append(f"Lv.{member['level']}")
    if member["merge_level"] > 0:
        fields.append("精锐")
    elif str(member["evolve"]) in ("0", "1", "2"):
        fields.append(f"精{member['evolve']}")
    return "  ".join(fields)


class Terminal:
    background, ink, secondary = NIGHT, WHITE, "#b1b7df"
    accent, rule, positive, negative = CYAN, "#33385e", CYAN, "#ff729d"

    def __init__(self, renderer, player, record, highlights=(), quip="", losing_streak=0):
        self.source, self.player, self.record = renderer, player, record
        self.members = renderer.squad_members(record)
        self.pacts = active_bonds(record, renderer.bonds, renderer.chars, renderer.version)
        self.bosses = record.get("acBossInfo") or []
        self.events = record.get("events") or []
        self.won = renderer.is_success(record)
        self.outcome = "模拟成功" if self.won else "模拟中断"
        self.change = renderer.trophy_delta(record)
        self.before, self.score = (record.get(k) for k in ("trophyBefore", "trophyAfter"))
        self.gain = f"{self.change:+}" if self.before is not None and self.score is not None else ""
        self.score_label = "奖杯新高" if f"奖杯新高 {self.score}" in highlights else "奖杯"
        self.streak = next((m for m in highlights if m.endswith(("连胜", "连败"))), "")
        self.notes = [m for m in highlights if m != self.streak and m != f"奖杯新高 {self.score}"]
        self.mode = renderer.diff_detail(record) + "   /   " + renderer.mode_label(record)
        self.date = r.fmt_date(record.get("gameEndTs"), "%Y.%m.%d  %H:%M")
        self.count = f"{sum(bool(b.get('isKilled')) for b in self.bosses)} / {len(self.bosses)}"
        seconds = max(0, r.duration_sec(record))
        self.stats = [
            ("击杀", record.get("killCnt") or 0),
            ("回合", record.get("passRound") or 0),
            ("同步", record.get("syncCnt") or 0),
            ("金币消耗", record.get("coinCost") or 0),
            ("用时", r.fmt_dur(seconds) if seconds >= 86400 else f"{seconds // 60:02}:{seconds % 60:02}"),
        ]
        self.band = renderer.band_label(record.get("bandId"))
        self.nick = player.get("nickname") or "博士"
        self.uid = f"UID {player.get('uid', '')}   /   {player.get('channel', '官服')}"
        broken = any(any(w in h for w in ("新", "首", "突破")) for h in highlights)
        self.mood = emote.for_match(self.won, losing_streak, self.change, broken)
        seed = f"{player.get('uid')}:{record.get('id') or record.get('gameEndTs')}"
        self.quip = (quip or emote.line(self.mood, seed)) if renderer.show_emote else ""
        self.pact_note = "人数档按结算阵容估算" if any(b.roster_based for b in self.pacts) else ""

    def canvas(self, height):
        if height * 1200 > 40_000_000:
            raise ValueError("单局卡尺寸超限")
        self.img = Image.new("RGB", (1200, height), self.background)
        self.d = r.Draw(self.img)

    def t(self, x, y, text, size, color=None, width=0, align="l", weight=700):
        label(self.d, x, y, text, size, color or self.ink, width, align, weight)

    def art(self, name):
        return artwork(MEDIA / name)

    def cached(self, url):
        if url and assets.cache_file(self.source.cache_dir, url).is_file():
            return self.source._asset(url)
        return None

    def blit(self, image, x, y, w, h, tint=None):
        paste(self.img, image, x, y, w, h, tint)

    def boss(self, row):
        name, hidden = analysis.boss_name(self.source.boss_names, row)
        # 只用插件自带的名称索引，不从对局读取文件路径。
        icon = self.art(f"boss/{name}.png") if name != analysis.UNKNOWN_BOSS else None
        return name, hidden, icon, bool(row.get("isKilled"))

    def portrait(self, member):
        char = self.source.chars.get(member["char_id"]) or {}
        return self.cached(char.get("halfBodyUrl"))

    def pact_icon(self, pact):
        return self.cached((self.source.bonds.get(pact.id) or {}).get("iconUrl"))

    def header(self):
        d = self.d
        self.img.paste(gradient(1200, 445, "#161461", "#4344f6", True))
        for i in range(0, 1200, 8):
            for j in range(52, 438, 8):
                if i + j > 860:
                    d.rectangle((i, j, i + 2, j + 2), "#6261fd")
        for i in range(3):
            x, y = 578 + i * 36, 97 + i * 29
            d.rectangle((x, y, x + 506, 408), "#101045", "#9e9dff", 2)
            d.rectangle((x + 2, y + 2, x + 504, y + 32), BLUE)
            self.t(x + 14, y + 17, "CLOSURE", 16)
            d.rectangle((x + 475, y + 6, x + 496, y + 26), PINK if i == 1 else CYAN)
        for i in range(-6, 10):
            d.line((841 + 44 * i, 303, 840 + 110 * i, 444), "#433ea2", 2)
        for j in (303, 315, 335, 368, 417):
            d.line((407, j, 1200, j), "#433ea2", 2)
        d.polygon([(0, 60), (569, 60), (452, 446), (0, 446)], "#13134b")
        d.polygon([(0, 342), (575, 342), (535, 446), (0, 446)], "#1b1b67")
        # 精一立绘的脸部中心在原始 1440 边长的 (782, 342)。
        if self.source.show_emote:
            self.blit(self.art("art1.png").crop((295, 164, 1200, 675)), 505, 24, 745, 421)
        d.rectangle((0, 0, 1200, 58), "#2933bf")
        d.line((0, 58, 1200, 58), "#8790ff", 2)
        self.blit(self.cached(self.source.season_logo_url), 39, 8, 229, 42, WHITE)
        self.t(303, 29, self.source.played_label(self.record), 21, WHITE, 290)
        self.t(1003, 29, self.date, 23, WHITE, 324, "r")
        for i, color in enumerate(("#191e89", PINK, CYAN)):
            x = 1037 + 42 * i
            d.rectangle((x, 12, x + 35, 46), color)
            if i == 2:
                d.line((x + 8, 20, x + 27, 39), NIGHT, 3)
                d.line((x + 8, 39, x + 27, 20), NIGHT, 3)
            elif i == 1:
                d.rectangle((x + 8, 20, x + 26, 38), outline=NIGHT, width=3)
            else:
                d.line((x + 7, 37, x + 27, 37), WHITE, 3)
        self.t(46, 109, self.mode, 28, CYAN, 513)
        for dx, dy, color in ((6, 7, PINK), (-4, -3, CYAN), (0, 0, WHITE)):
            self.t(46 + dx, 211 + dy, self.outcome, 115, color, 524, weight=900)
        self.t(49, 311, self.score_label, 26, GOLD)
        self.t(46, 385, self.score if self.score is not None else "—", 102, GOLD, 270, weight=900)
        self.t(349, 377, self.gain, 55, CYAN if self.change >= 0 else "#ff9eba", 156, weight=900)
        if self.before is not None:
            self.t(351, 421, f"结算前  {self.before}", 20, "#d3cbff", 190)
        glint(d, 551, 197, 38, CYAN)
        glint(d, 1140, 123, 33, PINK)
        glint(d, 1104, 157, 15, WHITE)
        if self.streak:
            tag = badge(self.streak, GOLD if self.won else PINK, NIGHT, 46, 252, 77)
            self.img.paste(tag, (904, 317), tag)
        d.rectangle((0, 441, 1200, 445), CYAN)
        return 446

    def identity(self, y):
        self.d.rectangle((0, y, 1200, y + 94), "#171939")
        self.blit(self.cached(self.player.get("avatar_url")), 41, y + 12, 70, 70)
        self.t(131, y + 31, self.nick, 30, width=470)
        self.t(131, y + 68, self.uid, 19, self.secondary, 470)
        strategy = self.source.strategies.get(self.record.get("bandId")) or {}
        self.blit(self.cached(strategy.get("iconUrl")), 667, y + 10, 74, 74)
        self.t(754, y + 31, "分队", 20, self.secondary)
        self.t(754, y + 66, self.band, 27, self.ink, 407)
        return y + 94

    def strip(self, y):
        for i, (name, value) in enumerate(self.stats):
            x = 152 + i * 224
            if i:
                self.d.line((x - 112, y + 21, x - 112, y + 97), self.rule, 2)
            self.t(x, y + 42, value, 47, self.ink, 201, "m", 900)
            self.t(x, y + 91, name, 22, self.secondary, align="m")
        self.d.line((40, y + 119, 1160, y + 119), self.rule, 2)
        return y + 119

    def heading(self, y, name, detail):
        self.d.polygon([(42, y + 20), (66, y + 20), (55, y + 52), (31, y + 52)], BLUE)
        self.d.polygon([(57, y + 20), (68, y + 20), (57, y + 52), (46, y + 52)], self.accent)
        self.t(84, y + 35, name, 31, self.ink, 361, weight=900)
        self.t(1159, y + 36, detail, 21, self.secondary, 670, "r")
        return y + 71

    def pact_row(self, y):
        y = self.heading(y, f"激活盟约   {len(self.pacts):02}", self.pact_note)
        if not self.pacts:
            return y
        for row in bands(len(self.pacts), 6):
            for i, index in enumerate(row):
                b = self.pacts[index]
                cx = int(40 + 1120 * (i + 0.5) / len(row))
                color = CYAN if b.tier < 2 else GOLD
                fill = "#222ca4" if b.tier < 2 else "#7d3b14"
                for radius, bg, edge in [(47, NIGHT, BLUE if b.tier < 2 else "#ff8e29"), (41, fill, color)]:
                    self.d.ellipse((cx - radius, y + 48 - radius, cx + radius, y + 48 + radius), bg, edge, 3)
                self.blit(self.pact_icon(b), cx - 33, y + 15, 66, 66, color)
                name, _, detail = b.label.partition(" · ")
                w = 1120 // len(row) - 9
                self.t(cx, y + 121, name, 28, color, w, "m")
                self.t(cx, y + 157, detail, 22, self.ink, w, "m")
            y += 188
        return y

    def tile(self, m, x, y, width, height):
        panel = gradient(width, height, "#464dd4", "#12142e")
        d = r.Draw(panel)
        d.polygon([(0, 0), (width, 0), (0, height)], "#252b82")
        d.line((width - 45, 0, 0, height - 35), "#727bff", 2)
        photo = self.portrait(m)
        w = min(width, 215)
        paste(panel, photo, (width - w) // 2 - 8, -64, w, w * 2)
        fade = Image.linear_gradient("L").resize((width, 83))
        panel.paste("#0b0c2c", (0, height - 106, width, height - 23), fade)
        panel.paste("#0b0c2c", (0, height - 23, width, height))
        self.img.paste(panel, (x, y))
        d = self.d
        d.rectangle((x, y, x + width, y + height), outline="#5c64dc", width=2)
        d.rectangle((x, y, x + 71, y + 32), "#1e2156")
        self.t(x + 10, y + 16, f"★ {m['tier']}" if m["tier"] else "—", 20, GOLD, 57)
        for i, (_, url) in enumerate(m["equips"]):
            a, b = x + width - 58 - 53 * (i // 3), y + 8 + 52 * (i % 3)
            d.rectangle((a, b, a + 48, b + 48), NIGHT, WHITE)
            self.blit(self.cached(url), a + 1, b + 1, 46, 46)
        self.t(x + 13, y + height - 56, m["name"], 29, WHITE, width - 26, weight=900)
        self.t(x + 14, y + height - 21, level(m), 21, CYAN, width - 28)

    def squad(self, y):
        y = self.heading(y, "结算阵容", f"{len(self.members)} 名干员")
        for row in bands(len(self.members), 4):
            start = (1200 - len(row) * 282 + 10) // 2
            for i, index in enumerate(row):
                self.tile(self.members[index], start + i * 282, y, 272, 229)
            y += 240
        if not self.members:
            self.t(40, y + 20, "本局未记录干员", 23, self.secondary)
            y += 50
        return self.equipment(y)

    def equipment(self, y):
        rows = [
            (m["name"], m["equips"][i : i + 2]) for m in self.members for i in range(0, len(m["equips"]), 2)
        ]
        for i, (name, items) in enumerate(rows):
            x, top = 40 + i % 2 * 569, y + (i // 2) * 46
            self.t(x, top + 18, name, 21, self.accent, 142)
            for j, (item, url) in enumerate(items):
                self.blit(self.cached(url), x + 145 + 195 * j, top, 37, 37)
                self.t(x + 188 + 195 * j, top + 18, item, 20, self.ink, 148)
        return y + 46 * ((len(rows) + 1) // 2) + 5

    def enemies(self, y):
        if not self.bosses:
            return y
        y = self.heading(y, "领袖战", "已击杀   " + self.count)
        for i, b in enumerate(self.bosses):
            x, sy = 40 + i % 2 * 570, y + i // 2 * 124
            name, hidden, icon, killed = self.boss(b)
            self.blit(icon, x, sy, 110, 110)
            self.t(x + 128, sy + 32, name, 30, self.ink, 406)
            self.t(
                x + 128,
                sy + 82,
                "已击杀" if killed else "未击杀",
                25,
                self.positive if killed else self.negative,
            )
            if hidden:
                self.d.rectangle((x + 238, sy + 63, x + 365, sy + 101), self.negative)
                self.t(x + 301, sy + 81, "隐藏领袖", 21, self.background, 122, "m")
        return y + ((len(self.bosses) + 1) // 2) * 124

    def note_rows(self, y):
        if self.notes:
            self.t(43, y + 24, "   /   ".join(map(str, self.notes)), 23, self.accent, 1114)
            y += 49
        for event in self.events[:8]:
            self.t(43, y + 19, str(event), 21, self.secondary, 1114)
            y += 38
        return y

    def comment(self, y):
        if not self.quip:
            return y
        self.d.rectangle((39, y + 10, 1161, y + 151), "#1b1d51", "#525df8", 2)
        self.blit(emote.image("closure_banner"), 44, y + 15, 315, 130)
        self.t(378, y + 43, "可露希尔", 22, CYAN)
        for i, line in enumerate(wrap_text(self.d, self.quip, r.font(25, True), 628)[:2]):
            self.t(378, y + 82 + 35 * i, line, 25, WHITE, 628)
        self.blit(emote.image(self.mood), 1029, y + 24, 113, 113)
        return y + 160

    def footer(self, y):
        self.d.line((40, y + 10, 1160, y + 10), self.rule, 2)
        self.t(40, y + 43, "可露希尔的卫戍终端", 19, self.secondary)
        self.t(1160, y + 43, "战绩  /  森空岛       美术  /  鹰角网络", 18, self.secondary, align="r")
        return y + 77

    def render(self):
        height = (
            1590
            + 38 * min(len(self.events), 8)
            + 245 * ((len(self.members) + 3) // 4)
            + 188 * ((len(self.pacts) + 5) // 6)
            + 124 * ((len(self.bosses) + 1) // 2)
            + 42 * sum((len(m["equips"]) + 2) // 3 for m in self.members)
        )
        self.canvas(height)
        y = self.header()
        for section in (
            self.identity,
            self.note_rows,
            self.strip,
            self.pact_row,
            self.squad,
            self.enemies,
            self.comment,
            self.footer,
        ):
            y = section(y)
        return self.finish(y)

    def finish(self, y):
        if y > self.img.height:
            raise ValueError("单局卡排版超出预留高度")
        return r._png(self.img.crop((0, 0, 1200, y)))
