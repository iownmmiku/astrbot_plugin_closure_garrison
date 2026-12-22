"""从卫戍战绩记录里算统计、连胜、高光、成就、走势、日历、干员和周报数据。

都是纯函数：只读传进来的记录，不碰网络和数据库。记录的字段来自森空岛 history-log 接口。
"""

from __future__ import annotations

import re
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

# ---- 门槛：都在这里，拿到真实数据（/卫戍 校准）后只改这一处 ----
STREAK_MARK = 3  # 几连胜 / 几连败起算高光
TROPHY_GATE = 500  # 奖杯每过这个整数关口算「突破」
TROPHY_HISTORY_MIN = 3  # 之前至少有几局奖杯记录，才判断「新高」
FIRST_CLEAR_HISTORY_MIN = 3  # 之前至少几局，才判断「首次通过某难度」
KILL_RECORD_HISTORY_MIN = 5  # 之前至少几局，才判断「击杀新纪录」
ACH_STREAK = 5  # 连胜达人
ACH_VETERAN = 50  # 常驻卫戍：本赛季局数
ACH_HUNTER = 20  # Boss 猎手：累计击杀 Boss
ACH_IRON_EQUIPS = 6  # 铁皮满装
ACH_ELITE_SQUAD = 4  # 全员精锐：阵容至少几人
ACH_BONDS = 5  # 盟约大师：单局激活盟约数
ACH_TEAM = 10  # 并肩作战：协同模拟局数
ACH_NIGHT = (2, 5)  # 夜猫子：几点到几点（北京时间）
ACH_DAILY_CLIMB = 200  # 一日千里：单日奖杯净涨
LONGEST_PLAY = 3 * 3600  # 开局到结算超过这么久的局（中途离开、过几天才结算）不算进平均 / 最长时长

# ---- 轮询分档：越久没打，越少去拉 ----
ACTIVE_WINDOW = 2 * 3600  # 最近一局（或开启推送）在 2 小时内：按基础间隔
RECENT_WINDOW = 24 * 3600  # 一天内：基础间隔的 3 倍，至少 15 分钟；再久：12 倍，至少 1 小时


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


def play_time(record: dict) -> int | None:
    """这局打了多久；开局到结算隔了 LONGEST_PLAY 以上的（中途离开过）返回 None，不参与平均和最长。"""
    seconds = duration(record)
    return seconds if seconds <= LONGEST_PLAY else None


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


SOLO_LEVEL = re.compile(r"^规程等级\s*(\d{1,2})$")


def difficulty_detail(record: dict, season_id: str = "") -> str:
    """单局上写的难度：单人模拟的记录里有确切等级（mode 字段，如「规程等级20」）就写「规程等级 20」，
    否则同 difficulty_label。统计分布和「首次通过」高光仍按 difficulty_label 的档位算。"""
    if record.get("modeType") == "SINGLE":
        level = SOLO_LEVEL.match(str(record.get("mode") or "").strip())
        if level:
            return f"规程等级 {int(level.group(1))}"
    return difficulty_label(record, season_id)


def chinese_count(n: int) -> str:
    if 0 <= n <= 10:
        return NUMERALS[n]
    if n < 20:
        return "十" + NUMERALS[n - 10]
    return str(n)


UNKNOWN_BOSS = "未知 Boss"


def boss_name(boss_names: dict, boss: dict) -> tuple[str, bool]:
    """(名字, 是否隐藏 Boss)。boss_names.json 没收录的显示「未知 Boss」，编号由 /卫戍 诊断 列出。"""
    info = boss_names.get(str(boss.get("bossId") or "")) or {}
    return info.get("name") or UNKNOWN_BOSS, bool(boss.get("isHidden") or info.get("hidden"))


def unknown_bosses(records, boss_names: dict) -> list[str]:
    """存档里出现过、但 boss_names.json 没收录的 Boss 编号（新赛季要补的）。"""
    return sorted({
        str(b.get("bossId"))
        for r in records
        for b in r.get("acBossInfo") or ()
        if b.get("bossId") and str(b.get("bossId")) not in boss_names
    })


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
    durations = [t for r in ordered if (t := play_time(r)) is not None]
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
        "avg_duration": sum(durations) / len(durations) if durations else 0.0,
        "max_duration": max(durations, default=0),
        "long_games": total - len(durations),  # 中途离开、隔很久才结算的局数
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
    if run >= STREAK_MARK:
        found.append(f"{chinese_count(run)}连胜" if win else f"{chinese_count(run)}连败")

    after = trophy_after(record)
    earlier_trophies = [t for r in before if (t := trophy_after(r)) is not None]
    if after is not None and len(earlier_trophies) >= TROPHY_HISTORY_MIN:
        peak = max(earlier_trophies)
        if after > peak:
            gate = after // TROPHY_GATE * TROPHY_GATE
            if gate >= TROPHY_GATE and peak < gate:
                found.append(f"奖杯突破 {gate}")
            else:
                found.append(f"奖杯新高 {after}")

    if win and len(before) >= FIRST_CLEAR_HISTORY_MIN:
        label = difficulty_label(record, season_id)
        if not any(is_win(r) and difficulty_label(r, season_id) == label for r in before):
            found.append(f"首次通过{label}")

    killed_before = {
        str(b.get("bossId")) for r in before for b in r.get("acBossInfo") or () if b.get("isKilled")
    }
    for boss in record.get("acBossInfo") or ():
        name, hidden = boss_name(boss_names, boss)
        if boss.get("isKilled") and hidden and str(boss.get("bossId")) not in killed_before:
            found.append("首杀隐藏 Boss" if name == UNKNOWN_BOSS else f"首杀隐藏 Boss「{name}」")
            break

    kills = number(record.get("killCnt"))
    if len(before) >= KILL_RECORD_HISTORY_MIN and kills > max(number(r.get("killCnt")) for r in before):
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
        len(list(equipment_ids(member))) >= ACH_IRON_EQUIPS
        for r in ordered
        for member in r.get("chessSquad") or ()
        if ((member.get("chessInfo") or {}).get("charId") or member.get("charId")) == IRON_BOT
    )
    all_elite = any(
        is_win(r)
        and len(r.get("chessSquad") or ()) >= ACH_ELITE_SQUAD
        and all(number(m.get("mergeLevel")) > 0 for m in r.get("chessSquad") or ())
        for r in ordered
    )
    most_bonds = max(
        (sum(1 for b in r.get("bondInfo") or () if b.get("activate")) for r in ordered), default=0
    )
    multi = sum(1 for r in ordered if r.get("modeType") == "MULTI")
    night = sum(1 for r in ordered if ACH_NIGHT[0] <= local_time(r).hour < ACH_NIGHT[1])
    daily: dict[date, int] = defaultdict(int)
    for r in ordered:
        daily[local_time(r).date()] += trophy_delta(r)
    best_day = max(daily.values(), default=0)
    return [
        Achievement("streak", "连胜达人", f"达成 {ACH_STREAK} 连胜", longest >= ACH_STREAK,
                    f"最长 {longest} 连胜" if longest else ""),
        Achievement("veteran", "常驻卫戍", f"本赛季打满 {ACH_VETERAN} 局", total >= ACH_VETERAN, f"{total} 局"),
        Achievement("hunter", "Boss 猎手", f"累计击杀 {ACH_HUNTER} 个 Boss", boss_kills >= ACH_HUNTER,
                    f"已击杀 {boss_kills}"),
        Achievement("hidden", "隐藏猎人", "击杀任意隐藏 Boss", bool(hidden_kills), "、".join(sorted(hidden_kills))),
        Achievement("tough", "绝境征服者", "通过绝境或终极模拟", tough_wins > 0, f"{tough_wins} 次" if tough_wins else ""),
        Achievement("iron", "铁皮满装", f"暴躁铁皮装满 {ACH_IRON_EQUIPS} 件装备", iron_full),
        Achievement("elite", "全员精锐", "阵容全部精锐并获胜", all_elite),
        Achievement("bonds", "盟约大师", f"单局激活 {ACH_BONDS} 个盟约", most_bonds >= ACH_BONDS,
                    f"最多 {most_bonds} 个" if most_bonds else ""),
        Achievement("team", "并肩作战", f"打满 {ACH_TEAM} 局协同模拟", multi >= ACH_TEAM, f"{multi} 局" if multi else ""),
        Achievement("night", "夜猫子", f"凌晨 {ACH_NIGHT[0]} 点到 {ACH_NIGHT[1]} 点打完一局", night > 0,
                    f"{night} 局" if night else ""),
        Achievement("climb", "一日千里", f"一天之内奖杯净涨 {ACH_DAILY_CLIMB}", best_day >= ACH_DAILY_CLIMB,
                    f"单日最多 +{best_day}" if best_day > 0 else ""),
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


def day_window(now: datetime, hour: int) -> tuple[int, int, str]:
    """群日报统计的 24 小时：截至今天 hour 点（还没到就截至昨天 hour 点）。返回 (开始, 结束, 结束那天的日期)。"""
    local = now.astimezone(GAME_TIMEZONE)
    end = datetime(local.year, local.month, local.day, hour, tzinfo=GAME_TIMEZONE)
    if end > local:
        end -= timedelta(days=1)
    return int((end - timedelta(days=1)).timestamp()), int(end.timestamp()), f"{end:%Y-%m-%d}"


def today_window(now: datetime) -> tuple[int, int]:
    """今天 0 点到现在。"""
    local = now.astimezone(GAME_TIMEZONE)
    start = datetime(local.year, local.month, local.day, tzinfo=GAME_TIMEZONE)
    return int(start.timestamp()), int(local.timestamp()) + 1


# ---------- 免打扰 ----------
def in_quiet(timestamp: float, quiet: tuple[int, int]) -> bool:
    start, end = quiet
    hour = datetime.fromtimestamp(timestamp, GAME_TIMEZONE).hour
    return start <= hour < end if start < end else (hour >= start or hour < end)


def quiet_window(timestamp: float, quiet: tuple[int, int]) -> tuple[int, int]:
    """最近一次已经开始的免打扰时段 (开始, 结束)；正在时段里时，结束时间在将来。"""
    start_hour, end_hour = quiet
    local = datetime.fromtimestamp(timestamp, GAME_TIMEZONE)
    midnight = datetime(local.year, local.month, local.day, tzinfo=GAME_TIMEZONE)
    span = timedelta(hours=(end_hour - start_hour) % 24)
    begin = midnight + timedelta(hours=start_hour)
    if begin > local:
        begin -= timedelta(days=1)
    return int(begin.timestamp()), int((begin + span).timestamp())


# ---------- 排名变化 ----------
def rank_change(before: int, after: int, others: dict[str, int]) -> tuple[int, int, list[str]]:
    """这局前后在群里的奖杯名次（并列不算在前面），以及这局超过的人（按奖杯从高到低）。"""
    old = 1 + sum(1 for value in others.values() if value > before)
    new = 1 + sum(1 for value in others.values() if value > after)
    passed = [name for name, value in sorted(others.items(), key=lambda kv: -kv[1]) if before < value < after]
    return old, new, passed


# ---------- 筛选：模式和时间段 ----------
MODE_WORDS = {
    "单人": "SINGLE", "单人模拟": "SINGLE", "solo": "SINGLE", "single": "SINGLE",
    "协同": "MULTI", "协同模拟": "MULTI", "联机": "MULTI", "双人": "MULTI", "组队": "MULTI", "multi": "MULTI",
}
SEASON_WORDS = {"赛季", "本赛季", "全部", "all"}


@dataclass(frozen=True)
class Scope:
    mode: str | None = None
    days: int | None = None

    @property
    def label(self) -> str:
        mode = MODE_LABELS.get(self.mode, "全部模式") if self.mode else "全部模式"
        return f"{mode} · {f'近 {self.days} 天' if self.days else '本赛季'}"


def parse_scope(args) -> tuple[Scope, list[str]]:
    """认出模式（单人 / 协同）和时间段（7天、近30天、本赛季），返回筛选条件和认不出的参数。"""
    mode = days = None
    unknown = []
    for raw in args:
        word = str(raw).strip().lower()
        if word in MODE_WORDS:
            mode = MODE_WORDS[word]
        elif match := re.fullmatch(r"(?:近|最近)?(\d{1,3})(?:天|日|d)", word):
            days = max(1, min(365, int(match[1])))
        elif word in SEASON_WORDS:
            days = None
        elif word:
            unknown.append(str(raw))
    return Scope(mode, days), unknown


def apply_scope(records, scope: Scope, now: float) -> list[dict]:
    since = now - scope.days * 86400 if scope.days else None
    return [
        r for r in records
        if (scope.mode is None or r.get("modeType") == scope.mode) and (since is None or end_time(r) >= since)
    ]


# ---------- 分队 / 盟约 / 干员表现 ----------
STEADY_GAMES = 3  # 至少几局才参与「最拿手 / 最坑」评选


@dataclass
class Perf:
    key: str
    games: int = 0
    wins: int = 0
    trophy: int = 0
    rounds: int = 0
    rounded: int = 0  # 有回合数记录的局数
    extra: int = 0  # 盟约是层数总和，干员是精锐次数

    @property
    def win_rate(self) -> float:
        return self.wins / self.games if self.games else 0.0

    @property
    def avg_trophy(self) -> float:
        return self.trophy / self.games if self.games else 0.0

    @property
    def avg_round(self) -> float | None:
        return self.rounds / self.rounded if self.rounded else None

    @property
    def avg_extra(self) -> float:
        return self.extra / self.games if self.games else 0.0


def performance(records, keys) -> list[Perf]:
    """keys(记录) 返回 {键: 附加数值}；结果按场次排。"""
    table: dict[str, Perf] = {}
    for record in records:
        win, delta, passed = is_win(record), trophy_delta(record), number(record.get("passRound"))
        for key, extra in keys(record).items():
            perf = table.setdefault(key, Perf(key))
            perf.games += 1
            perf.wins += win
            perf.trophy += delta
            perf.extra += int(extra)
            if passed > 0:
                perf.rounds += passed
                perf.rounded += 1
    return sorted(table.values(), key=lambda p: (-p.games, -p.wins, str(p.key)))


def band_keys(record: dict) -> dict:
    band = record.get("bandId")
    return {band: 0} if band else {}


def bond_keys(record: dict) -> dict:
    return {
        row["bondId"]: number(row.get("layer"))
        for row in record.get("bondInfo") or ()
        if row.get("activate") and row.get("bondId")
    }


def operator_keys(record: dict) -> dict:
    found = {}
    for member in record.get("chessSquad") or ():
        char_id = (member.get("chessInfo") or {}).get("charId") or member.get("charId")
        if char_id:
            found[char_id] = max(found.get(char_id, 0), int(number(member.get("mergeLevel")) > 0))
    return found


def best_and_worst(perfs, min_games: int = STEADY_GAMES) -> tuple[Perf | None, Perf | None]:
    """局数够的里面胜率最高和最低的。只有一项够格、或者胜率全都一样时分不出高下，两个都不给。"""
    steady = [p for p in perfs if p.games >= min_games]
    if len(steady) < 2 or len({round(p.win_rate, 6) for p in steady}) < 2:
        return None, None
    best = max(steady, key=lambda p: (p.win_rate, p.avg_trophy, p.games))
    worst = min(steady, key=lambda p: (p.win_rate, p.avg_trophy, -p.games))
    return best, worst


def average_round(records) -> float | None:
    rounds = [n for r in records if (n := number(r.get("passRound"))) > 0]
    return sum(rounds) / len(rounds) if rounds else None


# ---------- 拿手阵容 ----------
@dataclass
class Lineup:
    bonds: tuple[str, ...]
    games: int
    wins: int
    trophy: int
    operators: Counter  # 赢下的局里各干员出场次数（一局都没赢就用全部局）
    items: Counter
    bands: Counter

    @property
    def win_rate(self) -> float:
        return self.wins / self.games if self.games else 0.0

    @property
    def avg_trophy(self) -> float:
        return self.trophy / self.games if self.games else 0.0


def lineups(records, core, limit: int = 3, min_games: int = 2) -> list[Lineup]:
    """按主盟约（core(记录) 返回的盟约组合）归类，挑赢得最多的几套；不足 min_games 局的排在后面。"""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for record in records:
        if key := core(record):
            groups[key].append(record)
    found = []
    for key, rows in groups.items():
        wins = [r for r in rows if is_win(r)]
        basis = wins or rows
        operators: Counter = Counter()
        items: Counter = Counter()
        for record in basis:
            operators.update(operator_keys(record).keys())
            for member in record.get("chessSquad") or ():
                items.update(equipment_ids(member))
        bands = Counter(r.get("bandId") for r in basis if r.get("bandId"))
        found.append(Lineup(key, len(rows), len(wins), sum(map(trophy_delta, rows)), operators, items, bands))
    found.sort(key=lambda x: (x.games >= min_games, x.wins, x.win_rate, x.games), reverse=True)
    return found[:limit]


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


# ---- 轮询分档 ----
def poll_interval(now: float, last_game: int, since: int, base: int) -> int:
    """开了推送的人多久拉一次：最近打过（或刚开推送）按基础间隔，越久没打越少拉。"""
    idle = now - max(last_game or 0, since or 0)
    if idle < ACTIVE_WINDOW:
        return base
    if idle < RECENT_WINDOW:
        return max(900, base * 3)
    return max(3600, base * 12)


# ---- 校准：把真实数据的分布打出来，用来调上面的门槛 ----
def _spread(values) -> str:
    values = sorted(values)
    if not values:
        return "无数据"
    pick = lambda q: values[min(len(values) - 1, int(q * (len(values) - 1) + 0.5))]  # noqa: E731
    return f"最小 {values[0]} · 中位 {pick(0.5)} · 九成 {pick(0.9)} · 最大 {values[-1]}"


def calibration(records, boss_names: dict) -> str:
    ordered = oldest_first(records)
    if not ordered:
        return "本赛季还没有对局，打几局再来。"
    deltas = [trophy_delta(r) for r in ordered]
    daily: dict[date, int] = defaultdict(int)
    for r in ordered:
        daily[local_time(r).date()] += trophy_delta(r)
    bosses = [sum(1 for b in r.get("acBossInfo") or () if b.get("isKilled")) for r in ordered]
    bonds = [sum(1 for b in r.get("bondInfo") or () if b.get("activate")) for r in ordered]
    squads = [len(r.get("chessSquad") or ()) for r in ordered]
    modes = Counter(f"{r.get('modeType')}/{r.get('modeDifficulty')}" for r in ordered)
    trophies = [t for r in ordered if (t := trophy_after(r)) is not None]
    earned = [a.name for a in achievements(ordered, boss_names) if a.earned]
    fields = sorted({key for r in ordered for key in r})
    return "\n".join([
        f"卫戍校准数据（本赛季 {len(ordered)} 局，把这段发给开发者调门槛）",
        f"击杀：{_spread([number(r.get('killCnt')) for r in ordered])}",
        f"奖杯：{_spread(trophies)}",
        f"每局奖杯变化：{_spread(deltas)}",
        f"单日奖杯净变化：{_spread(list(daily.values()))}",
        f"每局击杀 Boss：{_spread(bosses)}，累计 {sum(bosses)}",
        f"每局激活盟约：{_spread(bonds)}",
        f"阵容人数：{_spread(squads)}",
        f"时长（分）：{_spread([duration(r) // 60 for r in ordered])}",
        f"最长连胜 {longest_win_streak(ordered)}；模式/难度：{dict(modes.most_common(6))}",
        f"现有门槛下已得成就：{'、'.join(earned) or '无'}",
        f"记录字段：{', '.join(fields)}",
    ])
