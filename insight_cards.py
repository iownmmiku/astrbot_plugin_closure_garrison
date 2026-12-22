"""可露希尔终端的战绩分析、拿手阵容、博士名片和百科。"""

from __future__ import annotations

import re

from . import analysis, emote, gamedata, wiki
from .bonds import core_bonds
from .cards import WeishuCards, pct
from .render_support import wrap_text
from .renderer import font, text_w
from .terminal_ui import (
    ALT,
    BLUE,
    CYAN,
    DIM,
    GOLD,
    INK,
    LINE,
    MINT,
    NIGHT,
    PANEL,
    PAPER,
    RANKS,
    ROSE,
    WHITE,
    Sheet,
    glint,
)


def signed_avg(value: float) -> str:
    return f"{value:+.1f}" if abs(value) >= 0.05 else "0"


def change_color(value: float):
    return MINT if value > 0.05 else ROSE if value < -0.05 else DIM


class GarrisonCards(WeishuCards):
    def core(self, record) -> tuple[str, ...]:
        return core_bonds(record, self.bonds, self.chars, self.version)

    def _perf_table(self, p, perfs, icon, name, *, bonds=False):
        if not perfs:
            p.note("没有激活过盟约" if bonds else "没有分队记录")
            return
        best, worst = analysis.best_and_worst(perfs)
        p.heads(
            [
                (64, "名称"),
                (526, "场次"),
                (648, "胜率"),
                (873, "平均层数" if bonds else "平均回合"),
                (1021, "平均奖杯"),
            ]
        )
        for i, v in enumerate(perfs):
            p.stripe(i, 70)
            p.blit(icon(v.key, 54), 54, 8, 54)
            p.t(126, 35, name(v.key), 23, w=278)
            if v is best or v is worst:
                p.rect(413, 17, 89, 36, GOLD if v is best else ROSE)
                p.t(457, 35, "最拿手" if v is best else "最坑", 20, NIGHT, a="m", bold=900)
            p.t(548, 35, v.games, 23, w=86, a="m")
            p.rect(612, 29, 126, 12, LINE)
            p.rect(612, 29, round(126 * v.win_rate), 12, CYAN if not bonds else GOLD)
            p.t(831, 35, pct(v.win_rate), 22, WHITE, 88, "r")
            extra = (
                f"{v.avg_extra:.0f} 层" if bonds else f"{v.avg_round:.1f}" if v.avg_round is not None else "—"
            )
            p.t(912, 35, extra, 22, w=123, a="m")
            p.t(1063, 35, signed_avg(v.avg_trophy), 24, change_color(v.avg_trophy), 141, "m")

    def render_analysis_card(self, player, records, scope_label: str) -> bytes:
        info = analysis.summary(records)
        bands = analysis.performance(records, analysis.band_keys)[:8]
        bonds = analysis.performance(records, analysis.bond_keys)[:8]
        ops = analysis.performance(records, analysis.operator_keys)[:10]
        best = analysis.best_and_worst(bands)[0]
        mood = emote.for_rate(info["win_rate"], info["total"])
        quip = (
            f"最拿手的分队  {self.band_label(best.key)}"
            if best
            else emote.line(mood, f"{player.get('uid')}:analysis:{scope_label}:{info['total']}")
        )
        p = Sheet(self, "数据分析   /   ANALYSIS")
        p.header("战绩分析", scope_label, mood, quip)
        p.identity(player, f"{len(records)} 局    /    胜率  {pct(info['win_rate'])}" if records else "")
        if not records:
            p.note("这个范围里还没有对局，换个模式或时间段试试")
            return p.finish()
        rounds = analysis.average_round(records)
        avg = sum(map(analysis.trophy_delta, records)) / len(records)
        p.facts(
            [
                ("平均回合", f"{rounds:.1f}" if rounds is not None else "—"),
                ("平均击杀", f"{info['avg_kills']:.0f}"),
                ("平均奖杯", signed_avg(avg)),
                ("平均时长", f"{info['avg_duration'] / 60:.1f} 分"),
            ]
        )
        if info["long_games"]:
            p.note(f"平均时长不含中途离开的 {info['long_games']} 局")
        p.row(91, PANEL)
        p.t(46, 30, f"成功  {info['wins']} 局", 23, MINT)
        p.t(
            600,
            30,
            f"最长  {info['longest_win_streak']} 连胜     /     最高击杀  {info['max_kills']}",
            22,
            DIM,
            610,
            "m",
        )
        p.t(1155, 30, f"中断  {info['losses']} 局", 23, ROSE, a="r")
        p.rect(46, 60, 1108, 10, ROSE)
        p.rect(46, 60, round(1108 * info["win_rate"]), 10, MINT)
        p.section("分队表现", f"至少 {analysis.STEADY_GAMES} 局才参与评选")
        self._perf_table(p, bands, self._band_icon, self.band_label)
        p.section("盟约表现", "只统计激活过这个盟约的对局")
        self._perf_table(p, bonds, self._bond_icon, self.bond_name, bonds=True)
        p.section("干员表现", f"出场最多的 {len(ops)} 名    /    场次与胜率")
        if not ops:
            p.note("没有阵容记录")
        best, worst = analysis.best_and_worst(ops)
        for start in range(0, len(ops), 5):
            p.row(269)
            for j, v in enumerate(ops[start : start + 5]):
                x = 40 + j * 226
                color = GOLD if v is best else ROSE if v is worst else CYAN
                p.tile(
                    x,
                    0,
                    216,
                    v.key,
                    self._char_name(v.key),
                    f"{v.games} 局   /   {pct(v.win_rate)}",
                    color=color,
                    h=142,
                )
                p.rect(x, 218, 216, 39, color if v in (best, worst) else PANEL)
                text = "最拿手" if v is best else "最坑" if v is worst else f"精锐 {v.extra} 次"
                p.t(x + 108, 237, text, 20, NIGHT if v in (best, worst) else DIM, 206, "m")
        p.note("胜率按森空岛记录的「模拟成功」计算。平均奖杯为每局结算前后奖杯变化的平均值。")
        return p.finish()

    def render_lineup_card(self, player, lineups, scope_label: str, total: int) -> bytes:
        top = lineups[0] if lineups else None
        mood = "call" if not top else "playingcool" if top.win_rate >= 0.6 else "thinking"
        quip = (
            f"最常赢的是 {' + '.join(self.bond_name(b) for b in top.bonds)}"
            if top and top.wins
            else emote.line(mood, f"{player.get('uid')}:lineup:{total}")
        )
        p = Sheet(self, "编队记录   /   SQUADS", style="air")
        p.header("拿手阵容", scope_label, mood, quip)
        p.identity(player, f"{total} 局    /    {len(lineups)} 套阵容")
        if not lineups:
            p.note("这个范围里的对局没有激活盟约的记录，还归类不出阵容。")
        for i, s in enumerate(lineups):
            color = RANKS[i] if i < len(RANKS) else CYAN
            p.row(142)
            p.rect(40, 21, 1120, 78, ALT)
            p.rect(40, 21, 87, 78, color)
            p.t(84, 59, f"{i + 1:02}", 38, NIGHT, 79, "m", 900)
            for j, b in enumerate(s.bonds):
                x = 151 + j * 263
                if j:
                    p.t(x - 32, 60, "+", 28, DIM)
                p.blit(self._bond_icon(b, 57), x, 31, 57)
                p.t(x + 68, 59, self.bond_name(b), 28, color, 153, bold=900)
            p.t(1136, 44, f"胜率  {pct(s.win_rate)}      {s.wins} 胜 / {s.games} 局", 25, WHITE, 449, "r")
            p.t(1136, 79, f"平均奖杯   {signed_avg(s.avg_trophy)}", 21, change_color(s.avg_trophy), 449, "r")
            p.t(45, 121, "核心干员   /   " + ("获胜局出场次数" if s.wins else "出场次数"), 19, DIM)
            band = s.bands.most_common(1)
            if band:
                p.t(1152, 121, f"常用分队    {self.band_label(band[0][0])}", 20, color, 645, "r")
            if s.operators:
                p.row(201)
                for j, (key, count) in enumerate(s.operators.most_common(8)):
                    p.tile(40 + j * 141, 5, 133, key, self._char_name(key), f"{count} 次", color=color, h=116)
            if s.items:
                p.row(79, PANEL)
                p.t(44, 39, "常配装备", 21, DIM)
                for j, (key, _) in enumerate(s.items.most_common(4)):
                    x = 171 + j * 249
                    p.item(key, x, 12, 55)
                    p.t(x + 66, 39, self._item_name(key), 21, MINT, 172)
        p.note("按激活盟约的档位、层数选取前两项归类。出现不足 2 局的阵容排在后面。")
        return p.finish()

    def render_profile_card(self, player, records) -> bytes:
        info = analysis.summary(records)
        ops = analysis.performance(records, analysis.operator_keys)
        bands = analysis.performance(records, analysis.band_keys)
        fav = ops[0] if ops else None
        band = analysis.best_and_worst(bands)[0] or (bands[0] if bands else None)
        lineup = next(iter(analysis.lineups(records, self.core, limit=1)), None)
        ach = analysis.achievements(records, self.boss_names)
        earned = [a for a in ach if a.earned]
        mood = "respect" if len(earned) >= 6 else emote.for_rate(info["win_rate"], info["total"])
        p = Sheet(self, "博士名片   /   DOCTOR ID", style="moon")
        p.header(
            player.get("nickname") or "博士",
            f"UID {player.get('uid', '')}     /     {player.get('channel', '官服')}",
            mood,
            emote.line(mood, f"{player.get('uid')}:card:{info['total']}"),
        )
        p.row(174, p.panel)
        p.face(player, 56, 20, 134, p.accent)
        for i, (title, v) in enumerate(
            [
                ("当前奖杯", info["current_trophy"]),
                ("赛季最高", info["best_trophy"]),
                ("胜率", pct(info["win_rate"])),
                ("场次", info["total"]),
            ]
        ):
            mid = 342 + 229 * i
            p.t(mid, 47, title, 23, p.dim, a="m")
            p.t(mid, 110, v, 53, p.accent if i < 2 else WHITE, 210, "m", 900)
        streak = (
            f"     /     当前 {info['streak']} 连{'胜' if info['streak_win'] else '败'}"
            if info["streak"] >= 2
            else ""
        )
        p.row(77)
        p.t(
            600,
            37,
            f"最长 {info['longest_win_streak']} 连胜     /     领袖击杀 {info['boss_kills']}     /     总击杀 {info['total_kills']}"
            + streak,
            24,
            p.accent,
            1100,
            "m",
        )
        p.row(254)
        for i, (title, v) in enumerate([("本命干员", fav), ("拿手分队", band), ("拿手阵容", lineup)]):
            x = 40 + 379 * i
            p.rect(x, 0, 362, 254, p.panel)
            p.rect(x, 0, 362, 6, "#ed464e")
            p.t(x + 18, 35, title, 23, p.accent)
            glint(p.d, x + 329, 34, 16, p.accent)
            if not v:
                p.t(x + 181, 130, "暂无", 23, DIM, a="m")
                continue
            if i == 2:
                for j, b in enumerate(v.bonds):
                    y = 91 + 62 * j
                    p.blit(self._bond_icon(b, 50), x + 34, y - 25, 50)
                    p.t(x + 103, y, self.bond_name(b), 25, w=245)
                detail = f"胜 {v.wins} / {v.games} 局"
            else:
                p.blit(p.avatar(v.key) if i == 0 else self._band_icon(v.key, 104), x + 129, 52, 104)
                p.t(
                    x + 181,
                    180,
                    self._char_name(v.key) if not i else self.band_label(v.key),
                    24,
                    WHITE,
                    334,
                    "m",
                    900,
                )
                detail = f"{v.games} 局    /    胜率 {pct(v.win_rate)}"
            p.t(x + 181, 223, detail, 21, p.accent, 332, "m")
        p.section("已获得成就", f"{len(earned)}  /  {len(ach)}")
        if not earned:
            p.note("还没有获得成就，多打几局吧")
        for start in range(0, len(earned), 5):
            p.row(62)
            for j, v in enumerate(earned[start : start + 5]):
                x = 40 + j * 226
                p.rect(x, 0, 216, 53, "#392932")
                glint(p.d, x + 23, 26, 14, p.accent)
                p.t(x + 45, 26, v.name, 21, p.accent, 160)
        return p.finish()

    @staticmethod
    def _paragraph(draw, text, face, width):
        """百分比、分数和数字序列不要在中间折行。"""
        line = ""
        for unit in re.findall(r"[+-]?\d+(?:\.\d+)?%?(?:/\d+(?:\.\d+)?%?)*|【[^】]{1,14}】|.", text):
            if line and text_w(draw, line + unit, face) > width:
                if unit in "。，、）】！？」" and len(line) > 1:
                    yield line[:-1]
                    line = line[-1]
                else:
                    yield line.rstrip()
                    line = ""
            if text_w(draw, unit, face) > width:
                *parts, unit = wrap_text(draw, unit, face, width)
                yield from parts
            line += unit
        if line:
            yield line

    @staticmethod
    def _article(p, title, blocks):
        """左侧档位列按需显示，正文与天赋名按实际字宽换行。"""
        p.section(title)
        labeled = any(key for key, _ in blocks)
        x = 204 if labeled else 69
        for i, (key, items) in enumerate(blocks):
            lines = []
            for text, is_name in items:
                for paragraph in text.split("\n"):
                    face = font(25, is_name)
                    width = 1130 - x
                    for line in GarrisonCards._paragraph(p.d, paragraph, face, width):
                        lines.append((line, is_name))
            if not lines:
                continue
            h = 39 * len(lines) + 42
            p.row(h)
            p.rect(40, 0, 1120, h - 2, PAPER if i % 2 == 0 else "#efedfd")
            p.rect(40, 0, 7, h - 2, BLUE if not i else "#de367e")
            if key:
                p.rect(62, 16, 119, 44, INK)
                p.t(121, 38, key, 22, GOLD, 108, "m", 900)
            for j, (line, is_name) in enumerate(lines):
                p.t(x, 39 + j * 39, line, 25, "#3736b0" if is_name else INK, bold=700 if is_name else 400)

    def render_wiki_card(
        self,
        entry: wiki.Entry,
        rows: list[dict] | None = None,
        effects: list[tuple[str, list[str]]] | None = None,
    ) -> bytes:
        kind = wiki.KINDS[entry.kind]
        data = entry.data
        char = entry.kind == "char"
        members = wiki.bond_members(self.resource, entry.id) if entry.kind == "bond" else []
        own = wiki.char_bonds(self.resource, data) if char else []
        traits = (rows if rows is not None else gamedata.rows(data.get("traits"), None)) if char else []
        labels = next(([key for key, _ in t["stats"]] for t in traits if t["stats"]), [])[:6]
        effects = [(v["label"], v["effect"]) for v in traits if v["effect"]] if char else (effects or [])
        talents = [v for v in traits if v["talents"]]
        if talents and all(v["talents"] == talents[0]["talents"] for v in talents):
            talents = [{"label": "", "talents": talents[0]["talents"]}]
        p = Sheet(self, f"卫戍百科   /   {kind}")
        icon = p.avatar(entry.id) if char else self._asset(data.get("iconUrl"))
        sub = [kind]
        if entry.kind == "bond":
            if wiki._number(data.get("activeCount")):
                sub.append(f"{wiki._number(data['activeCount'])} 人起效")
            if members:
                sub.append(f"{len(members)} 名干员")
        elif char:
            if wiki._number(data.get("shopLevel")):
                sub.append(f"{wiki._number(data['shopLevel'])} 阶")
            if own:
                sub.append("、".join(b.get("name") or "" for b in own))
        elif entry.kind == "band" and data.get("initiatorName"):
            sub.append(f"发起人  {data['initiatorName']}")
        elif entry.kind == "item" and wiki._number(data.get("shopLevel")):
            sub.append(f"{wiki._number(data['shopLevel'])} 阶")
        p.header(
            entry.name,
            "    /    ".join(sub),
            "thinking",
            emote.line("thinking", f"wiki:{entry.kind}:{entry.id}"),
            subject=(icon, GOLD if entry.kind == "bond" else None, entry.name),
        )
        sections = wiki.texts(data)
        for title, text in sections:
            self._article(p, title, [("", [(text, False)])])
        if effects:
            self._article(
                p,
                "卫戍效果" if char else "效果",
                [(key, [(line, False) for line in lines]) for key, lines in effects],
            )
        if traits:
            p.section("合成等级", "数值按对应精英阶段与等级计算" if labels else "")
            names = ["状态", "精英阶段", "等级", *labels]
            step = 1120 // len(names)
            p.heads([(65 + i * step, name) for i, name in enumerate(names)])
            for j, t in enumerate(traits):
                p.stripe(j, 70)
                stats = dict(t["stats"])
                values = [
                    t["label"],
                    f"精英 {t['phase']}",
                    f"{t['level']} 级",
                    *(stats.get(k, "—") for k in labels),
                ]
                for i, value in enumerate(values):
                    p.t(65 + i * step, 35, value, 23, GOLD if not i else WHITE, step - 14)
            if labels:
                p.note(
                    ("含模组属性。" if any(t["module"] for t in traits) else "")
                    + "不含信赖、潜能，以及对局里盟约和装备的加成。"
                )
        if talents:
            self._article(
                p,
                "天赋",
                [
                    (
                        v["label"],
                        [item for name, desc in v["talents"] for item in ((name, True), (desc, False))],
                    )
                    for v in talents
                ],
            )
        if own:
            p.section("所属盟约")
            for start in range(0, len(own), 4):
                p.row(89)
                for i, b in enumerate(own[start : start + 4]):
                    x = 40 + i * 283
                    p.rect(x, 0, 271, 79, ALT)
                    p.blit(self._bond_icon(b.get("bondId"), 58), x + 10, 10, 58)
                    p.t(x + 81, 40, b.get("name") or b.get("bondId") or "", 25, GOLD, 178)
        if members:
            p.section("盟约干员", f"{len(members)} 名")
            for start in range(0, len(members), 6):
                p.row(230)
                for i, c in enumerate(members[start : start + 6]):
                    level = wiki._number(c.get("shopLevel"))
                    p.tile(
                        40 + i * 188,
                        0,
                        180,
                        c.get("charId"),
                        c.get("name") or "",
                        f"{level} 阶" if level else "",
                        color=GOLD if level >= 5 else CYAN,
                        h=143,
                    )
        if not (sections or traits or own or members or effects or talents):
            p.note("森空岛的资料里没有这一项的说明文字")
        if effects or talents or labels:
            return p.finish("森空岛 · ArknightsGameData")
        return p.finish()
