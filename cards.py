"""群排行、对比、各时段简报、指令速查和干员图鉴。"""

from __future__ import annotations

from datetime import datetime

from . import analysis, emote
from .render_support import wrap_text
from .renderer import GAME_TIMEZONE, WeishuRenderer, font
from .terminal_ui import (
    ALT,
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
    gradient,
)


def pct(value: float) -> str:
    return f"{value:.0%}"


def signed(value: int) -> str:
    return f"+{value}" if value > 0 else str(value)


class WeishuCards(WeishuRenderer):
    def _char_name(self, char_id) -> str:
        return (self.chars.get(char_id) or {}).get("name") or char_id

    def _item_name(self, item_id) -> str:
        return (self.items.get(item_id) or {}).get("name") or item_id

    def render_rank_card(self, entries, sort_label: str, note: str = "") -> bytes:
        p = Sheet(self, "本群排名   /   RANKING", style="moon")
        top = entries[0]["player"].get("nickname") if entries else ""
        p.header(
            "群排行榜",
            f"按{sort_label}排序     /     {len(entries)} 名博士",
            "respect" if entries else "call",
            f"本群第一  {top}" if top else emote.line("call", "rank"),
        )
        podium = entries[:3]
        if podium:
            p.row(345)
            gap = 18
            w = (1120 - gap * (len(podium) - 1)) // len(podium)
            for i, entry in enumerate(podium):
                pos = (1, 0, 2)[i] if len(podium) == 3 else i
                x = 40 + pos * (w + gap)
                mid = x + w // 2
                y = 23 if i == 0 else 53
                medal = RANKS[i]
                p.img.paste(gradient(w, 320 - y, ("#624022", "#37415b", "#552e2c")[i], p.panel), (x, y))
                p.rect(x, y, w, 5, medal)
                p.t(x + 18, y + 39, f"0{i + 1}", 38, medal, bold=900)
                glint(p.d, x + w - 37, y + 36, 21, medal)
                size = 116 if i == 0 else 86
                p.face(entry["player"], mid - size // 2, y + 19, size, medal)
                s = entry["summary"]
                p.t(mid, 187, entry["player"].get("nickname") or "博士", 28, WHITE, w - 22, "m", 900)
                p.t(mid, 241, entry["value"], 46, medal, w - 22, "m", 900)
                p.t(
                    mid,
                    291,
                    f"胜率 {pct(s['win_rate'])}   /   {s['total']} 局   /   本周 {entry['week']} 局",
                    19,
                    DIM,
                    w - 22,
                    "m",
                )
        else:
            p.note(f"本群还没有人绑定后用过 {self.prefix}卫戍 指令")
        # 排行主列只出现一次，剩余空间给其他指标。
        columns = [sort_label] + [
            k for k in ("奖杯", "胜率", "场次", "本周场次", "最高奖杯") if k != sort_label
        ][:4]
        xs = (492, 643, 782, 915, 1040)
        if len(entries) > 3:
            p.heads([(59, "名次"), (177, "博士"), *zip(xs, columns)])
        for i, e in enumerate(entries[3:]):
            p.stripe(i, 79)
            p.t(82, 40, f"{i + 4:02}", 27, p.accent, 60, "m", 900)
            p.face(e["player"], 118, 14, 51, p.dim)
            p.t(186, 40, e["player"].get("nickname") or "博士", 24, w=288)
            s = e["summary"]
            values = {
                "奖杯": s["current_trophy"],
                "胜率": pct(s["win_rate"]),
                "场次": s["total"],
                "本周场次": e["week"],
                "最高奖杯": s["best_trophy"],
            }
            values[sort_label] = e["value"]
            for j, (x, key) in enumerate(zip(xs, columns, strict=True)):
                p.t(x, 40, values[key], 24, p.accent if not j else WHITE, 138 if j < 2 else 115)
        p.note(note or f"只统计在本群用过 {self.prefix}卫戍 指令的已绑定博士")
        return p.finish()

    def render_compare_card(self, left, left_records, right, right_records) -> bytes:
        data = analysis.compare(left_records, right_records, self.boss_names)
        teams = [analysis.operator_stats(records) for records in (left_records, right_records)]
        bands = [analysis.favorite_bands(records) for records in (left_records, right_records)]
        other = {v.char_id for v in teams[1][:10]}
        shared = [v.char_id for v in teams[0][:10] if v.char_id in other][:8]
        scores = (
            sum(1 for m in data if m.higher_better and m.left > m.right),
            sum(1 for m in data if m.higher_better and m.right > m.left),
        )
        names = [v.get("nickname") or "博士" for v in (left, right)]
        verdict = (
            "旗鼓相当"
            if scores[0] == scores[1]
            else f"{names[scores.index(max(scores))].split('#')[0]} 赢下 {max(scores)} 项"
        )
        p = Sheet(self, "两人对比   /   VERSUS")
        p.header("博士对决", f"领先项数    {scores[0]}  :  {scores[1]}", "thinking", verdict)
        p.row(191)
        for side, (player, color) in enumerate(((left, CYAN), (right, ROSE))):
            x = 40 + 570 * side
            p.img.paste(gradient(550, 154, "#153c65" if not side else "#58234b", PANEL, True), (x, 20))
            p.rect(x, 20, 550, 5, color)
            p.face(player, 74 if not side else 1006, 39, 118, color)
            p.t(221 if not side else 978, 71, names[side], 32, color, 303, "l" if not side else "r", 900)
            p.t(
                222 if not side else 977,
                124,
                f"{scores[side]} 项领先",
                24,
                WHITE,
                302,
                "l" if not side else "r",
            )
        p.d.polygon([(600, 44), (653, 97), (600, 150), (547, 97)], GOLD)
        p.t(600, 97, "VS", 31, NIGHT, a="m", bold=900)
        for i, m in enumerate(data):
            p.stripe(i, 67)
            p.t(600, 33, m.label, 23, WHITE, 160, "m")
            peak = max(1e-9, m.left, m.right)
            for side, (value, text, color) in enumerate(
                ((m.left, m.text_left, CYAN), (m.right, m.text_right, ROSE))
            ):
                length = round(305 * max(0, value) / peak)
                win = m.higher_better and value > min(m.left, m.right)
                p.rect(698 if side else 197, 25, 305, 17, LINE)
                p.rect(
                    698 if side else 502 - length,
                    25,
                    length,
                    17,
                    color if win else ("#af517d" if side else "#236b91"),
                )
                p.t(1082 if side else 118, 33, text, 26, color if win else WHITE, 138, "m", 900)
        p.section("常用分队与本命干员")
        max_bands = max(1, len(bands[0]), len(bands[1]))
        base = 63 + max_bands * 58
        p.row(base + 187)
        for side, color in enumerate((CYAN, ROSE)):
            x = 40 + 570 * side
            p.rect(x, 0, 550, base, ALT)
            p.t(x + 16, 27, names[side], 24, color, 516)
            if not bands[side]:
                p.t(x + 16, 80, "暂无", 21, DIM)
            for i, (key, games, wins) in enumerate(bands[side]):
                y = 78 + i * 58
                p.blit(self._band_icon(key, 46), x + 15, y - 23, 46)
                p.t(x + 76, y, self.band_label(key), 21, w=304)
                p.t(x + 538, y, f"{games} 局   {pct(wins / games)}", 20, color, 150, "r")
            for i, op in enumerate(teams[side][:5]):
                p.tile(
                    x + i * 111,
                    base + 8,
                    105,
                    op.char_id,
                    self._char_name(op.char_id),
                    f"{op.games} 局",
                    color=color,
                    h=100,
                )
        if shared:
            p.section("两人都爱用", f"共同选择   /   {len(shared)} 名")
            p.row(159)
            for i, c in enumerate(shared):
                p.tile(40 + i * 141, 0, 133, c, self._char_name(c), h=105)
        return p.finish()

    def render_weekly_card(
        self,
        rows,
        awards,
        players,
        start: int,
        end: int,
        label: str,
        title: str = "群周报",
        span_fmt: str = "%m-%d",
    ) -> bytes:
        played = [v for v in rows if v.games]
        games = sum(v.games for v in played)
        wins = sum(v.wins for v in played)
        first = datetime.fromtimestamp(start, GAME_TIMEZONE)
        last = datetime.fromtimestamp(end if "%H" in span_fmt else end - 1, GAME_TIMEZONE)
        span = f"{first.strftime(span_fmt)}  —  {last.strftime(span_fmt)}"
        mood = "thanks" if games else "call"
        own_lines = {"群日报": "今天辛苦了，各位博士", "免打扰汇总": "休息期间的战况整理好了"}
        quip = (
            own_lines[title] if games and title in own_lines else emote.line(mood, f"{title}:{start}:{games}")
        )
        style = {"群日报": "desk", "免打扰汇总": "air"}.get(title, "moon")
        p = Sheet(
            self,
            f"{label}战况   /   " + {"desk": "DAILY", "air": "DIGEST", "moon": "WEEKLY"}[style],
            style=style,
        )
        p.header(title, span, mood, quip)
        p.facts(
            [
                ("出战博士", f"{len(played)} 人"),
                ("总局数", games),
                ("胜率", pct(wins / games) if games else "—"),
                ("总击杀", sum(v.kills for v in played)),
            ]
        )
        if awards:
            p.section(f"{label}奖项", f"本期共 {len(awards)} 项")
            p.row(256)
            w = 1132 // len(awards) - 12
            for i, (award, (row, detail)) in enumerate(awards.items()):
                x = 40 + i * (w + 12)
                mid = x + w // 2
                color = (GOLD, MINT, "#bbacff", ROSE)[i]
                p.rect(x, 0, w, 248, p.panel)
                p.rect(x, 0, w, 45, color)
                p.t(mid, 21, award, 25, NIGHT, w - 26, "m", 900)
                p.face(players.get(row.key, {}), mid - 43, 64, 86, color)
                for side in (-1, 1):
                    glint(p.d, mid + side * 83, 104, 13, color)
                p.t(mid, 182, row.name, 23, WHITE, w - 20, "m")
                p.t(mid, 221, detail, 24, color, w - 20, "m", 900)
        p.section("每人战况", f"{len(played)} / {len(rows)} 人出战")
        p.heads(
            [(134, "博士"), (471, "场次"), (596, "胜 / 负"), (752, "胜率"), (870, "奖杯变化"), (1050, "击杀")]
        )
        if not rows:
            p.note("本群还没有绑定的博士")
        for i, row in enumerate(rows):
            p.stripe(i, 78)
            p.face(players.get(row.key, {}), 58, 14, 50, p.accent if row.games else DIM)
            p.t(132, 39, row.name, 24, WHITE if row.games else DIM, 310)
            if not row.games:
                p.t(471, 39, f"{label}未出战", 21, DIM, 662)
                continue
            p.t(471, 39, row.games, 25, p.accent, 99)
            p.t(596, 39, f"{row.wins} / {row.games - row.wins}", 23, w=137)
            p.t(752, 39, pct(row.win_rate), 23, w=107)
            p.t(
                870,
                39,
                signed(row.trophy_change),
                26,
                MINT if row.trophy_change > 0 else ROSE if row.trophy_change < 0 else DIM,
                165,
            )
            p.t(1050, 39, row.kills, 23, w=101)
        return p.finish()

    def render_help_card(self, sections) -> bytes:
        p = Sheet(self, "采购部   /   QUICK GUIDE", style="shop")
        p.header(
            "指令速查", f"群里用 {self.prefix}卫戍 开头，或 @机器人", "noproblem", "有什么想看的，跟我说就行"
        )
        for j, (title, rows) in enumerate(sections):
            p.row(77)
            p.rect(40, 13, 1120, 53, INK)
            p.t(59, 39, f"0{j + 1}", 25, GOLD, bold=900)
            p.t(129, 39, title, 27, PAPER, 790, bold=900)
            p.t(1139, 39, f"{len(rows):02}  项指令", 21, PAPER, a="r")
            for i, (cmd, desc) in enumerate(rows):
                commands = wrap_text(p.d, cmd, font(23, True), 481)
                lines = wrap_text(p.d, desc, font(22), 562)
                h = max(len(commands), len(lines)) * 34 + 31
                p.row(h)
                if i:
                    for x in range(41, 1156, 16):
                        p.rect(x, 0, 8, 2, "#cabfae")
                p.t(53, h // 2, ">", 23, p.accent, bold=900)
                for parts, x, sz, c, bold in ((commands, 84, 23, p.accent, 700), (lines, 593, 22, INK, 400)):
                    for k, part in enumerate(parts):
                        p.t(x, h // 2 + 34 * k - 17 * (len(parts) - 1), part, sz, c, bold=bold)
        p.row(118, p.panel)
        p.t(47, 34, "QQ 临时会话只支持绑定、解绑、帮助。", 22, p.accent)
        p.t(
            47,
            78,
            f"排行、对比、周报、日报只统计在本群用过 {self.prefix}卫戍 且没开隐身的博士。",
            22,
            INK,
            1104,
        )
        return p.finish("卫戍协议 · 指令一览")

    def render_operator_card(self, player, records) -> bytes:
        stats = analysis.operator_stats(records)
        total = len(records)
        p = Sheet(self, "出战档案   /   OPERATORS")
        p.header(
            "干员图鉴",
            f"登场干员  {len(stats)} 名     /     本赛季  {total} 局",
            "thinking" if stats else "call",
            emote.line("thinking", f"{player.get('uid')}:ops:{total}") if stats else "还没有对局记录",
        )
        p.identity(player, "出场次数排序")
        if not stats:
            p.note("本赛季还没有阵容记录")
            return p.finish()
        fav = stats[0]
        steady = [s for s in stats if s.games >= 3]
        p.section("本命干员", "最高胜率只统计至少出场 3 局的干员")
        p.row(264)
        p.img.paste(gradient(1120, 250, "#292980", PANEL, True), (40, 0))
        p.blit(p.avatar(fav.char_id), 40, 0, 250)
        p.rect(40, 242, 250, 8, GOLD)
        p.t(314, 42, self._char_name(fav.char_id), 42, GOLD, 462, bold=900)
        for j, (k, v) in enumerate(
            [
                ("出场", f"{fav.games} 局  {pct(fav.games / total)}"),
                ("胜率", pct(fav.win_rate)),
                ("精锐率", pct(fav.elite / fav.games)),
            ]
        ):
            x = (315, 512, 647)[j]
            p.t(x, 96, k, 20, DIM)
            p.t(x, 138, v, 28, WHITE, 180 if not j else 122)
        p.t(312, 201, "常配装备", 20, DIM)
        for i, (key, count) in enumerate(fav.items.most_common(3)):
            x = 414 + i * 120
            p.item(key, x, 177, 51)
            p.t(x + 57, 202, f"×{count}", 20, CYAN, 60)
        if steady:
            best = max(steady, key=lambda op: (op.win_rate, op.games))
            p.window(800, 4, 352, 232, "胜率最高")
            p.blit(p.avatar(best.char_id), 815, 62, 121)
            p.t(951, 80, self._char_name(best.char_id), 25, w=188)
            p.t(951, 142, pct(best.win_rate), 44, MINT, 183, bold=900)
            p.t(976, 209, f"{best.games} 局    /    精锐 {best.elite} 次", 20, DIM, 316, "m")
        if fav.items:
            p.note("     /     ".join(f"{self._item_name(k)}   {n} 次" for k, n in fav.items.most_common(3)))
        p.section("出场最多", f"前 {min(15, len(stats))} 名   /   出场与胜率")
        for offset in range(0, min(15, len(stats)), 5):
            p.row(298)
            for j, op in enumerate(stats[offset : offset + 5]):
                x = 40 + j * 226
                i = offset + j
                color = GOLD if i < 3 else CYAN
                p.tile(
                    x,
                    0,
                    216,
                    op.char_id,
                    self._char_name(op.char_id),
                    f"{op.games} 局    /    {pct(op.win_rate)}",
                    color=color,
                    h=154,
                    tag=f"{i + 1:02}",
                )
                p.rect(x, 230, 216, 55, PANEL)
                p.rect(x, 230, round(216 * op.games / fav.games), 4, color)
                gear = op.items.most_common(2)
                for k, (item, _) in enumerate(gear):
                    p.item(item, x + 111 - 26 * len(gear) + k * 52, 239, 42)
        return p.finish()
