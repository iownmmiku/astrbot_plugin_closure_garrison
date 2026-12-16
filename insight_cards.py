"""战绩分析 / 拿手阵容 / 博士名片 / 卫戍百科四张卡，沿用 cards 的卫戍官方风格和页眉表情。"""

from __future__ import annotations

from PIL import Image

from . import analysis, emote, gamedata, wiki
from .bonds import core_bonds
from .cards import MEDALS, WeishuCards, pct
from .render_support import wrap_text
from .renderer import (
    BG,
    BORDER,
    BORDER_HI,
    DIM,
    DIVIDER,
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
    _circle,
    _png,
    cut,
    font,
    text_w,
)

TABLE_ROWS = 8  # 分队 / 盟约表最多列几行
STAT_X = (410, 530, 650, 770, 880, 990)  # 百科「合成等级」表里数值各列的位置


def signed_avg(value: float) -> str:
    return f"{value:+.1f}" if abs(value) >= 0.05 else "0"


def change_color(value: float):
    return GREEN if value > 0.05 else RED if value < -0.05 else DIM


class GarrisonCards(WeishuCards):
    def core(self, record) -> tuple[str, ...]:
        return core_bonds(record, self.bonds, self.chars, self.version)

    def _measure(self) -> Draw:
        return Draw(Image.new("RGB", (8, 8)))

    def _tag(self, draw, x, y, text, color):
        """名字后面的小标签（最拿手 / 最坑）。"""
        f = font(14, True)
        w = text_w(draw, text, f) + 16
        draw.rounded_rectangle((x, y, x + w, y + 24), 12, fill=color)
        draw.text((x + 8, y + 3), text, font=f, fill=BG)
        return w

    def _empty(self, draw, y, width, text) -> int:
        draw.rounded_rectangle((40, y, width - 40, y + 80), 12, fill=PANEL, outline=BORDER)
        draw.text((64, y + 28), text, font=font(18), fill=DIM)
        return 80

    # ---------- 战绩分析 ----------
    def _perf_table(self, img, draw, y, perfs, best, worst, icon, name, extra_head, extra_text) -> int:
        width, row_h = img.width, 52
        height = 44 + len(perfs) * row_h + 8
        draw.rounded_rectangle((40, y, width - 40, y + height), 12, fill=PANEL, outline=BORDER)
        for label, hx in (("名称", 64), ("场次", 600), ("胜率", 690), (extra_head, 900), ("平均奖杯", 1030)):
            draw.text((hx, y + 14), label, font=font(15, True), fill=DIM)
        for i, perf in enumerate(perfs):
            ry = y + 44 + i * row_h
            draw.line((56, ry, width - 56, ry), fill=DIVIDER)
            tx = 64
            image = icon(perf.key, 34)
            if image is not None:
                img.paste(image, (60, ry + 9), image)
                tx = 106
            label = cut(draw, name(perf.key), font(18, True), 330)
            draw.text((tx, ry + 13), label, font=font(18, True), fill=TEXT)
            tag_x = tx + text_w(draw, label, font(18, True)) + 12
            if perf is best:
                self._tag(draw, tag_x, ry + 14, "最拿手", GOLD)
            elif perf is worst:
                self._tag(draw, tag_x, ry + 14, "最坑", RED)
            draw.text((600, ry + 14), str(perf.games), font=font(18, True), fill=GOLD_HI)
            draw.rounded_rectangle((690, ry + 22, 820, ry + 30), 4, fill=DIVIDER)
            if perf.wins:
                draw.rounded_rectangle((690, ry + 22, 690 + max(8, 130 * perf.win_rate), ry + 30), 4, fill=GOLD)
            draw.text((830, ry + 14), pct(perf.win_rate), font=font(16), fill=TEXT)
            draw.text((900, ry + 14), extra_text(perf), font=font(16), fill=TEXT)
            draw.text((1030, ry + 14), signed_avg(perf.avg_trophy), font=font(16, True), fill=change_color(perf.avg_trophy))
        return height

    def render_analysis_card(self, player, records, scope_label: str) -> bytes:
        info = analysis.summary(records)
        bands = analysis.performance(records, analysis.band_keys)
        bonds = analysis.performance(records, analysis.bond_keys)
        ops = analysis.performance(records, analysis.operator_keys)
        shown_bands, shown_bonds, shown_ops = bands[:TABLE_ROWS], bonds[:TABLE_ROWS], ops[:10]
        # 只在卡上列出来的里面评最拿手 / 最坑，免得标签指向卡上没有的人
        band_best, band_worst = analysis.best_and_worst(shown_bands)
        bond_best, bond_worst = analysis.best_and_worst(shown_bonds)
        op_best, op_worst = analysis.best_and_worst(shown_ops)
        rounds = analysis.average_round(records)
        avg_trophy = sum(map(analysis.trophy_delta, records)) / len(records) if records else 0.0

        width = 1200
        table_h = lambda rows: 44 + (44 + len(rows) * 52 + 8 if rows else 80) + 24  # noqa: E731
        op_h = 44 + (((len(shown_ops) + 4) // 5) * 200 if shown_ops else 80) + 24
        body = 254 + 24 + table_h(shown_bands) + table_h(shown_bonds) + op_h if records else 80 + 24
        height = 172 + 18 + 104 + body + 50 + 80
        img, draw = self._canvas(width, height)
        mood = emote.for_rate(info["win_rate"], info["total"])
        if band_best is not None:
            quip = f"最拿手的分队：{self.band_label(band_best.key)}"
        else:
            quip = emote.line(mood, f"{player.get('uid')}:analysis:{scope_label}:{info['total']}")
        self._header(
            img, draw, f"战绩分析 · {scope_label} · {self.season_label()}",
            f"胜率 {pct(info['win_rate'])}" if records else "战绩分析", GOLD_HI, mood=mood, quip=quip,
        )
        y = 172 + 18
        self._player_line(img, draw, y, player, f"{scope_label} · {info['total']} 局", width)
        y += 104
        if not records:
            self._empty(draw, y, width, "这个范围里还没有对局，换个模式或时间段试试")
            self._footer(draw, img, height - 62)
            return _png(img)

        tiles = (
            ("场次", str(info["total"]), f"成功 {info['wins']} · 中断 {info['losses']}", TEAL),
            ("胜率", pct(info["win_rate"]), f"最长 {info['longest_win_streak']} 连胜", GREEN),
            ("平均回合", f"{rounds:.1f}" if rounds is not None else "—", "每局到达的回合数", GOLD),
            ("平均击杀", f"{info['avg_kills']:.0f}", f"最高 {info['max_kills']}", RED),
            ("平均奖杯", signed_avg(avg_trophy), "每局奖杯变化", GOLD),
            ("平均时长", f"{info['avg_duration'] / 60:.1f} 分",
             f"不含中途离开的 {info['long_games']} 局" if info["long_games"] else "从开局到结算", TEAL),
        )
        tile_w = (width - 80 - 2 * 14) / 3
        for i, (label, value, sub, color) in enumerate(tiles):
            x0 = 40 + (i % 3) * (tile_w + 14)
            y0 = y + (i // 3) * 134
            draw.rounded_rectangle((x0, y0, x0 + tile_w, y0 + 120), 12, fill=PANEL, outline=BORDER)
            draw.rectangle((x0, y0, x0 + tile_w, y0 + 4), fill=color)
            draw.text((x0 + 20, y0 + 16), label, font=font(16), fill=DIM)
            draw.text((x0 + 20, y0 + 40), value, font=font(34, True), fill=GOLD_HI if color == GOLD else TEXT)
            draw.text((x0 + 20, y0 + 88), sub, font=font(14), fill=color)
        y += 254 + 24

        note = f"至少 {analysis.STEADY_GAMES} 局才参与评选"
        self._section(draw, y, "分队表现", note)
        y += 44
        if shown_bands:
            y += self._perf_table(
                img, draw, y, shown_bands, band_best, band_worst, self._band_icon, self.band_label, "平均回合",
                lambda p: f"{p.avg_round:.1f}" if p.avg_round is not None else "—",
            )
        else:
            y += self._empty(draw, y, width, "没有分队记录")
        y += 24
        self._section(draw, y, "盟约表现", "按激活过这个盟约的局统计")
        y += 44
        if shown_bonds:
            y += self._perf_table(
                img, draw, y, shown_bonds, bond_best, bond_worst, self._bond_icon, self.bond_name, "平均层数",
                lambda p: f"{p.avg_extra:.0f} 层",
            )
        else:
            y += self._empty(draw, y, width, "没有激活过盟约")
        y += 24

        self._section(draw, y, "干员表现", f"出场最多的 {len(shown_ops)} 名")
        y += 44
        if not shown_ops:
            self._empty(draw, y, width, "没有阵容记录")
        tile_w = (width - 80 - 4 * 12) / 5
        for i, op in enumerate(shown_ops):
            x0 = 40 + (i % 5) * (tile_w + 12)
            y0 = y + (i // 5) * 200
            ring = GOLD if op is op_best else RED if op is op_worst else BORDER_HI
            draw.rounded_rectangle((x0, y0, x0 + tile_w, y0 + 188), 12, fill=PANEL, outline=ring, width=2 if ring != BORDER_HI else 1)
            name = self._char_name(op.key)
            self._operator_face(img, draw, op.key, name, int(x0 + tile_w / 2 - 32), y0 + 16, 64, ring=ring)
            draw.text((x0 + tile_w / 2, y0 + 100), cut(draw, name, font(17, True), tile_w - 20), font=font(17, True), fill=TEXT, anchor="mm")
            draw.text((x0 + tile_w / 2, y0 + 126), f"{op.games} 局 · 胜率 {pct(op.win_rate)}", font=font(14), fill=DIM, anchor="mm")
            tag = "最拿手" if op is op_best else "最坑" if op is op_worst else f"精锐 {op.extra} 次"
            color = GOLD_HI if op is op_best else RED if op is op_worst else DIM
            draw.text((x0 + tile_w / 2, y0 + 154), tag, font=font(14, True), fill=color, anchor="mm")
        y += op_h - 44
        draw.text((48, y), "胜率按森空岛记录的「模拟成功」计算；平均奖杯是每局结算前后的差", font=font(14), fill=DIM)
        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 拿手阵容 ----------
    def _bond_title(self, img, draw, x, y, bond_ids, max_x) -> None:
        for j, bond_id in enumerate(bond_ids):
            if j:
                draw.text((x, y + 4), "+", font=font(22, True), fill=DIM)
                x += 28
            icon = self._bond_icon(bond_id, 34)
            if icon is not None:
                img.paste(icon, (x, y), icon)
                x += 42
            name = cut(draw, self.bond_name(bond_id), font(22, True), max(40, max_x - x))
            draw.text((x, y + 2), name, font=font(22, True), fill=GOLD_HI)
            x += text_w(draw, name, font(22, True)) + 14

    def render_lineup_card(self, player, lineups, scope_label: str, total: int) -> bytes:
        width, panel_h = 1200, 300
        height = 172 + 18 + 104 + (len(lineups) * (panel_h + 18) if lineups else 104) + 40 + 80
        img, draw = self._canvas(width, height)
        top = lineups[0] if lineups else None
        mood = "call" if top is None else "playingcool" if top.win_rate >= 0.6 else "thinking"
        quip = (
            f"最常赢的是 {' + '.join(self.bond_name(b) for b in top.bonds)}" if top and top.wins
            else emote.line(mood, f"{player.get('uid')}:lineup:{total}")
        )
        self._header(
            img, draw, f"拿手阵容 · {scope_label} · {self.season_label()}",
            f"{len(lineups)} 套阵容" if lineups else "拿手阵容", GOLD_HI, mood=mood, quip=quip,
        )
        y = 172 + 18
        self._player_line(img, draw, y, player, f"{scope_label} · {total} 局", width)
        y += 104
        if not lineups:
            self._empty(draw, y, width, "还归类不出阵容：这个范围里的对局没有激活盟约的记录")
            y += 104
        for i, lineup in enumerate(lineups):
            draw.rounded_rectangle((40, y, width - 40, y + panel_h), 14, fill=PANEL, outline=BORDER)
            medal = MEDALS[i] if i < len(MEDALS) else GOLD
            draw.rectangle((40, y, width - 40, y + 4), fill=medal)
            draw.ellipse((60, y + 22, 100, y + 62), fill=medal)
            draw.text((80, y + 42), str(i + 1), font=font(22, True), fill=BG, anchor="mm")
            stats = f"胜 {lineup.wins} / {lineup.games} 局 · 胜率 {pct(lineup.win_rate)} · 平均奖杯 {signed_avg(lineup.avg_trophy)}"
            stats_w = text_w(draw, stats, font(17))
            draw.text((width - 64 - stats_w, y + 30), stats, font=font(17), fill=TERMINAL)
            self._bond_title(img, draw, 116, y + 24, lineup.bonds, width - 90 - stats_w)
            draw.line((60, y + 80, width - 60, y + 80), fill=DIVIDER)
            basis = "赢下的局里" if lineup.wins else "这些局里"
            draw.text((64, y + 92), f"核心干员（{basis}出场次数）", font=font(15), fill=DIM)
            for j, (char_id, count) in enumerate(lineup.operators.most_common(8)):
                ox = 64 + j * 134
                name = self._char_name(char_id)
                self._operator_face(img, draw, char_id, name, ox + 30, y + 120, 62)
                draw.text((ox + 61, y + 200), cut(draw, name, font(15, True), 124), font=font(15, True), fill=TEXT, anchor="mm")
                draw.text((ox + 61, y + 222), f"{count} 次", font=font(13), fill=DIM, anchor="mm")
            draw.text((64, y + 254), "常配装备", font=font(15), fill=DIM)
            for j, (item_id, _) in enumerate(lineup.items.most_common(4)):
                ix = 150 + j * 180
                self._item_icon(img, draw, item_id, ix, y + 244, 40)
                draw.text((ix + 48, y + 254), cut(draw, self._item_name(item_id), font(15, True), 124), font=font(15, True), fill=TEAL)
            band = lineup.bands.most_common(1)
            if band:
                text = f"常用分队 {self.band_label(band[0][0])}"
                draw.text((width - 64 - text_w(draw, cut(draw, text, font(15), 330), font(15)), y + 254),
                          cut(draw, text, font(15), 330), font=font(15), fill=GOLD_HI)
            y += panel_h + 18
        draw.text((48, y + 4), "按每局档位最高、其次层数最多的两个激活盟约归类；不足 2 局的排在后面", font=font(14), fill=DIM)
        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 博士名片 ----------
    def _chip_rows(self, labels, max_w, size=17) -> int:
        measure, f = self._measure(), font(size, True)
        rows, x = 1, 0
        for label in labels:
            w = text_w(measure, label, f) + 52
            if x and x + w > max_w:
                rows, x = rows + 1, 0
            x += w + 10
        return rows if labels else 0

    def render_profile_card(self, player, records) -> bytes:
        info = analysis.summary(records)
        ops = analysis.performance(records, analysis.operator_keys)
        bands = analysis.performance(records, analysis.band_keys)
        favorite = ops[0] if ops else None
        band = analysis.best_and_worst(bands)[0] or (bands[0] if bands else None)
        lineup = next(iter(analysis.lineups(records, self.core, limit=1)), None)
        earned = [a for a in analysis.achievements(records, self.boss_names) if a.earned]
        labels = [a.name for a in earned]
        chip_h = max(1, self._chip_rows(labels, 1080)) * 48
        width = 1200
        height = 172 + 24 + 300 + 24 + 230 + 24 + 44 + chip_h + 30 + 80
        img, draw = self._canvas(width, height)
        mood = "respect" if len(earned) >= 6 else emote.for_rate(info["win_rate"], info["total"])
        self._header(
            img, draw, f"博士名片 · {self.season_label()}", f"奖杯 {info['current_trophy']}", GOLD_HI,
            mood=mood, quip=emote.line(mood, f"{player.get('uid')}:card:{info['total']}"),
        )
        y = 172 + 24
        draw.rounded_rectangle((40, y, width - 40, y + 300), 16, fill=PANEL, outline=BORDER_HI)
        draw.rectangle((40, y, 48, y + 300), fill=GOLD)
        avatar = self._asset(player.get("avatar_url"))
        if avatar is not None:
            face = _circle(avatar, 180)
            img.paste(face, (84, y + 60), face)
            draw.ellipse((82, y + 58, 266, y + 242), outline=GOLD, width=3)
        else:
            draw.ellipse((84, y + 60, 264, y + 240), fill=PANEL2, outline=GOLD, width=3)
            draw.text((174, y + 150), (player.get("nickname") or "博")[:1], font=font(72, True), fill=GOLD_HI, anchor="mm")
        draw.text((310, y + 34), cut(draw, player.get("nickname") or "博士", font(40, True), 820), font=font(40, True), fill=TEXT)
        draw.text((312, y + 92), f"UID {player.get('uid', '')} · {player.get('channel', '官服')} · {self.season_label()}",
                  font=font(17), fill=DIM)
        facts = (
            ("当前奖杯", str(info["current_trophy"])),
            ("赛季最高", str(info["best_trophy"])),
            ("胜率", pct(info["win_rate"])),
            ("场次", str(info["total"])),
        )
        for i, (label, value) in enumerate(facts):
            fx = 312 + i * 205
            draw.text((fx, y + 142), label, font=font(16), fill=DIM)
            draw.text((fx, y + 168), value, font=font(38, True), fill=GOLD_HI if i < 2 else TEXT)
        streak = f"当前 {info['streak']} 连{'胜' if info['streak_win'] else '败'}" if info["streak"] >= 2 else ""
        line = f"最长 {info['longest_win_streak']} 连胜 · Boss 击杀 {info['boss_kills']} · 总击杀 {info['total_kills']}"
        draw.text((312, y + 240), line + (f" · {streak}" if streak else ""), font=font(16), fill=TERMINAL)
        y += 300 + 24

        tile_w = (width - 80 - 2 * 16) / 3
        titles = ("本命干员", "拿手分队", "拿手阵容")
        for i, title in enumerate(titles):
            x0 = 40 + i * (tile_w + 16)
            draw.rounded_rectangle((x0, y, x0 + tile_w, y + 230), 14, fill=PANEL, outline=BORDER)
            draw.rectangle((x0, y, x0 + tile_w, y + 4), fill=GOLD)
            draw.text((x0 + 20, y + 16), title, font=font(16), fill=DIM)
        x0 = 40
        if favorite:
            name = self._char_name(favorite.key)
            self._operator_face(img, draw, favorite.key, name, int(x0 + tile_w / 2 - 48), y + 48, 96)
            draw.text((x0 + tile_w / 2, y + 168), cut(draw, name, font(22, True), tile_w - 30), font=font(22, True), fill=TEXT, anchor="mm")
            draw.text((x0 + tile_w / 2, y + 200), f"{favorite.games} 局 · 胜率 {pct(favorite.win_rate)}", font=font(15), fill=GOLD_HI, anchor="mm")
        else:
            draw.text((x0 + tile_w / 2, y + 120), "暂无", font=font(18), fill=DIM, anchor="mm")
        x0 = 40 + tile_w + 16
        if band:
            icon = self._band_icon(band.key, 88)
            if icon is not None:
                img.paste(icon, (int(x0 + tile_w / 2 - 44), y + 52), icon)
            label = self.band_label(band.key)
            draw.text((x0 + tile_w / 2, y + 168), cut(draw, label, font(20, True), tile_w - 30), font=font(20, True), fill=TEXT, anchor="mm")
            draw.text((x0 + tile_w / 2, y + 200), f"{band.games} 局 · 胜率 {pct(band.win_rate)}", font=font(15), fill=GOLD_HI, anchor="mm")
        else:
            draw.text((x0 + tile_w / 2, y + 120), "暂无", font=font(18), fill=DIM, anchor="mm")
        x0 = 40 + 2 * (tile_w + 16)
        if lineup:
            for j, bond_id in enumerate(lineup.bonds):
                by = y + 54 + j * 52
                icon = self._bond_icon(bond_id, 40)
                if icon is not None:
                    img.paste(icon, (int(x0 + 24), by), icon)
                draw.text((x0 + 76, by + 6), cut(draw, self.bond_name(bond_id), font(21, True), tile_w - 100), font=font(21, True), fill=GOLD_HI)
            draw.text((x0 + tile_w / 2, y + 200), f"胜 {lineup.wins} / {lineup.games} 局", font=font(15), fill=GOLD_HI, anchor="mm")
        else:
            draw.text((x0 + tile_w / 2, y + 120), "暂无", font=font(18), fill=DIM, anchor="mm")
        y += 230 + 24

        self._section(draw, y, "已获得成就", f"{len(earned)} / {len(analysis.achievements([], {}))}")
        y += 44
        if labels:
            self._chips(img, draw, 40, y, labels, width - 40)
        else:
            draw.text((48, y + 8), "还没有获得成就，多打几局吧", font=font(17), fill=DIM)
        self._footer(draw, img, height - 62)
        return _png(img)

    # ---------- 卫戍百科 ----------
    @staticmethod
    def _wrap_blocks(measure, blocks, width) -> list[tuple[str, list[tuple[str, str]]]]:
        """[(标签, [(文字, 种类)])] 按宽度折行；种类 name 是天赋名，其余是正文。"""
        x0 = 150 if any(label for label, _ in blocks) else 70
        wrapped = []
        for label, items in blocks:
            lines = []
            for text, kind in items:
                lines += [(line, kind) for line in wrap_text(measure, text, font(18, kind == "name"), width - 70 - x0)]
            wrapped.append((label, lines))
        return wrapped

    @staticmethod
    def _blocks_height(blocks) -> int:
        return 36 + sum(len(lines) for _, lines in blocks) * 30 + 16 * max(0, len(blocks) - 1)

    def _draw_blocks(self, draw, y, width, blocks) -> int:
        """左边一列标签（普通 / 精锐），右边折好行的文字；返回占的高度。"""
        box_h = self._blocks_height(blocks)
        draw.rounded_rectangle((40, y, width - 40, y + box_h), 12, fill=PANEL, outline=BORDER)
        x0 = 150 if any(label for label, _ in blocks) else 70
        cy = y + 18
        for i, (label, lines) in enumerate(blocks):
            if i:
                draw.line((56, cy + 4, width - 56, cy + 4), fill=DIVIDER)
                cy += 16
            if label:
                draw.text((70, cy), label, font=font(18, True), fill=GOLD_HI)
            for j, (line, kind) in enumerate(lines):
                draw.text((x0, cy + j * 30), line, font=font(18, kind == "name"), fill=TEAL if kind == "name" else TEXT)
            cy += len(lines) * 30
        return box_h

    def render_wiki_card(
        self, entry: wiki.Entry, rows: list[dict] | None = None, effects: list[tuple[str, list[str]]] | None = None
    ) -> bytes:
        """rows：干员「合成等级」每一行（gamedata.rows 的结果，带游戏数据里的数值、天赋和卫戍效果）；
        不给就只用森空岛的精英阶段和等级。effects：装备、盟约、分队从游戏数据补的效果（gamedata.effect_blocks）。"""
        width = 1200
        measure = self._measure()
        body_f = font(18)
        sections = [(title, [line for para in body.split("\n") for line in wrap_text(measure, para, body_f, width - 140)])
                    for title, body in wiki.texts(entry.data)]
        data = entry.data
        members = wiki.bond_members(self.resource, entry.id) if entry.kind == "bond" else []
        own_bonds = wiki.char_bonds(self.resource, data) if entry.kind == "char" else []
        traits = (rows if rows is not None else gamedata.rows(data.get("traits"), None)) if entry.kind == "char" else []
        stat_labels = next(([label for label, _ in row["stats"]] for row in traits if row["stats"]), [])[:len(STAT_X)]
        effect_title = "卫戍效果" if entry.kind == "char" else "效果"
        effect_rows = [(row["label"], row["effect"]) for row in traits if row["effect"]] if entry.kind == "char" else (effects or [])
        effects = self._wrap_blocks(measure, [(label, [(line, "body") for line in lines]) for label, lines in effect_rows], width)
        with_talents = [row for row in traits if row["talents"]]
        if with_talents and all(row["talents"] == with_talents[0]["talents"] for row in with_talents):
            with_talents = [{"label": "", "talents": with_talents[0]["talents"]}]  # 各档天赋一样就只写一遍
        talents = self._wrap_blocks(
            measure,
            [(row["label"], [item for name, desc in row["talents"] for item in ((name, "name"), (desc, "body"))])
             for row in with_talents],
            width,
        )

        height = 172 + 24 + 150 + 24
        height += sum(44 + len(lines) * 30 + 36 + 24 for _, lines in sections)
        if effects:
            height += 44 + self._blocks_height(effects) + 24
        if traits:
            height += 44 + 44 + len(traits) * 48 + 8 + (34 if stat_labels else 0) + 24
        if talents:
            height += 44 + self._blocks_height(talents) + 24
        if own_bonds:
            height += 44 + max(1, self._chip_rows([b.get("name") or "" for b in own_bonds], width - 80)) * 48 + 24
        if members:
            height += 44 + ((len(members) + 5) // 6) * 150 + 24
        if not (sections or traits or own_bonds or members or effects):
            height += 80 + 24
        height += 80
        img, draw = self._canvas(width, height)
        kind = wiki.KINDS[entry.kind]
        self._header(
            img, draw, f"卫戍百科 · {kind} · {self.season_label()}", cut(draw, entry.name, font(19, True), 240), GOLD_HI,
            mood="thinking", quip=emote.line("thinking", f"wiki:{entry.kind}:{entry.id}"),
        )
        y = 172 + 24
        draw.rounded_rectangle((40, y, width - 40, y + 150), 14, fill=PANEL, outline=BORDER_HI)
        draw.rectangle((40, y, 46, y + 150), fill=GOLD)
        icon = None
        if entry.kind == "bond":
            icon = self._bond_icon(entry.id, 100)
        elif entry.kind == "band":
            icon = self._band_icon(entry.id, 100)
        if entry.kind == "char":
            self._operator_face(img, draw, entry.id, entry.name, 70, y + 25, 100)
        elif entry.kind == "item":
            self._item_icon(img, draw, entry.id, 70, y + 25, 100)
        elif icon is not None:
            img.paste(icon, (70, y + 25), icon)
        else:
            draw.rounded_rectangle((70, y + 25, 170, y + 125), 18, fill=PANEL2, outline=BORDER)
            draw.text((120, y + 75), entry.name[:1], font=font(40, True), fill=GOLD_HI, anchor="mm")
        draw.text((200, y + 30), cut(draw, entry.name, font(34, True), width - 280), font=font(34, True), fill=TEXT)
        sub = [kind]
        if entry.kind == "bond":
            if wiki._number(data.get("activeCount")):
                sub.append(f"{wiki._number(data.get('activeCount'))} 人起效")
            if members:
                sub.append(f"{len(members)} 名干员")
        elif entry.kind == "char":
            if wiki._number(data.get("shopLevel")):
                sub.append(f"{wiki._number(data.get('shopLevel'))} 阶")
            if own_bonds:
                sub.append("盟约 " + "、".join(b.get("name") or "" for b in own_bonds))
        elif entry.kind == "band" and data.get("initiatorName"):
            sub.append(f"发起人 {data.get('initiatorName')}")
        draw.text((202, y + 88), cut(draw, " · ".join(sub), font(18), width - 280), font=font(18), fill=DIM)
        y += 150 + 24

        for title, lines in sections:
            self._section(draw, y, title)
            y += 44
            box_h = len(lines) * 30 + 36
            draw.rounded_rectangle((40, y, width - 40, y + box_h), 12, fill=PANEL, outline=BORDER)
            for j, line in enumerate(lines):
                draw.text((70, y + 18 + j * 30), line, font=body_f, fill=TEXT)
            y += box_h + 24
        if effects:
            self._section(draw, y, effect_title)
            y += 44
            y += self._draw_blocks(draw, y, width, effects) + 24
        if traits:
            self._section(draw, y, "合成等级" + (" · 数值" if stat_labels else ""))
            y += 44
            box_h = 44 + len(traits) * 48 + 8 + (34 if stat_labels else 0)
            draw.rounded_rectangle((40, y, width - 40, y + box_h), 12, fill=PANEL, outline=BORDER)
            columns = (70, 180, 300) if stat_labels else (70, 300, 500)
            for label, hx in zip(("状态", "精英阶段", "等级", *stat_labels), (*columns, *STAT_X)):
                draw.text((hx, y + 14), label, font=font(15, True), fill=DIM)
            for j, row in enumerate(traits):
                ry = y + 44 + j * 48
                draw.line((56, ry, width - 56, ry), fill=DIVIDER)
                draw.text((columns[0], ry + 12), row["label"], font=font(18, True), fill=GOLD_HI)
                draw.text((columns[1], ry + 12), f"精英 {row['phase']}", font=font(17), fill=TEXT)
                draw.text((columns[2], ry + 12), f"{row['level']} 级", font=font(17), fill=TEXT)
                values = dict(row["stats"])
                for label, hx in zip(stat_labels, STAT_X):
                    draw.text((hx, ry + 12), values.get(label, "—"), font=font(17, True), fill=TEXT)
            if stat_labels:
                note = "数值按这一档的精英阶段和等级计算" + ("，含模组属性" if any(row["module"] for row in traits) else "")
                draw.text((70, y + box_h - 34), note + "；不含信赖、潜能，以及对局里盟约和装备的加成", font=font(14), fill=DIM)
            y += box_h + 24
        if talents:
            self._section(draw, y, "天赋")
            y += 44
            y += self._draw_blocks(draw, y, width, talents) + 24
        if own_bonds:
            self._section(draw, y, "所属盟约")
            y += 44
            x = 40
            for bond in own_bonds:
                name = bond.get("name") or bond.get("bondId") or ""
                w = text_w(draw, name, font(17, True)) + 58
                if x > 40 and x + w > width - 40:
                    x, y = 40, y + 48
                draw.rounded_rectangle((x, y, x + w, y + 42), 10, fill=PANEL2, outline=BORDER_HI)
                icon = self._bond_icon(bond.get("bondId"), 28)
                if icon is not None:
                    img.paste(icon, (x + 8, y + 7), icon)
                draw.text((x + 42, y + 9), name, font=font(17, True), fill=GOLD_HI)
                x += w + 10
            y += 48 + 24
        if members:
            self._section(draw, y, "盟约干员", f"{len(members)} 名")
            y += 44
            tile_w = (width - 80 - 5 * 10) / 6
            for j, char in enumerate(members):
                x0 = 40 + (j % 6) * (tile_w + 10)
                y0 = y + (j // 6) * 150
                draw.rounded_rectangle((x0, y0, x0 + tile_w, y0 + 140), 12, fill=PANEL, outline=BORDER)
                char_id, name = char.get("charId"), char.get("name") or ""
                self._operator_face(img, draw, char_id, name, int(x0 + tile_w / 2 - 32), y0 + 12, 64)
                draw.text((x0 + tile_w / 2, y0 + 96), cut(draw, name, font(16, True), tile_w - 16), font=font(16, True), fill=TEXT, anchor="mm")
                level = wiki._number(char.get("shopLevel"))
                draw.text((x0 + tile_w / 2, y0 + 120), f"{level} 阶" if level else "", font=font(13), fill=DIM, anchor="mm")
            y += ((len(members) + 5) // 6) * 150 + 24
        if not (sections or traits or own_bonds or members or effects):
            self._empty(draw, y, width, "森空岛的资料里没有这一项的说明文字")
        uses_gamedata = effects or talents or stat_labels
        self._footer(draw, img, height - 62, "森空岛 · ArknightsGameData" if uses_gamedata else "森空岛 · 卫戍协议战绩接口")
        return _png(img)
