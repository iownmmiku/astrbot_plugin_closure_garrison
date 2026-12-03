"""群排行榜 / 两人对比 / 群周报 / 干员图鉴，沿用 renderer 的卫戍官方风格和页眉表情。"""

from __future__ import annotations

from datetime import datetime

from PIL import Image

from . import analysis, emote
from .renderer import (
    BG,
    BORDER,
    BORDER_HI,
    DIM,
    DIVIDER,
    GAME_TIMEZONE,
    GOLD,
    GOLD_HI,
    GREEN,
    PANEL,
    PANEL2,
    RED,
    TEAL,
    TERMINAL,
    TEXT,
    Draw,
    WeishuRenderer,
    _circle,
    _png,
    cut,
    font,
    text_w,
)

MEDALS = ((230, 196, 92), (196, 204, 208), (200, 134, 84))


def pct(value: float) -> str:
    return f"{value:.0%}"


def signed(value: int) -> str:
    return f"+{value}" if value > 0 else str(value)


class WeishuCards(WeishuRenderer):
    # ---------- 小部件 ----------
    def _face(self, img, draw, player, x, y, size, ring=GOLD):
        avatar = self._asset(player.get("avatar_url"))
        if avatar is not None:
            face = _circle(avatar, size)
            img.paste(face, (x, y), face)
            draw.ellipse((x - 1, y - 1, x + size + 1, y + size + 1), outline=ring, width=2)
        else:
            draw.ellipse((x, y, x + size, y + size), fill=PANEL2, outline=ring, width=2)
            letter = (player.get("nickname") or "博")[:1]
            draw.text((x + size / 2, y + size / 2), letter, font=font(int(size * 0.42), True), fill=GOLD_HI, anchor="mm")

    def _operator_face(self, img, draw, char_id, name, x, y, size, ring=GOLD):
        face = self._avatar(char_id, size)
        if face is not None:
            img.paste(face, (x, y), face)
            draw.ellipse((x, y, x + size, y + size), outline=ring, width=2)
        else:
            draw.ellipse((x, y, x + size, y + size), fill=PANEL2, outline=ring, width=2)
            draw.text((x + size / 2, y + size / 2), (name or "?")[:1], font=font(int(size * 0.4), True), fill=GOLD_HI, anchor="mm")

    def _item_icon(self, img, draw, item_id, x, y, size):
        draw.rounded_rectangle((x, y, x + size, y + size), 6, fill=PANEL2, outline=BORDER)
        icon = self._asset((self.items.get(item_id) or {}).get("iconUrl"))
        if icon is not None:
            icon = icon.copy()
            icon.thumbnail((size - 6, size - 6), Image.LANCZOS)
            img.paste(icon, (x + (size - icon.width) // 2, y + (size - icon.height) // 2), icon)

    def _char_name(self, char_id) -> str:
        return (self.chars.get(char_id) or {}).get("name") or char_id

    def _item_name(self, item_id) -> str:
        return (self.items.get(item_id) or {}).get("name") or item_id

    def _canvas(self, width, height):
        img = Image.new("RGB", (width, height), BG)
        return img, Draw(img)

    # ---------- 群排行榜 ----------
    def render_rank_card(self, entries, sort_label: str, note: str = "") -> bytes:
        """entries: [{"player": {...}, "summary": analysis.summary(...), "week": 本周场次}]，已排好序。"""
        width = 1200
        podium = entries[:3]
        rest = entries[3:]
        height = 172 + 24 + (250 if podium else 80) + 24 + (44 + len(rest) * 60 + 20 if rest else 0) + 90
        img, draw = self._canvas(width, height)
        top = entries[0]["player"].get("nickname") if entries else ""
        self._header(
            img, draw, f"群排行榜 · 按{sort_label} · {self.season_label()}", "群排行榜", GOLD_HI,
            mood="respect" if entries else "call",
            quip=f"本群第一：{top}" if top else emote.line("call", "rank"),
        )
        y = 172 + 24
        if not entries:
            draw.rounded_rectangle((40, y, width - 40, y + 80), 12, fill=PANEL, outline=BORDER)
            draw.text((64, y + 26), f"本群还没有人绑定后用过 {self.prefix}卫戍 指令", font=font(18), fill=DIM)
        tile_w = (width - 80 - 2 * 16) / 3
        for i, entry in enumerate(podium):
            x0 = 40 + i * (tile_w + 16)
            medal = MEDALS[i]
            s, player = entry["summary"], entry["player"]
            draw.rounded_rectangle((x0, y, x0 + tile_w, y + 250), 14, fill=PANEL, outline=BORDER, width=1)
            draw.rectangle((x0, y, x0 + tile_w, y + 5), fill=medal)
            draw.ellipse((x0 + 18, y + 20, x0 + 58, y + 60), fill=medal)
            draw.text((x0 + 38, y + 40), str(i + 1), font=font(22, True), fill=BG, anchor="mm")
            self._face(img, draw, player, int(x0 + tile_w / 2 - 44), y + 26, 88, ring=medal)
            name = cut(draw, player.get("nickname") or "博士", font(21, True), tile_w - 30)
            draw.text((x0 + tile_w / 2, y + 128), name, font=font(21, True), fill=TEXT, anchor="mm")
            draw.text((x0 + tile_w / 2, y + 168), entry["value"], font=font(30, True), fill=medal, anchor="mm")
            sub = f"胜率 {pct(s['win_rate'])} · {s['total']} 局 · 本周 {entry['week']} 局"
            draw.text((x0 + tile_w / 2, y + 210), sub, font=font(15), fill=DIM, anchor="mm")
        y += (250 if podium else 80) + 24
        if rest:
            draw.rounded_rectangle((40, y, width - 40, y + 44 + len(rest) * 60 + 8), 12, fill=PANEL, outline=BORDER)
            heads = (("名次", 60), ("博士", 170), (sort_label, 520), ("当前奖杯", 660), ("胜率", 800), ("场次", 900), ("本周", 1000))
            for label, hx in heads:
                draw.text((hx, y + 14), label, font=font(15, True), fill=DIM)
            for i, entry in enumerate(rest):
                ry = y + 44 + i * 60
                draw.line((56, ry, width - 56, ry), fill=DIVIDER)
                s, player = entry["summary"], entry["player"]
                draw.text((72, ry + 30), str(i + 4), font=font(19, True), fill=GOLD_HI, anchor="mm")
                self._face(img, draw, player, 118, ry + 10, 40)
                draw.text((170, ry + 17), cut(draw, player.get("nickname") or "博士", font(18, True), 330), font=font(18, True), fill=TEXT)
                draw.text((520, ry + 17), entry["value"], font=font(18, True), fill=GOLD_HI)
                draw.text((660, ry + 17), str(s["current_trophy"]), font=font(17), fill=TEXT)
                draw.text((800, ry + 17), pct(s["win_rate"]), font=font(17), fill=TEXT)
                draw.text((900, ry + 17), str(s["total"]), font=font(17), fill=TEXT)
                draw.text((1000, ry + 17), str(entry["week"]), font=font(17), fill=TEXT)
        draw.text((48, height - 92), note or f"只统计在本群用过 {self.prefix}卫戍 指令的已绑定博士", font=font(14), fill=DIM)
        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 两人对比 ----------
    def render_compare_card(self, left, left_records, right, right_records) -> bytes:
        metrics = analysis.compare(left_records, right_records, self.boss_names)
        ops_l = analysis.operator_stats(left_records)[:5]
        ops_r = analysis.operator_stats(right_records)[:5]
        bands_l = analysis.favorite_bands(left_records)
        bands_r = analysis.favorite_bands(right_records)
        shared = [
            s.char_id for s in analysis.operator_stats(left_records)[:10]
            if s.char_id in {t.char_id for t in analysis.operator_stats(right_records)[:10]}
        ][:8]
        score_l = sum(1 for m in metrics if m.higher_better and m.left > m.right)
        score_r = sum(1 for m in metrics if m.higher_better and m.right > m.left)
        band_rows = max(1, len(bands_l), len(bands_r))
        ops_top = 42 + band_rows * 40 + 18
        panel_h = ops_top + 140
        width = 1200
        height = 172 + 24 + 170 + 20 + 44 + len(metrics) * 56 + 30 + 44 + panel_h + 10 + (130 if shared else 0) + 80
        img, draw = self._canvas(width, height)
        name_l = left.get("nickname") or "博士"
        name_r = right.get("nickname") or "博士"
        if score_l == score_r:
            verdict = "旗鼓相当"
        else:
            leader = name_l if score_l > score_r else name_r
            verdict = f"{leader.split('#')[0]} 赢下 {max(score_l, score_r)} 项"
        self._header(
            img, draw, f"两人对比 · {self.season_label()}", f"{score_l} : {score_r}", GOLD_HI,
            mood="thinking", quip=verdict,
        )
        y = 172 + 24
        center = width // 2
        for side, player, score in ((0, left, score_l), (1, right, score_r)):
            x0 = 40 if side == 0 else center + 40
            x1 = center - 40 if side == 0 else width - 40
            draw.rounded_rectangle((x0, y, x1, y + 170), 14, fill=PANEL, outline=BORDER)
            draw.rectangle((x0, y, x1, y + 5), fill=GOLD if score >= (score_r if side == 0 else score_l) else BORDER_HI)
            mid = (x0 + x1) // 2
            self._face(img, draw, player, mid - 48, y + 18, 96)
            draw.text((mid, y + 134), cut(draw, player.get("nickname") or "博士", font(21, True), x1 - x0 - 30), font=font(21, True), fill=TEXT, anchor="mm")
        draw.ellipse((center - 34, y + 51, center + 34, y + 119), fill=(6, 18, 15), outline=TEAL, width=2)
        draw.text((center, y + 85), "VS", font=font(24, True), fill=TERMINAL, anchor="mm")
        y += 170 + 20

        self._section(draw, y, "数据对比", f"{name_l.split('#')[0]} {score_l} 项领先 · {name_r.split('#')[0]} {score_r} 项领先")
        y += 44
        draw.rounded_rectangle((40, y, width - 40, y + len(metrics) * 56 + 10), 12, fill=PANEL, outline=BORDER)
        bar_max = 330
        for i, m in enumerate(metrics):
            ry = y + 8 + i * 56
            if i:
                draw.line((60, ry, width - 60, ry), fill=DIVIDER)
            peak = max(m.left, m.right) or 1
            win_l = m.higher_better and m.left > m.right
            win_r = m.higher_better and m.right > m.left
            for side, value, text, win in ((0, m.left, m.text_left, win_l), (1, m.right, m.text_right, win_r)):
                length = max(4, int(bar_max * value / peak)) if value else 4
                color = TEAL if m.higher_better is None else (GOLD if win else BORDER_HI)
                if side == 0:
                    draw.rounded_rectangle((center - 80 - length, ry + 22, center - 80, ry + 34), 6, fill=color)
                    draw.text((center - 96 - length, ry + 28), text, font=font(18, True), fill=GOLD_HI if win else TEXT, anchor="rm")
                else:
                    draw.rounded_rectangle((center + 80, ry + 22, center + 80 + length, ry + 34), 6, fill=color)
                    draw.text((center + 96 + length, ry + 28), text, font=font(18, True), fill=GOLD_HI if win else TEXT, anchor="lm")
            draw.text((center, ry + 28), m.label, font=font(15), fill=DIM, anchor="mm")
        y += len(metrics) * 56 + 30

        self._section(draw, y, "常用分队与本命干员")
        y += 44
        for side, ops, bands in ((0, ops_l, bands_l), (1, ops_r, bands_r)):
            x0 = 40 if side == 0 else center + 10
            x1 = center - 10 if side == 0 else width - 40
            draw.rounded_rectangle((x0, y, x1, y + panel_h), 12, fill=PANEL, outline=BORDER)
            draw.text((x0 + 20, y + 14), "常用分队", font=font(15), fill=DIM)
            for j, (band, games, wins) in enumerate(bands):
                by = y + 42 + j * 40
                icon = self._band_icon(band, 30)
                tx = x0 + 20
                if icon is not None:
                    img.paste(icon, (tx, by), icon)
                    tx += 40
                draw.text((tx, by + 4), cut(draw, self.band_label(band), font(16, True), x1 - tx - 130), font=font(16, True), fill=TEXT)
                info = f"{games} 局 · {pct(wins / games)}"
                draw.text((x1 - 20 - text_w(draw, info, font(15)), by + 5), info, font=font(15), fill=GOLD_HI)
            if not bands:
                draw.text((x0 + 20, y + 46), "暂无", font=font(16), fill=DIM)
            draw.text((x0 + 20, y + ops_top), "本命干员", font=font(15), fill=DIM)
            for j, op in enumerate(ops):
                ox = x0 + 20 + j * 104
                name = self._char_name(op.char_id)
                self._operator_face(img, draw, op.char_id, name, ox + 14, y + ops_top + 28, 60)
                draw.text((ox + 44, y + ops_top + 104), cut(draw, name, font(14, True), 96), font=font(14, True), fill=TEXT, anchor="mm")
                draw.text((ox + 44, y + ops_top + 126), f"{op.games} 局", font=font(13), fill=DIM, anchor="mm")
        y += panel_h + 10
        if shared:
            draw.rounded_rectangle((40, y, width - 40, y + 116), 12, fill=PANEL2, outline=BORDER_HI)
            draw.text((60, y + 14), "两人都爱用", font=font(15), fill=DIM)
            for j, char_id in enumerate(shared):
                ox = 60 + j * 130
                name = self._char_name(char_id)
                self._operator_face(img, draw, char_id, name, ox, y + 42, 52, ring=TEAL)
                draw.text((ox + 60, y + 58), cut(draw, name, font(14, True), 64), font=font(14, True), fill=TEXT)
        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 群周报 ----------
    def render_weekly_card(
        self, rows, awards, players, start: int, end: int, label: str, title: str = "群周报", span_fmt: str = "%m-%d"
    ) -> bytes:
        """rows/awards 来自 analysis.weekly；players: {key: player dict}。群日报和免打扰汇总也用这张卡。"""
        played = [row for row in rows if row.games]
        games = sum(row.games for row in played)
        wins = sum(row.wins for row in played)
        width = 1200
        award_h = 44 + 190 + 24 if awards else 0
        height = 172 + 24 + 150 + 24 + award_h + 44 + 44 + max(1, len(rows)) * 56 + 20 + 80
        img, draw = self._canvas(width, height)
        first = datetime.fromtimestamp(start, GAME_TIMEZONE)
        last = datetime.fromtimestamp(end if "%H" in span_fmt else end - 1, GAME_TIMEZONE)
        span = f"{first.strftime(span_fmt)} ~ {last.strftime(span_fmt)}"
        mood = "thanks" if games else "call"
        own_lines = {"群日报": "今天辛苦了，各位博士", "免打扰汇总": "休息期间的战况整理好了"}
        quip = own_lines[title] if games and title in own_lines else emote.line(mood, f"{title}:{start}:{games}")
        self._header(
            img, draw, f"{title} · {span} · {self.season_label()}", f"{label}战况", GOLD_HI, mood=mood, quip=quip,
        )
        y = 172 + 24
        draw.rounded_rectangle((40, y, width - 40, y + 150), 14, fill=PANEL, outline=BORDER)
        banner = emote.image("closure_banner")
        bx = 58
        if banner is not None:
            draw.rounded_rectangle((bx - 4, y + 14, bx + banner.width + 4, y + banner.height + 22), 8, outline=TEAL, width=2)
            img.paste(banner, (bx, y + 18), banner)
            bx += banner.width + 30
        facts = (
            ("出战博士", f"{len(played)} 人"),
            ("总局数", f"{games} 局"),
            ("胜率", pct(wins / games) if games else "—"),
            ("总击杀", str(sum(row.kills for row in played))),
        )
        step = (width - 60 - bx) / len(facts)
        for i, (name, value) in enumerate(facts):
            fx = bx + i * step
            draw.text((fx, y + 40), name, font=font(15), fill=DIM)
            draw.text((fx, y + 70), value, font=font(30, True), fill=GOLD_HI if i == 1 else TEXT)
        y += 150 + 24

        if awards:
            self._section(draw, y, f"{label}奖项")
            y += 44
            tile_w = (width - 80 - 3 * 14) / 4
            for i, (title, (row, detail)) in enumerate(awards.items()):
                x0 = 40 + i * (tile_w + 14)
                draw.rounded_rectangle((x0, y, x0 + tile_w, y + 190), 14, fill=PANEL, outline=BORDER)
                draw.rectangle((x0, y, x0 + tile_w, y + 4), fill=MEDALS[0] if i == 0 else GOLD)
                draw.text((x0 + tile_w / 2, y + 28), title, font=font(19, True), fill=GOLD_HI, anchor="mm")
                self._face(img, draw, players.get(row.key, {}), int(x0 + tile_w / 2 - 36), y + 50, 72)
                draw.text((x0 + tile_w / 2, y + 144), cut(draw, row.name, font(17, True), tile_w - 24), font=font(17, True), fill=TEXT, anchor="mm")
                draw.text((x0 + tile_w / 2, y + 170), detail, font=font(15), fill=TERMINAL, anchor="mm")
            y += 190 + 24

        self._section(draw, y, "每人战况", f"{len(played)} / {len(rows)} 人出战")
        y += 44
        draw.rounded_rectangle((40, y, width - 40, y + 44 + max(1, len(rows)) * 56 + 8), 12, fill=PANEL, outline=BORDER)
        heads = (("博士", 120), ("场次", 520), ("胜 / 负", 630), ("胜率", 770), ("奖杯变化", 880), ("击杀", 1020))
        for name, hx in heads:
            draw.text((hx, y + 14), name, font=font(15, True), fill=DIM)
        if not rows:
            draw.text((120, y + 58), "本群还没有绑定的博士", font=font(17), fill=DIM)
        for i, row in enumerate(rows):
            ry = y + 44 + i * 56
            draw.line((56, ry, width - 56, ry), fill=DIVIDER)
            self._face(img, draw, players.get(row.key, {}), 64, ry + 9, 38)
            draw.text((120, ry + 16), cut(draw, row.name, font(18, True), 380), font=font(18, True), fill=TEXT if row.games else DIM)
            if not row.games:
                draw.text((520, ry + 17), f"{label}未出战", font=font(16), fill=DIM)
                continue
            draw.text((520, ry + 16), str(row.games), font=font(18, True), fill=GOLD_HI)
            draw.text((630, ry + 17), f"{row.wins} / {row.games - row.wins}", font=font(17), fill=TEXT)
            draw.text((770, ry + 17), pct(row.win_rate), font=font(17), fill=TEXT)
            change_color = GREEN if row.trophy_change > 0 else RED if row.trophy_change < 0 else DIM
            draw.text((880, ry + 17), signed(row.trophy_change), font=font(17, True), fill=change_color)
            draw.text((1020, ry + 17), str(row.kills), font=font(17), fill=TEXT)
        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 帮助 ----------
    def render_help_card(self, sections) -> bytes:
        """sections: [(分组名, [(指令, 说明), ...]), ...]"""
        width, row_h = 1200, 52
        height = 172 + 24 + sum(44 + len(rows) * row_h + 12 + 22 for _, rows in sections) + 70 + 80
        img, draw = self._canvas(width, height)
        self._header(
            img, draw, f"指令一览 · 群里用唤醒词开头（如 {self.prefix}卫戍）或 @机器人", "可露希尔的卫戍终端", GOLD_HI,
            mood="noproblem", quip="有什么想看的，跟我说就行",
        )
        y = 172 + 24
        for title, rows in sections:
            self._section(draw, y, title)
            y += 44
            draw.rounded_rectangle((40, y, width - 40, y + len(rows) * row_h + 12), 12, fill=PANEL, outline=BORDER)
            for i, (command, desc) in enumerate(rows):
                ry = y + 6 + i * row_h
                if i:
                    draw.line((60, ry, width - 60, ry), fill=DIVIDER)
                draw.text((64, ry + 14), cut(draw, command, font(18, True), 470), font=font(18, True), fill=TERMINAL)
                draw.text((560, ry + 15), cut(draw, desc, font(17), width - 620), font=font(17), fill=TEXT)
            y += len(rows) * row_h + 12 + 22
        draw.rounded_rectangle((40, y, width - 40, y + 50), 12, fill=PANEL2, outline=BORDER_HI)
        draw.text(
            (64, y + 14),
            f"QQ 临时会话只能用 绑定、解绑、帮助；排行、对比、周报、日报只统计在本群用过 {self.prefix}卫戍 且没开隐身的博士",
            font=font(15), fill=DIM,
        )
        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 干员图鉴 ----------
    def render_operator_card(self, player, records) -> bytes:
        stats = analysis.operator_stats(records)
        total = len(records)
        grid = stats[:15]
        width = 1200
        rows = (len(grid) + 4) // 5
        height = 172 + 18 + 104 + 44 + 230 + 24 + 44 + max(1, rows) * 214 + 80
        img, draw = self._canvas(width, height)
        favorite = stats[0] if stats else None
        fav_name = self._char_name(favorite.char_id) if favorite else ""
        self._header(
            img, draw, f"干员图鉴 · {self.season_label()}", f"本命干员 {fav_name}" if favorite else "干员图鉴", GOLD_HI,
            mood="thinking" if favorite else "call",
            quip=emote.line("thinking", f"{player.get('uid')}:ops:{total}") if favorite else "还没有对局记录",
        )
        y = 172 + 18
        self._player_line(img, draw, y, player, f"本赛季 {total} 局 · 用过 {len(stats)} 名干员")
        y += 104
        self._section(draw, y, "本命干员")
        y += 44
        draw.rounded_rectangle((40, y, width - 40, y + 230), 14, fill=PANEL, outline=BORDER)
        if favorite:
            draw.rectangle((40, y, 46, y + 230), fill=GOLD)
            self._operator_face(img, draw, favorite.char_id, fav_name, 80, y + 47, 136)
            draw.text((250, y + 30), fav_name, font=font(34, True), fill=TEXT)
            share = favorite.games / total if total else 0
            facts = (
                ("出场", f"{favorite.games} 局（{pct(share)}）"),
                ("胜率", pct(favorite.win_rate)),
                ("精锐率", pct(favorite.elite / favorite.games)),
            )
            for i, (name, value) in enumerate(facts):
                fx = 252 + i * 190
                draw.text((fx, y + 90), name, font=font(15), fill=DIM)
                draw.text((fx, y + 114), value, font=font(22, True), fill=GOLD_HI if i == 0 else TEXT)
            draw.text((252, y + 162), "常配装备", font=font(15), fill=DIM)
            for i, (item_id, count) in enumerate(favorite.items.most_common(3)):
                ix = 340 + i * 200
                self._item_icon(img, draw, item_id, ix, y + 152, 44)
                draw.text((ix + 54, y + 156), cut(draw, self._item_name(item_id), font(15, True), 136), font=font(15, True), fill=TEAL)
                draw.text((ix + 54, y + 178), f"{count} 次", font=font(13), fill=DIM)
            steady = [s for s in stats if s.games >= 3]
            if steady:
                best = max(steady, key=lambda s: (s.win_rate, s.games))
                bx = width - 300
                draw.rounded_rectangle((bx, y + 20, width - 60, y + 210), 12, fill=PANEL2, outline=BORDER_HI)
                draw.text((bx + 20, y + 34), "胜率最高（≥3 局）", font=font(14), fill=DIM)
                name = self._char_name(best.char_id)
                self._operator_face(img, draw, best.char_id, name, bx + 20, y + 66, 72, ring=TEAL)
                draw.text((bx + 108, y + 72), cut(draw, name, font(19, True), 120), font=font(19, True), fill=TEXT)
                draw.text((bx + 108, y + 102), pct(best.win_rate), font=font(26, True), fill=TERMINAL)
                draw.text((bx + 20, y + 160), f"{best.games} 局 · 精锐 {best.elite} 次", font=font(14), fill=DIM)
        else:
            draw.text((72, y + 100), "本赛季还没有阵容记录", font=font(18), fill=DIM)
        y += 230 + 24

        self._section(draw, y, "出场最多", f"前 {len(grid)} 名")
        y += 44
        tile_w = (width - 80 - 4 * 12) / 5
        peak = grid[0].games if grid else 1
        for i, op in enumerate(grid):
            x0 = 40 + (i % 5) * (tile_w + 12)
            y0 = y + (i // 5) * 214
            name = self._char_name(op.char_id)
            draw.rounded_rectangle((x0, y0, x0 + tile_w, y0 + 200), 12, fill=PANEL, outline=BORDER)
            draw.text((x0 + 14, y0 + 10), f"#{i + 1}", font=font(14, True), fill=GOLD if i < 3 else DIM)
            self._operator_face(img, draw, op.char_id, name, int(x0 + tile_w / 2 - 32), y0 + 16, 64)
            draw.text((x0 + tile_w / 2, y0 + 100), cut(draw, name, font(17, True), tile_w - 20), font=font(17, True), fill=TEXT, anchor="mm")
            draw.text((x0 + tile_w / 2, y0 + 124), f"{op.games} 局 · 胜率 {pct(op.win_rate)}", font=font(14), fill=DIM, anchor="mm")
            bar_w = tile_w - 40
            draw.rounded_rectangle((x0 + 20, y0 + 142, x0 + 20 + bar_w, y0 + 148), 3, fill=DIVIDER)
            draw.rounded_rectangle((x0 + 20, y0 + 142, x0 + 20 + max(6, bar_w * op.games / peak), y0 + 148), 3, fill=GOLD)
            top_items = op.items.most_common(2)
            start = x0 + tile_w / 2 - (len(top_items) * 44 - 8) / 2
            for j, (item_id, _) in enumerate(top_items):
                self._item_icon(img, draw, item_id, int(start + j * 44), y0 + 158, 36)
        if not grid:
            draw.text((64, y + 20), "暂无", font=font(17), fill=DIM)
        self._footer(draw, img, height - 62)
        return _png(img)
