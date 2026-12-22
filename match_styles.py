"""单局战报的四套版式。每次仅选择和渲染其中一套。"""

from random import choice

from PIL import Image, ImageOps

from . import emote
from . import renderer as r
from .match_card import (
    BLUE,
    CYAN,
    GOLD,
    NIGHT,
    PINK,
    WHITE,
    Terminal,
    badge,
    bands,
    glint,
    gradient,
    label,
    level,
    paste,
)
from .render_support import wrap_text


class Receipt(Terminal):
    background, ink, secondary = "#fff9e9", "#1a1c31", "#595564"
    accent, rule, positive, negative = "#bd3528", "#c2bcae", "#126051", "#bd3528"

    def tear(self, y):
        for x in range(39, 1160, 24):
            self.d.line((x, y, x + 14, y), self.secondary, 2)

    def stamp(self, x, y, words):
        tag = Image.new("RGBA", (278, 86))
        d = r.Draw(tag)
        d.rounded_rectangle((0, 0, 277, 85), 10, self.background, self.accent, 5)
        d.rounded_rectangle((9, 9, 268, 76), 5, outline=self.accent, width=2)
        label(d, 139, 42, words, 43, self.accent, 240, "m", 900)
        tag = tag.rotate(10, Image.Resampling.BICUBIC, expand=True)
        self.img.paste(tag, (x, y), tag)

    def header(self):
        d = self.d
        d.rectangle((0, 0, 1200, 78), self.ink)
        self.blit(self.cached(self.source.season_logo_url), 30, 14, 256, 49, self.background)
        self.t(320, 39, "可露希尔的结算单", 28, self.background)
        self.t(1148, 39, self.date, 25, self.background, align="r")
        for x in range(0, 1200, 32):
            d.polygon([(x, 78), (x + 16, 92), (x + 32, 78)], self.ink)
        self.t(51, 144, self.mode, 29, self.accent, 579)
        self.t(42, 249, self.outcome, 127, self.ink, 547, weight=900)
        if self.source.show_emote:
            photo = Image.new("RGB", (450, 204), self.ink)
            paste(photo, emote.image("closure_banner"), 7, 7, 436, 174)
            label(
                r.Draw(photo),
                225,
                191,
                "C L O S U R E      /      R H O D E S   I S L A N D",
                14,
                WHITE,
                420,
                "m",
            )
            photo = photo.convert("RGBA").rotate(-4, Image.Resampling.BICUBIC, expand=True)
            self.img.paste(photo, (650, 102), photo)
            d.polygon([(861, 99), (1010, 112), (1005, 142), (856, 129)], "#efb83d")
            glint(d, 1114, 175, 41, BLUE)
            glint(d, 1136, 206, 18, CYAN)
        if self.streak:
            self.stamp(563, 245 if self.source.show_emote else 171, self.streak)
        self.t(52, 349, self.source.played_label(self.record), 23, self.secondary, 486)
        self.tear(389)
        self.blit(self.cached(self.player.get("avatar_url")), 50, 410, 72, 72)
        self.t(140, 427, self.nick, 31, self.ink, 504)
        self.t(140, 466, self.uid, 21, self.secondary, 504)
        self.t(1148, 426, "分队", 20, self.secondary, align="r")
        self.t(1148, 464, self.band, 28, self.ink, 481, "r")
        d.line((49, 501, 1151, 501), self.ink, 4)
        for i, (k, v) in enumerate(
            (("结算前", self.before), ("本局变化", self.gain), (self.score_label, self.score))
        ):
            x = (47, 414, 1151)[i]
            align = "r" if i == 2 else "l"
            color = self.accent if i == 2 else self.ink
            self.t(x, 546, k, 25, color, 300, align)
            self.t(x, 627, v if v is not None and v != "" else "—", (76, 76, 113)[i], color, 350, align, 900)
        d.line((48, 705, 1152, 705), self.ink, 4)
        return 710

    def heading(self, y, name, detail):
        self.d.rectangle((43, y + 10, 1156, y + 62), self.ink)
        self.t(59, y + 36, name, 27, self.background, 393)
        self.t(1137, y + 36, detail, 21, self.background, 646, "r")
        return y + 73

    def roster(self, y):
        y = self.heading(y, "出战清单", f"共 {len(self.members)} 名干员")
        for row in bands(len(self.members), 2):
            height = max(151, 104 + 42 * max((len(self.members[i]["equips"]) + 1) // 2 for i in row))
            for i, index in enumerate(row):
                m = self.members[index]
                x = 47 + i * 568
                pic = Image.new("RGB", (120, 126), "#ddd7ca")
                paste(pic, self.portrait(m), -6, -26, 132, 264)
                self.img.paste(pic, (x, y + 11))
                self.d.rectangle((x, y + 11, x + 120, y + 137), outline=self.ink, width=2)
                self.t(x + 138, y + 31, m["name"], 29, self.ink, 236, weight=900)
                if m["tier"]:
                    self.t(x + 514, y + 31, f"★ {m['tier']}", 21, self.accent, 92, "r")
                self.t(x + 139, y + 71, level(m), 22, self.secondary, 373)
                for j, (name, url) in enumerate(m["equips"]):
                    left, top = x + 138 + 191 * (j % 2), y + 94 + 42 * (j // 2)
                    self.blit(self.cached(url), left, top, 37, 37)
                    self.t(left + 44, top + 18, name, 20, self.ink, 143)
            self.d.line((598, y + 11, 598, y + height - 14), self.rule, 2)
            y += height
            self.tear(y)
        return y + 8

    def pact_row(self, y):
        y = self.heading(y, "盟约清单", self.pact_note)
        for row in bands(len(self.pacts), 6):
            for i, index in enumerate(row):
                p = self.pacts[index]
                x = 41 + int(1118 * (i + 0.5) / len(row))
                w = 1118 // len(row) - 8
                color = self.accent if p.tier > 1 else self.ink
                self.blit(self.pact_icon(p), x - 38, y + 8, 76, 76, color)
                name, _, info = p.label.partition(" · ")
                self.t(x, y + 106, name, 27, color, w, "m")
                self.t(x, y + 144, info, 22, self.ink, w, "m")
            y += 175
        return y

    def comment(self, y):
        if self.quip:
            self.tear(y)
            self.blit(emote.image(self.mood), 48, y + 14, 97, 97, self.positive)
            self.t(163, y + 38, "可露希尔的留言", 21, self.accent)
            for i, line in enumerate(wrap_text(self.d, self.quip, r.font(25, True), 972)[:2]):
                self.t(163, y + 77 + 34 * i, line, 25, self.ink, 972)
            y += 139
        return y

    def render(self):
        self.canvas(
            1570
            + 38 * min(len(self.events), 8)
            + sum(170 + 42 * len(m["equips"]) for m in self.members)
            + 175 * ((len(self.pacts) + 5) // 6)
            + 124 * ((len(self.bosses) + 1) // 2)
        )
        y = self.header()
        for section in (
            self.note_rows,
            self.strip,
            self.roster,
            self.pact_row,
            self.enemies,
            self.comment,
            self.footer,
        ):
            y = section(y)
        for i in range(111, y - 21, 43):
            for x in (0, 1200):
                self.d.ellipse((x - 13, i - 13, x + 13, i + 13), self.ink)
        self.d.rectangle((0, y - 2, 1200, y + 23), self.ink)
        for x in range(0, 1200, 32):
            self.d.polygon([(x, y - 3), (x + 16, y + 11), (x + 32, y - 3)], self.background)
        return self.finish(y + 23)


class Spotlight(Terminal):
    background, ink, secondary = "#101115", "#fffcf2", "#c4c4c9"
    accent, rule, positive, negative = "#ff6659", "#4a484e", "#ffdb8d", "#ff6659"

    def header(self):
        d = self.d
        if self.source.show_emote:
            hero = self.art("art2.png").crop((167, 540, 1919, 1530))
            self.blit(hero, 212, -20, 1190, 672)
        shade = Image.linear_gradient("L")
        self.img.paste(
            self.background, (0, 0, 808, 643), shade.transpose(Image.Transpose.ROTATE_270).resize((808, 643))
        )
        self.img.paste(self.background, (0, 453, 1200, 655), shade.resize((1200, 202)))
        self.img.paste(
            self.background,
            (0, 0, 1200, 82),
            shade.transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize((1200, 82)),
        )
        self.blit(self.cached(self.source.season_logo_url), 22, 27, 325, 61, WHITE)
        self.t(50, 127, self.source.played_label(self.record), 23, self.secondary)
        d.rectangle((46, 176, 240, 225), "#c62929")
        self.t(143, 201, self.outcome if self.streak else "卫戍协议", 31, WHITE, 182, "m", 900)
        self.t(264, 201, self.mode, 24, self.ink, 363)
        self.t(40, 317, self.streak or self.outcome, 121, self.ink, 570, weight=900)
        d.line((50, 404, 445, 404), self.accent, 4)
        for i in range(5):
            x = 458 + 15 * i
            d.polygon([(x, 409), (x + 6, 409), (x + 11, 399), (x + 5, 399)], self.accent)
        self.t(46, 489, self.score if self.score is not None else "—", 116, self.positive, 311, weight=900)
        self.t(361, 464, self.gain, 55, self.ink, 195, weight=900)
        before = f"   /   原 {self.before}" if self.before is not None else ""
        self.t(361, 522, self.score_label + before, 23, self.positive, 299)
        self.blit(self.cached(self.player.get("avatar_url")), 45, 571, 68, 68)
        self.t(132, 587, self.nick, 31, self.ink, 480)
        self.t(132, 627, self.uid, 20, self.secondary, 480)
        self.t(1158, 587, self.band, 28, self.ink, 497, "r")
        self.t(1158, 627, self.date, 22, self.secondary, align="r")
        d.line((40, 662, 1160, 662), self.rule, 2)
        return 663

    def heading(self, y, name, detail):
        self.d.rectangle((41, y + 22, 48, y + 51), self.accent)
        self.t(65, y + 37, name, 30, self.ink, 385, weight=900)
        self.t(1157, y + 37, detail, 21, self.secondary, 634, "r")
        return y + 77

    def enemies(self, y):
        if not self.bosses:
            return y
        y = self.heading(y, "领袖战", "已击杀   " + self.count)
        for i, b in enumerate(self.bosses):
            x, sy = 41 + i % 2 * 568, y + i // 2 * 158
            name, hidden, icon, killed = self.boss(b)
            backdrop = gradient(551, 141, "#652525" if hidden else "#423635", "#1d1e21", True)
            self.img.paste(backdrop, (x, sy))
            self.blit(icon, x - 4, sy - 7, 155, 155)
            self.d.line((x + 151, sy + 15, x + 151, sy + 126), self.accent if hidden else self.positive, 3)
            self.t(
                x + 175,
                sy + 28,
                "隐藏领袖" if hidden else "领袖",
                18,
                self.accent if hidden else self.secondary,
            )
            self.t(x + 174, sy + 70, name, 34, self.ink, 355, weight=900)
            self.t(
                x + 175,
                sy + 112,
                "已击杀" if killed else "未击杀",
                23,
                self.positive if killed else self.negative,
            )
        return y + ((len(self.bosses) + 1) // 2) * 158

    def squad(self, y):
        y = self.heading(y, "作战序列", f"{len(self.members)} 名干员")
        for row in bands(len(self.members), 8):
            w = min(204, 1120 // len(row))
            for i, index in enumerate(row):
                m = self.members[index]
                x = (1200 - len(row) * w) // 2 + i * w
                pane = gradient(w - 4, 276, "#60403c", self.background)
                paste(pane, self.portrait(m), (w - 180) // 2 - 1, -25, 180, 360)
                pane.paste(
                    self.background, (0, 162, w - 4, 276), Image.linear_gradient("L").resize((w - 4, 114))
                )
                self.img.paste(pane, (x, y))
                self.d.line((x, y, x + w - 5, y), self.accent if m["tier"] >= 5 else self.secondary, 3)
                if m["tier"]:
                    self.d.rectangle((x, y + 2, x + 53, y + 29), self.background)
                    self.t(x + 5, y + 16, f"★{m['tier']}", 18, self.positive, 45)
                self.t(x + w // 2 - 2, y + 239, m["name"], 24, self.ink, w - 9, "m")
                self.t(x + w // 2 - 2, y + 276, level(m), 19, self.secondary, w - 9, "m")
            y += 318
        return self.equipment(y)

    def pact_row(self, y):
        y = self.heading(y, "生效盟约", self.pact_note)
        for row in bands(len(self.pacts), 5):
            for i, index in enumerate(row):
                p = self.pacts[index]
                x = 39 + int(1122 * (i + 0.5) / len(row))
                color = self.positive if p.tier > 1 else self.ink
                self.d.polygon(
                    [(x - 56, y + 49), (x, y - 2), (x + 56, y + 49), (x, y + 100)],
                    "#362c2a" if p.tier > 1 else "#282a30",
                )
                self.blit(self.pact_icon(p), x - 35, y + 14, 70, 70, color)
                title, _, meta = p.label.partition(" · ")
                self.t(x, y + 128, title, 27, color, 1122 // len(row) - 8, "m")
                self.t(x, y + 166, meta, 22, self.secondary, 1122 // len(row) - 8, "m")
            y += 196
        return y

    def comment(self, y):
        if not self.quip:
            return y
        self.d.line((40, y + 5, 1160, y + 5), self.rule, 2)
        self.blit(emote.image("closure"), 44, y + 18, 165, 145)
        self.t(231, y + 48, "可露希尔", 23, self.accent)
        for i, line in enumerate(wrap_text(self.d, self.quip, r.font(26, True), 904)[:2]):
            self.t(231, y + 90 + 38 * i, line, 26, self.ink, 904)
        return y + 174

    def render(self):
        self.canvas(
            1550
            + 38 * min(len(self.events), 8)
            + 318 * ((len(self.members) + 7) // 8)
            + 196 * ((len(self.pacts) + 4) // 5)
            + 158 * ((len(self.bosses) + 1) // 2)
            + 42 * sum((len(m["equips"]) + 2) // 3 for m in self.members)
        )
        y = self.header()
        for section in (
            self.note_rows,
            self.strip,
            self.enemies,
            self.squad,
            self.pact_row,
            self.comment,
            self.footer,
        ):
            y = section(y)
        return self.finish(y)


class Broadcast(Terminal):
    background, ink, secondary = "#101129", WHITE, "#b5c3e7"
    accent, rule, positive, negative = "#63ffeb", "#44446c", "#63ffeb", "#ff76a3"

    def header(self):
        d = self.d
        self.img.paste(gradient(1200, 404, "#081234", "#210c53", True))
        self.blit(self.art("terminal-bg.png"), 364, -7, 867, 406)
        self.img.paste(
            "#081234",
            (0, 0, 675, 404),
            Image.linear_gradient("L").transpose(Image.Transpose.ROTATE_270).resize((675, 404)),
        )
        if self.source.show_emote:
            screen = ImageOps.fit(emote.image("closure_banner"), (452, 165), Image.Resampling.LANCZOS)
            self.blit(screen, 688, 201, 452, 165)
        else:
            self.t(913, 273, self.mode, 28, NIGHT, 416, "m")
        self.blit(self.cached(self.source.season_logo_url), 28, 26, 315, 55, WHITE)
        self.t(45, 121, self.mode, 25, CYAN, 514)
        self.t(42, 202, self.outcome, 101, WHITE, 467, weight=900)
        self.t(44, 313, self.score if self.score is not None else "—", 97, CYAN, 259, weight=900)
        self.t(318, 289, self.gain, 51, GOLD if self.change >= 0 else PINK, 163, weight=900)
        self.t(318, 339, self.score_label, 24, WHITE, 173)
        if self.before is not None:
            self.t(45, 380, f"结算前 {self.before}", 20, self.secondary)
        if self.streak:
            tag = badge(
                self.streak, "#ff3476" if self.won else GOLD, WHITE if self.won else NIGHT, 39, 216, 64
            )
            self.img.paste(tag, (727, 48), tag)
        glint(d, 547, 145, 32, CYAN)
        glint(d, 565, 182, 16, PINK)
        d.rectangle((0, 403, 1200, 483), "#303bc3")
        self.blit(self.cached(self.player.get("avatar_url")), 40, 410, 65, 65)
        self.t(119, 427, self.nick, 27, width=380)
        self.t(119, 461, self.uid, 18, "#dae2ff", 382)
        self.t(507, 443, self.band, 23, WHITE, 324)
        self.t(1159, 428, self.date, 22, WHITE, 297, "r")
        self.t(1159, 461, self.source.played_label(self.record), 18, "#dae2ff", 297, "r")
        return 484

    def strip(self, y):
        self.d.rectangle((0, y, 1200, y + 79), self.accent)
        for i, (k, v) in enumerate(self.stats):
            x = (36, 244, 437, 633, 931)[i]
            self.t(x, y + 42, k, 21, NIGHT)
            self.t(x + len(k) * 21 + 17, y + 39, v, 36, NIGHT, 134, weight=900)
        return y + 81

    def squad(self, y):
        y = self.heading(y, "干员调度", f"{len(self.members)} 名干员")
        for row in bands(len(self.members), 8):
            w = min(201, 1120 // len(row))
            for i, index in enumerate(row):
                m = self.members[index]
                x = (1200 - len(row) * w) // 2 + i * w
                tone = ("#afc2ef", "#afc2ef", "#b5e0ea", "#92e2ce", "#efc275", "#ec9fbd", "#74e5fb")[
                    min(6, m["tier"])
                ]
                pane = gradient(w - 6, 147, tone, "#f7f4ee")
                paste(pane, self.portrait(m), (w - 157) // 2, -39, 154, 308)
                self.img.paste(pane, (x, y + 5))
                self.d.rectangle((x, y, x + w - 7, y + 6), tone)
                self.d.rectangle((x, y + 149, x + w - 7, y + 217), "#eeeeff")
                self.t(x + w / 2 - 3, y + 169, m["name"], 23, NIGHT, w - 15, "m")
                self.t(x + w / 2 - 3, y + 200, level(m), 17, "#343669", w - 13, "m")
                if m["tier"]:
                    self.d.rectangle((x, y + 7, x + 46, y + 34), NIGHT)
                    self.t(x + 4, y + 20, f"★{m['tier']}", 17, GOLD, 39)
            y += 231
        return self.equipment(y)

    def compact_pacts(self, y):
        y = self.heading(y, "盟约", self.pact_note)
        for row in bands(len(self.pacts), 5):
            for i, index in enumerate(row):
                b = self.pacts[index]
                w = 1120 // len(row)
                x = 41 + i * w
                color = GOLD if b.tier > 1 else self.accent
                self.d.ellipse((x, y + 6, x + 68, y + 74), "#363052", color, 3)
                self.blit(self.pact_icon(b), x + 8, y + 14, 52, 52, color)
                title, _, meta = b.label.partition(" · ")
                self.t(x + 78, y + 23, title, 24, color, w - 83)
                self.t(x + 78, y + 58, meta, 20, WHITE, w - 83)
            y += 85
        return y

    def render(self):
        self.canvas(
            1300
            + 38 * min(len(self.events), 8)
            + 231 * ((len(self.members) + 7) // 8)
            + 85 * ((len(self.pacts) + 4) // 5)
            + 124 * ((len(self.bosses) + 1) // 2)
            + 44 * sum((len(m["equips"]) + 1) // 2 for m in self.members)
        )
        y = self.header()
        for section in (self.note_rows, self.strip, self.squad, self.compact_pacts, self.enemies):
            y = section(y)
        if self.quip:
            self.d.rectangle((40, y + 6, 1160, y + 101), "#212244")
            self.blit(emote.image(self.mood), 47, y + 9, 87, 87)
            self.t(151, y + 54, "可露希尔", 23, CYAN)
            lines = wrap_text(self.d, self.quip, r.font(23, True), 842)[:2]
            for i, line in enumerate(lines):
                self.t(280, y + (54 if len(lines) == 1 else 39) + i * 34, line, 23, WHITE, 842)
            y += 111
        return self.finish(self.footer(y))


STYLES = (Terminal, Receipt, Spotlight, Broadcast)


def render_random(renderer, player, record, highlights, quip, losing_streak):
    style = choice(STYLES)
    return style(renderer, player, record, highlights, quip, losing_streak).render()
