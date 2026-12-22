"""可露希尔的卫戍终端。每个内容区按实际行数绘制，最后顺序拼成一张图。"""

from datetime import datetime

from PIL import Image, ImageOps

from . import emote
from . import renderer as r
from .match_card import (
    BLUE,
    CYAN,
    GOLD,
    MEDIA,
    NIGHT,
    PINK,
    WHITE,
    artwork,
    glint,
    gradient,
    label,
    paste,
)
from .render_support import wrap_text

DIM = "#b6bfdf"
PANEL = "#181a3a"
ALT = "#20244b"
LINE = "#383e70"
ROSE = "#ff7ca2"
MINT = "#57f5d2"
PAPER = "#fff7e7"
INK = "#191933"
RANKS = (GOLD, "#bbdcff", "#ff9667")


class Sheet:
    """以 1200 像素为基准。段内用局部坐标，文字按墨迹中心定位。"""

    def __init__(self, source, page, *, style="desk"):
        self.s = source
        self.page = page
        self.style = style
        self.parts = []
        self.height = 0
        self.bg, self.panel, self.accent = {
            "desk": (NIGHT, PANEL, CYAN),
            "air": ("#0c102b", "#191f43", MINT),
            "moon": ("#121116", "#242229", "#ffd386"),
            "shop": (PAPER, "#f8ebd8", "#b82532"),
        }[style]
        self.text, self.dim = (INK, "#625568") if style == "shop" else (WHITE, DIM)

    def row(self, height, color=None):
        self.height += height
        if self.height * 1200 > 40_000_000:
            raise ValueError("卡片尺寸超限")
        self.img = Image.new("RGB", (1200, height), color or self.bg)
        self.d = r.Draw(self.img)
        self.parts.append(self.img)

    def t(self, x, y, text, size=24, color=None, w=0, a="l", bold=700):
        label(self.d, x, y, text, size, color or self.text, w, a, bold)

    def rect(self, x, y, w, h, fill, border=None, stroke=1):
        if w > 0 and h > 0:
            self.d.rectangle((x, y, x + w - 1, y + h - 1), fill, border, stroke)

    def blit(self, image, x, y, w, h=None, tint=None):
        paste(self.img, image, x, y, w, h or w, tint)

    def window(self, x, y, w, h, title, color=BLUE):
        self.rect(x + 6, y + 6, w, h, NIGHT)
        self.rect(x, y, w, h, PANEL, color, 3)
        self.rect(x, y, w, 35, color)
        self.t(x + 14, y + 17, title, 19, WHITE, w - 105, bold=900)
        for j, c in enumerate((PINK, CYAN)):
            bx = x + w - 63 + j * 29
            self.rect(bx, y + 6, 23, 23, c)
            if j:
                self.d.line((bx + 5, y + 11, bx + 17, y + 23), NIGHT, 2)
                self.d.line((bx + 5, y + 23, bx + 17, y + 11), NIGHT, 2)
            else:
                self.rect(bx + 4, y + 10, 15, 15, None, NIGHT, 2)

    def header(self, title, detail="", mood=None, quip="", *, subject=None, played=None):
        shop = self.style == "shop"
        moon = self.style == "moon"
        ink = INK if shop else WHITE
        self.row(328)
        if moon:
            if self.s.show_emote:
                self.blit(artwork(MEDIA / "art2.png").crop((270, 729, 1670, 1377)), 399, -42, 810, 375)
                self.img.paste(
                    self.bg,
                    (0, 0, 820, 328),
                    Image.linear_gradient("L").transpose(Image.Transpose.ROTATE_270).resize((820, 328)),
                )
            self.rect(0, 0, 14, 328, "#ff4e54")
        elif self.style == "air":
            self.img.paste(gradient(1200, 328, "#101447", "#26094d", True))
            self.blit(artwork(MEDIA / "terminal-bg.png"), 469, -15, 741, 347)
            banner = emote.image("closure_banner") if self.s.show_emote else None
            if banner is not None:
                self.blit(ImageOps.fit(banner, (383, 140), Image.Resampling.LANCZOS), 746, 163, 383, 140)
            else:
                self.t(938, 233, self.page, 36, INK, 350, "m", 900)
        elif shop:
            for x in range(0, 1200, 30):
                self.d.polygon([(x, 0), (x + 15, 12), (x + 30, 0)], INK)
            photo = Image.new("RGBA", (458, 212), INK)
            paste(photo, emote.image("closure_banner") if self.s.show_emote else None, 6, 6, 446, 200)
            if not self.s.show_emote:
                label(r.Draw(photo), 229, 106, self.page, 40, PAPER, 420, "m")
            photo = photo.rotate(-5, Image.Resampling.BICUBIC, expand=True)
            self.img.paste(photo, (684, 42), photo)
            self.rect(844, 40, 151, 33, GOLD)
            glint(self.d, 710, 246, 38, BLUE)
        else:
            self.img.paste(gradient(1200, 328, "#171755", "#4348f6", True))
            for y in range(36, 320, 32):
                self.rect(535, y, 665, 1, "#5154cf")
            for x in range(566, 1200, 32):
                self.rect(x, 0, 1, 328, "#5154cf")
            self.d.polygon([(0, 0), (670, 0), (551, 328), (0, 328)], "#171655")
            for i in range(3):
                self.window(697 + i * 34, 26 + i * 27, 397, 268, "CLOSURE", "#3535b6" if i < 2 else BLUE)
            if subject is not None:
                icon, tint, name = subject
                if icon is not None:
                    self.blit(icon, 844, 117, 234, 211, tint)
                else:
                    self.t(962, 217, name[:1], 118, GOLD, 188, "m", 900)
                if self.s.show_emote:
                    self.blit(emote.image("closure"), 627, 165, 218, 169)
            elif self.s.show_emote:
                self.blit(artwork(MEDIA / "art1.png").crop((365, 163, 1160, 624)), 564, 0, 633, 367)
            else:
                self.t(964, 217, self.page, 36, CYAN, 354, "m", 900)
            glint(self.d, 643, 115, 40, CYAN)
            glint(self.d, 1145, 224, 35, PINK)
            glint(self.d, 1114, 261, 13, WHITE)
        logo = self.s._asset(self.s.season_logo_url)
        if logo is not None:
            self.blit(logo, 34, 29, 217, 41, ink)
        else:
            self.t(42, 50, "卫戍协议", 33, ink, bold=900)
        self.t(274, 51, self.s.played_label(played) if played else self.s.season_label(), 20, self.dim, 303)
        tab = "#cb313c" if moon else self.accent
        self.rect(43, 92, 12, 26, tab)
        self.t(69, 105, self.page, 25, self.accent, 501)
        if self.style == "desk":
            self.t(46, 181, title, 81, PINK, 578, bold=900)
            self.t(39, 175, title, 81, CYAN, 578, bold=900)
        self.t(42, 177, title, 81, ink, 578, bold=900)
        self.t(44, 247, detail, 26, ink, 600)
        self.rect(0, 324, 1200, 4, tab)
        if self.s.show_emote and quip:
            text = " ".join(quip.split())
            if r.text_w(self.d, text, r.font(21, True)) <= 520:
                self.blit(emote.image(mood), 41, 267, 56)
                self.t(112, 295, text, 21, self.accent, 520)
            else:
                lines = wrap_text(self.d, text, r.font(23, True), 991)
                self.row(44 + len(lines) * 35, self.panel)
                self.blit(emote.image(mood), 42, 8, 66)
                for i, line in enumerate(lines):
                    self.t(129, 39 + i * 35, line, 23, self.accent, 1003)

    def face(self, player, x, y, size, ring=CYAN):
        avatar = self.s._asset(player.get("avatar_url"))
        self.d.ellipse((x - 3, y - 3, x + size + 2, y + size + 2), PANEL, ring, 3)
        if avatar is not None:
            self.blit(r._circle(avatar, size), x, y, size)
        else:
            self.t(x + size // 2, y + size // 2, (player.get("nickname") or "博")[:1], size // 2, ring, a="m")

    def identity(self, player, extra=""):
        self.row(98, self.panel)
        self.face(player, 46, 15, 68, self.accent)
        self.t(138, 32, player.get("nickname") or "博士", 30, w=505, bold=900)
        self.t(
            140, 70, f"UID {player.get('uid', '')}   /   {player.get('channel', '官服')}", 20, self.dim, 510
        )
        self.t(1156, 50, extra, 25, self.accent, 485, "r")

    def section(self, title, right=""):
        self.row(82)
        for i, color in enumerate((self.accent, BLUE if self.style != "moon" else "#ff5056")):
            x = 40 + i * 17
            self.d.polygon([(x, 55), (x + 11, 25), (x + 22, 25), (x + 11, 55)], color)
        self.t(94, 40, title, 32, w=470, bold=900)
        self.t(1158, 41, right, 21, self.dim, 575, "r")

    def facts(self, pairs):
        self.row(120)
        for i, (name, value) in enumerate(pairs):
            x = round((i + 0.5) * 1120 / len(pairs)) + 40
            if i:
                self.rect(round(40 + i * 1120 / len(pairs)), 25, 2, 70, LINE)
            self.t(x, 43, value, 43, self.accent if i == 0 else self.text, 1120 // len(pairs) - 18, "m", 900)
            self.t(x, 93, name, 21, self.dim, 1120 // len(pairs) - 18, "m")

    def heads(self, columns):
        self.row(48)
        self.rect(40, 0, 1120, 48, "#332d38" if self.style == "moon" else "#303773")
        for x, text in columns:
            self.t(x, 24, text, 20, WHITE)

    def stripe(self, i, height=74):
        self.row(height)
        self.rect(
            40, 0, 1120, height, self.panel if i % 2 == 0 else ("#1c1b23" if self.style == "moon" else ALT)
        )

    def note(self, text):
        self.row(68, self.panel)
        self.t(48, 34, text, 22, self.dim, 1104)

    def avatar(self, char_id):
        return self.s._asset((self.s.chars.get(char_id) or {}).get("avatarUrl"))

    def item(self, key, x, y, size):
        self.rect(x, y, size, size, NIGHT, LINE, 2)
        self.blit(self.s._asset((self.s.items.get(key) or {}).get("iconUrl")), x + 2, y + 2, size - 4)

    def tile(self, x, y, w, char_id, name, sub="", *, color=CYAN, h=112, tag=""):
        self.rect(x, y, w, h + (76 if sub else 50), ALT)
        icon = self.avatar(char_id)
        if icon is not None:
            face = ImageOps.fit(icon, (w, h), Image.Resampling.LANCZOS, centering=(0.5, 0.36))
            self.img.paste(face, (x, y), face)
        else:
            self.t(x + w // 2, y + h // 2, (name or "?")[:1], 46, color, a="m")
        if tag:
            self.rect(x, y, 51, 33, NIGHT)
            self.t(x + 25, y + 16, tag, 20, color, 47, "m", 900)
        self.rect(x, y + h, w, 3, color)
        self.t(x + w // 2, y + h + 25, name, 22, WHITE, w - 8, "m", 900)
        if sub:
            self.t(x + w // 2, y + h + 57, sub, 19, color, w - 6, "m")

    def finish(self, source="森空岛 · 卫戍协议战绩接口"):
        self.row(85)
        self.rect(40, 17, 1120, 2, self.dim if self.style == "shop" else LINE)
        self.t(42, 50, "可露希尔的卫戍终端", 21, self.accent)
        self.t(262, 51, source, 18, self.dim, 540)
        self.t(1158, 51, datetime.now(r.GAME_TIMEZONE).strftime("%Y.%m.%d   %H:%M:%S"), 18, self.dim, 325, "r")
        image = Image.new("RGB", (1200, self.height))
        y = 0
        for part in self.parts:
            image.paste(part, (0, y))
            y += part.height
        self.parts.clear()
        return r._png(image)
