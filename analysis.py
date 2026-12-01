"""从卫戍战绩记录里算统计、连胜、高光、成就、走势、日历、干员和周报数据。

都是纯函数：只读传进来的记录，不碰网络和数据库。记录的字段来自森空岛 history-log 接口。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .bonds import equipment_ids
from .store import end_time

GAME_TIMEZONE = timezone(timedelta(hours=8))
MODE_LABELS = {"LOCAL": "教学模式", "SINGLE": "单人模拟", "MULTI": "协同模拟"}
DIFF_LABELS = {
    "TRAINING": "入门协议",
    "FUNNY": "标准模拟",
    "NORMAL": "险境模拟",
    "HARD": "绝境模拟",
    "ABYSS": "终极模拟",
    "FAST": "极速模拟",
}
SOLO_RANGE = {"FUNNY": "1–4", "NORMAL": "5–8", "HARD": "9–14", "ABYSS": "15–20"}
TOUGH = {"HARD", "ABYSS"}
IRON_BOT = "char_618_acrbot"  # “暴躁铁皮”
NUMERALS = "零一二三四五六七八九十"


def is_win(record: dict) -> bool:
    return bool(record.get("completeState"))


def number(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def trophy_after(record: dict) -> int | None:
    value = record.get("trophyAfter")
    return None if value in (None, "") else number(value)


def trophy_delta(record: dict) -> int:
    return number(record.get("trophyAfter")) - number(record.get("trophyBefore"))


def duration(record: dict) -> int:
    start = number(record.get("gameStartTs"))
    end = number(record.get("gameEndTs"))
    if start > 10**12:
        start //= 1000
    if end > 10**12:
        end //= 1000
    return max(0, end - start)


def newest_first(records) -> list[dict]:
    return sorted((r for r in records if end_time(r)), key=end_time, reverse=True)


def oldest_first(records) -> list[dict]:
    return sorted((r for r in records if end_time(r)), key=end_time)


def local_time(record: dict) -> datetime:
    return datetime.fromtimestamp(end_time(record), GAME_TIMEZONE)


def mode_label(record: dict) -> str:
    return MODE_LABELS.get(record.get("modeType"), record.get("modeType") or "未知")


def difficulty_label(record: dict, season_id: str = "") -> str:
    code = record.get("modeDifficulty") or ""
    if record.get("modeType") == "SINGLE" and season_id == "act3autochess" and code in SOLO_RANGE:
        return f"规程等级 {SOLO_RANGE[code]}"
    return DIFF_LABELS.get(code, code or "未知")


def chinese_count(n: int) -> str:
    if 0 <= n <= 10:
        return NUMERALS[n]
    if n < 20:
        return "十" + NUMERALS[n - 10]
    return str(n)


def boss_name(boss_names: dict, boss: dict) -> tuple[str, bool]:
    info = boss_names.get(str(boss.get("bossId") or "")) or {}
    return info.get("name") or str(boss.get("bossId") or "?"), bool(boss.get("isHidden") or info.get("hidden"))


# ---------- 连胜与汇总 ----------
def streak(records) -> tuple[bool, int]:
    """从最近一局往前数，连续同一结果的局数。返回 (是否连胜, 局数)。"""
    ordered = newest_first(records)
    if not ordered:
        return True, 0
    first = is_win(ordered[0])
    count = 0
    for record in ordered:
        if is_win(record) != first:
            break
        count += 1
    return first, count


def longest_win_streak(records) -> int:
    best = run = 0
    for record in oldest_first(records):
        run = run + 1 if is_win(record) else 0
        best = max(best, run)
    return best


def summary(records) -> dict:
    ordered = newest_first(records)
    total = len(ordered)
    wins = sum(map(is_win, ordered))
    kills = [number(r.get("killCnt")) for r in ordered]
    durations = [duration(r) for r in ordered]
    trophies = [t for r in ordered if (t := trophy_after(r)) is not None]
    bosses = [b for r in ordered for b in r.get("acBossInfo") or ()]
    win_streak, streak_len = streak(ordered)
    return {
        "total": total,
        "wins": wins,
        "losses": total - wins,
        "win_rate": wins / total if total else 0.0,
        "current_trophy": trophies[0] if trophies else 0,
        "best_trophy": max(trophies, default=0),
        "lowest_trophy": min(trophies, default=0),
        "avg_kills": sum(kills) / total if total else 0.0,
        "max_kills": max(kills, default=0),
        "total_kills": sum(kills),
        "avg_duration": sum(durations) / total if total else 0.0,
        "boss_kills": sum(1 for b in bosses if b.get("isKilled")),
        "boss_total": len(bosses),
        "streak_win": win_streak,
        "streak": streak_len,
        "longest_win_streak": longest_win_streak(ordered),
        "last_end": end_time(ordered[0]) if ordered else 0,
    }


def favorite_bands(records, limit: int = 3) -> list[tuple[str, int, int]]:
    """(分队 ID, 场次, 胜场)，按场次排序。"""
    games: Counter[str] = Counter()
    wins: Counter[str] = Counter()
    for record in records:
        band = record.get("bandId")
        if band:
            games[band] += 1
            wins[band] += is_win(record)
    return [(band, n, wins[band]) for band, n in games.most_common(limit)]


# ---------- 本局高光 ----------
def highlights(record: dict, previous, boss_names: dict, season_id: str = "") -> list[str]:
    """和这局之前的对局比，挑出值得一说的事：连胜连败、奖杯新高或破关口、首次通过某难度、
    首杀隐藏 Boss、击杀新纪录。最多 3 条。"""
    end = end_time(record)
    before = [r for r in previous if 0 < end_time(r) < end]
    found: list[str] = []
    win = is_win(record)

    run = 1
    for earlier in newest_first(before):
        if is_win(earlier) != win:
            break
        run += 1
    if run >= 3:
        found.append(f"{chinese_count(run)}连胜" if win else f"{chinese_count(run)}连败")

    after = trophy_after(record)
    earlier_trophies = [t for r in before if (t := trophy_after(r)) is not None]
    if after is not None and len(earlier_trophies) >= 3:
        peak = max(earlier_trophies)
        if after > peak:
            gate = after // 500 * 500
            if gate >= 500 and peak < gate:
                found.append(f"奖杯突破 {gate}")
            else:
                found.append(f"奖杯新高 {after}")

    if win and len(before) >= 3:
        label = difficulty_label(record, season_id)
        if not any(is_win(r) and difficulty_label(r, season_id) == label for r in before):
            found.append(f"首次通过{label}")

    killed_before = {
        str(b.get("bossId")) for r in before for b in r.get("acBossInfo") or () if b.get("isKilled")
    }
    for boss in record.get("acBossInfo") or ():
        name, hidden = boss_name(boss_names, boss)
        if boss.get("isKilled") and hidden and str(boss.get("bossId")) not in killed_before:
            found.append(f"首杀隐藏 Boss「{name}」")
            break

    kills = number(record.get("killCnt"))
    if len(before) >= 5 and kills > max(number(r.get("killCnt")) for r in before):
        found.append(f"击杀新纪录 {kills}")
    return found[:3]


# ---------- 成就 ----------
@dataclass(frozen=True)
class Achievement:
    id: str
    name: str
    hint: str
    earned: bool
    detail: str = ""


def achievements(records, boss_names: dict) -> list[Achievement]:
    ordered = oldest_first(records)
    total = len(ordered)
    longest = longest_win_streak(ordered)
    boss_kills = sum(1 for r in ordered for b in r.get("acBossInfo") or () if b.get("isKilled"))
    hidden_kills = {
        boss_name(boss_names, b)[0]
        for r in ordered
        for b in r.get("acBossInfo") or ()
        if b.get("isKilled") and boss_name(boss_names, b)[1]
    }
    tough_wins = sum(1 for r in ordered if is_win(r) and r.get("modeDifficulty") in TOUGH)
    iron_full = any(
        len(list(equipment_ids(member))) >= 6
        for r in ordered
        for member in r.get("chessSquad") or ()
        if ((member.get("chessInfo") or {}).get("charId") or member.get("charId")) == IRON_BOT
    )
    all_elite = any(
        is_win(r)
        and len(r.get("chessSquad") or ()) >= 4
        and all(number(m.get("mergeLevel")) > 0 for m in r.get("chessSquad") or ())
        for r in ordered
    )
    most_bonds = max(
        (sum(1 for b in r.get("bondInfo") or () if b.get("activate")) for r in ordered), default=0
    )
    multi = sum(1 for r in ordered if r.get("modeType") == "MULTI")
    night = sum(1 for r in ordered if 2 <= local_time(r).hour < 5)
    daily: dict[date, int] = defaultdict(int)
    for r in ordered:
        daily[local_time(r).date()] += trophy_delta(r)
    best_day = max(daily.values(), default=0)
    return [
        Achievement("streak", "连胜达人", "达成 5 连胜", longest >= 5, f"最长 {longest} 连胜" if longest else ""),
        Achievement("veteran", "常驻卫戍", "本赛季打满 50 局", total >= 50, f"{total} 局"),
        Achievement("hunter", "Boss 猎手", "累计击杀 20 个 Boss", boss_kills >= 20, f"已击杀 {boss_kills}"),
        Achievement("hidden", "隐藏猎人", "击杀任意隐藏 Boss", bool(hidden_kills), "、".join(sorted(hidden_kills))),
        Achievement("tough", "绝境征服者", "通过绝境或终极模拟", tough_wins > 0, f"{tough_wins} 次" if tough_wins else ""),
        Achievement("iron", "铁皮满装", "暴躁铁皮装满 6 件装备", iron_full),
        Achievement("elite", "全员精锐", "阵容全部精锐并获胜", all_elite),
        Achievement("bonds", "盟约大师", "单局激活 5 个盟约", most_bonds >= 5, f"最多 {most_bonds} 个" if most_bonds else ""),
        Achievement("team", "并肩作战", "打满 10 局协同模拟", multi >= 10, f"{multi} 局" if multi else ""),
        Achievement("night", "夜猫子", "凌晨 2 点到 5 点打完一局", night > 0, f"{night} 局" if night else ""),
        Achievement("climb", "一日千里", "一天之内奖杯净涨 200", best_day >= 200, f"单日最多 +{best_day}" if best_day > 0 else ""),
    ]


# ---------- 走势与日历 ----------
def trophy_series(records) -> list[tuple[int, int]]:
    return [(end_time(r), t) for r in oldest_first(records) if (t := trophy_after(r)) is not None]


@dataclass(frozen=True)
class Day:
    day: date
    games: int
    wins: int


def calendar(records, today: date, weeks: int = 12) -> list[list[Day]]:
    """最近 weeks 周（周一开头）每天的场次和胜场，按周分列。"""
    counts: dict[date, list[int]] = defaultdict(lambda: [0, 0])
    for r in records:
        if end_time(r):
            entry = counts[local_time(r).date()]
            entry[0] += 1
            entry[1] += is_win(r)
    start = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
    columns = []
    for w in range(weeks):
        column = []
        for d in range(7):
            day = start + timedelta(days=w * 7 + d)
            games, wins = counts.get(day, (0, 0))
            column.append(Day(day, games, wins))
        columns.append(column)
    return columns


# ---------- 干员 ----------
@dataclass
class OperatorStat:
    char_id: str
    games: int = 0
    wins: int = 0
    elite: int = 0
    items: Counter = None

    @property
    def win_rate(self) -> float:
        return self.wins / self.games if self.games else 0.0


def operator_stats(records) -> list[OperatorStat]:
    stats: dict[str, OperatorStat] = {}
    for r in records:
        win = is_win(r)
        for member in r.get("chessSquad") or ():
            char_id = (member.get("chessInfo") or {}).get("charId") or member.get("charId")
            if not char_id:
                continue
            stat = stats.setdefault(char_id, OperatorStat(char_id, items=Counter()))
            stat.games += 1
            stat.wins += win
            stat.elite += number(member.get("mergeLevel")) > 0
            stat.items.update(equipment_ids(member))
    return sorted(stats.values(), key=lambda s: (-s.games, -s.wins, s.char_id))


# ---------- 周报 ----------
def week_bounds(now: datetime, weeks_ago: int = 0) -> tuple[int, int, str]:
    """返回 (周一 0 点时间戳, 下周一 0 点时间戳, 周编号如 2026-W48)，按 UTC+8。"""
    local = now.astimezone(GAME_TIMEZONE)
    monday = datetime(local.year, local.month, local.day, tzinfo=GAME_TIMEZONE) - timedelta(
        days=local.weekday(), weeks=weeks_ago
    )
    iso = monday.isocalendar()
    return int(monday.timestamp()), int((monday + timedelta(weeks=1)).timestamp()), f"{iso.year}-W{iso.week:02d}"


@dataclass
class WeeklyRow:
    name: str
    key: object
    games: int
    wins: int
    trophy_change: int
    kills: int
    best_kills: int

    @property
    def win_rate(self) -> float:
        return self.wins / self.games if self.games else 0.0


def weekly(members, start: int, end: int) -> tuple[list[WeeklyRow], dict[str, tuple[WeeklyRow, str]]]:
    """members: [(名字, 任意标识, 记录)]。返回按场次排的行和几个奖项。"""
    rows = []
    for name, key, records in members:
        week = oldest_first(r for r in records if start <= end_time(r) < end)
        if not week:
            rows.append(WeeklyRow(name, key, 0, 0, 0, 0, 0))
            continue
        first, last = week[0], week[-1]
        change = number(last.get("trophyAfter")) - number(first.get("trophyBefore"))
        wins_kills = [number(r.get("killCnt")) for r in week if is_win(r)]
        rows.append(WeeklyRow(
            name, key, len(week), sum(map(is_win, week)), change,
            sum(number(r.get("killCnt")) for r in week), max(wins_kills, default=0),
        ))
    rows.sort(key=lambda row: (-row.games, -row.wins, row.name))
    played = [row for row in rows if row.games]
    awards: dict[str, tuple[WeeklyRow, str]] = {}
    if played:
        grinder = max(played, key=lambda row: row.games)
        awards["最肝"] = (grinder, f"{grinder.games} 局")
        climber = max(played, key=lambda row: row.trophy_change)
        if climber.trophy_change > 0:
            awards["上分王"] = (climber, f"奖杯 +{climber.trophy_change}")
        steady = [row for row in played if row.games >= 3]
        if steady:
            best = max(steady, key=lambda row: (row.win_rate, row.games))
            awards["稳如泰山"] = (best, f"胜率 {best.win_rate:.0%}")
        star = max(played, key=lambda row: row.best_kills)
        if star.best_kills:
            awards["最佳一局"] = (star, f"击杀 {star.best_kills}")
    return rows, awards


# ---------- 两人对比 ----------
@dataclass(frozen=True)
class Metric:
    label: str
    left: float
    right: float
    text_left: str
    text_right: str
    higher_better: bool | None = True  # None 表示不分高低


def compare(left, right, boss_names: dict) -> list[Metric]:
    a, b = summary(left), summary(right)
    ach_a = sum(x.earned for x in achievements(left, boss_names))
    ach_b = sum(x.earned for x in achievements(right, boss_names))

    def rate(s):
        return s["boss_kills"] / s["boss_total"] if s["boss_total"] else 0.0

    return [
        Metric("场次", a["total"], b["total"], str(a["total"]), str(b["total"])),
        Metric("胜率", a["win_rate"], b["win_rate"], f"{a['win_rate']:.0%}", f"{b['win_rate']:.0%}"),
        Metric("当前奖杯", a["current_trophy"], b["current_trophy"], str(a["current_trophy"]), str(b["current_trophy"])),
        Metric("最高奖杯", a["best_trophy"], b["best_trophy"], str(a["best_trophy"]), str(b["best_trophy"])),
        Metric("平均击杀", a["avg_kills"], b["avg_kills"], f"{a['avg_kills']:.0f}", f"{b['avg_kills']:.0f}"),
        Metric("Boss 击杀率", rate(a), rate(b), f"{rate(a):.0%}", f"{rate(b):.0%}"),
        Metric("最长连胜", a["longest_win_streak"], b["longest_win_streak"],
               str(a["longest_win_streak"]), str(b["longest_win_streak"])),
        Metric("成就", ach_a, ach_b, str(ach_a), str(ach_b)),
        Metric("平均时长", a["avg_duration"], b["avg_duration"],
               f"{a['avg_duration'] / 60:.1f} 分", f"{b['avg_duration'] / 60:.1f} 分", None),
    ]
