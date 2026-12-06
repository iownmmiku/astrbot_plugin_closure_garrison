"""卫戍百科用的游戏数据：干员数值、天赋和卫戍协议里的效果，以及装备、盟约、分队的说明。

森空岛的赛季资源里干员只有阶数、合成等级（精英阶段和等级）和盟约。数值、天赋和卫戍效果取自公开的
游戏数据表（Kengxxiao/ArknightsGameData 的 activity_table / character_table / battle_equip_table），
森空岛没给说明文字的装备、盟约和分队也从 activity_table 里补。
三张表合计约 40 MB：第一次查干员时在后台下载，算好的摘录存成一个小 JSON；之后赛季变了、
森空岛的版本在摘录里找不到、或者摘录超过 7 天，才再下载一次。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

import httpx

from astrbot.api import logger

from . import wiki
from .settings import GAMEDATA_URL as DEFAULT_URL

TABLES = ("activity_table", "character_table", "battle_equip_table")
MAX_AGE = 7 * 86400  # 摘录超过这么久就重新下载（赛季中途的平衡调整）
RETRY_AFTER = 6 * 3600  # 下载失败、或者数据表里还没有森空岛的版本时，过这么久再试
MAX_BYTES = 64 * 1048576  # 单张表的大小上限
FORMAT = 2  # 摘录的格式，改了结构就加一，旧摘录会重新下载

# 干员属性：(character_table 的字段, 模组加成的字段)
ATTRS = {
    "maxHp": "max_hp",
    "atk": "atk",
    "def": "def",
    "magicResistance": "magic_resistance",
    "blockCnt": "block_cnt",
    "attackSpeed": "attack_speed",
}
_PLACEHOLDER = re.compile(r"\{(-?)([A-Za-z0-9_.@\[\]]+)(?::([0-9.]+%?))?\}")
_TRIGGER = re.compile(r"<([^@$/>][^>]*)>")


def number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def phase_number(value) -> int:
    """「PHASE_2」或 2 都转成 2。"""
    if isinstance(value, str) and value.upper().startswith("PHASE_"):
        value = value[6:]
    return int(number(value))


def _trim(value: float, digits: int = 2) -> str:
    text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


# ---------- 文字 ----------
def fill(text, blackboard) -> str:
    """天赋说明里的 {key:0%} 这类占位换成数值，再去掉富文本标记。"""
    values = {
        str(b.get("key")).lower(): b.get("value")
        for b in blackboard or () if isinstance(b, dict) and isinstance(b.get("value"), (int, float))
    }

    def swap(match: re.Match) -> str:
        value = values.get(match[2].lower())
        if value is None:
            return match[0]
        value = -value if match[1] else value
        fmt = match[3] or ""
        digits = len(fmt.split(".", 1)[1].rstrip("%")) if "." in fmt else 0
        if fmt.endswith("%"):
            return f"{value * 100:.{digits}f}%"
        return f"{value:.{digits}f}" if fmt else _trim(value)

    return wiki.clean(_PLACEHOLDER.sub(swap, str(text or "")))


def effect_lines(desc) -> list[str]:
    """卫戍效果：<获得时>、<在场6名不同【炎】干员> 这类时机和门槛写成「获得时：」，每个单独一行。
    先去掉富文本标记，门槛里嵌着的 <@…>6</> 才不会把它截断。"""
    text = wiki._TAG.sub("", str(desc or "").replace("\\n", "\n"))
    text = _TRIGGER.sub(lambda m: f"\0{m[1]}：", text)
    # 对局里才定的数（比如定期存折「获得{showtag_value_1}资金」）没法写死
    text = re.sub(r"\{[^{}]*\}", "若干", wiki.clean(text))
    parts = re.split(r"\0|\n", text)
    return [line for part in parts if (line := part.strip().strip("；;").strip())]


# ---------- 数值与天赋 ----------
def attributes(char: dict, phase: int, level: int) -> dict[str, float]:
    """这个精英阶段、等级的基础属性：在关键帧之间按等级线性插值。"""
    phases = char.get("phases") if isinstance(char.get("phases"), list) else []
    if not 0 <= phase < len(phases) or not isinstance(phases[phase], dict):
        return {}
    frames = sorted(
        (f for f in phases[phase].get("attributesKeyFrames") or () if isinstance(f, dict) and isinstance(f.get("data"), dict)),
        key=lambda f: number(f.get("level")),
    )
    if not frames:
        return {}
    low, high = frames[0], frames[-1]
    for a, b in zip(frames, frames[1:]):
        if number(a.get("level")) <= level <= number(b.get("level")):
            low, high = a, b
            break
    span = number(high.get("level")) - number(low.get("level"))
    t = 0.0 if span <= 0 else min(1.0, max(0.0, (level - number(low.get("level"))) / span))
    found = {}
    for key in (*ATTRS, "baseAttackTime"):
        v0, v1 = low["data"].get(key), high["data"].get(key)
        if isinstance(v0, (int, float)) and isinstance(v1, (int, float)):
            found[key] = v0 + (v1 - v0) * t
    return found


def module_bonus(equip: dict | None, equip_level: int) -> dict[str, float]:
    """模组在这个等级加的属性（battle_equip_table 的 attributeBlackboard）。"""
    by_key = {v: k for k, v in ATTRS.items()}
    return {
        by_key[b["key"]]: b["value"]
        for b in _stage(equip, equip_level).get("attributeBlackboard") or ()
        if isinstance(b, dict) and b.get("key") in by_key and isinstance(b.get("value"), (int, float))
    }


def stat_rows(attrs: dict[str, float], bonus: dict[str, float] | None = None) -> list[list[str]]:
    """卡片上显示的数值：[[名称, 数值]]。"""
    total = dict(attrs)
    for key, value in (bonus or {}).items():
        total[key] = total.get(key, 0) + value
    rows = []
    for label, key in (("生命", "maxHp"), ("攻击", "atk"), ("防御", "def")):
        if key in total:
            rows.append([label, str(int(total[key] + 0.5))])
    if "magicResistance" in total:
        rows.append(["法抗", _trim(total["magicResistance"], 1)])
    if "blockCnt" in total:
        rows.append(["阻挡", str(int(total["blockCnt"] + 0.5))])
    if total.get("baseAttackTime"):
        speed = total.get("attackSpeed") or 100
        rows.append(["攻击间隔", _trim(total["baseAttackTime"] * 100 / speed) + " 秒"])
    return rows


def _best(candidates, phase: int, level: int, potential: int) -> dict | None:
    """候选里已经解锁（精英阶段、等级、潜能都够）的最高一档。"""
    best, best_key = None, None
    for candidate in candidates or ():
        if not isinstance(candidate, dict):
            continue
        cond = candidate.get("unlockCondition") or {}
        rank = int(number(candidate.get("requiredPotentialRank")))
        key = (phase_number(cond.get("phase")), number(cond.get("level")), rank)
        if key[:2] > (phase, level) or rank > potential:
            continue
        if best_key is None or key >= best_key:
            best, best_key = candidate, key
    return best


def _talent(candidate: dict | None, text_key: str = "description") -> list[str] | None:
    if candidate is None or candidate.get("isHideTalent") or not candidate.get("name"):
        return None
    desc = fill(candidate.get(text_key) or candidate.get("description"), candidate.get("blackboard"))
    return [wiki.clean(candidate["name"]), desc] if desc else None


def talent_slots(char: dict, phase: int, level: int, potential: int = 0) -> list[list]:
    """已经解锁的天赋：[[天赋序号, 名字, 说明]]，序号用来对上模组的天赋升级。"""
    found = []
    for index, talent in enumerate(char.get("talents") or ()):
        if isinstance(talent, dict) and (shown := _talent(_best(talent.get("candidates"), phase, level, potential))):
            found.append([index, *shown])
    return found


def talents(char: dict, phase: int, level: int, potential: int = 0) -> list[list[str]]:
    """这个精英阶段、等级（潜能 potential）已经解锁的天赋：[[名字, 说明]]。"""
    return [slot[1:] for slot in talent_slots(char, phase, level, potential)]


def _stage(equip: dict | None, equip_level: int) -> dict:
    for stage in (equip or {}).get("phases") or ():
        if isinstance(stage, dict) and int(number(stage.get("equipLevel"))) == equip_level:
            return stage
    return {}


def module_talents(slots: list[list], equip: dict | None, equip_level: int, phase: int, level: int, potential: int = 0) -> list[list[str]]:
    """模组 2、3 级会升级天赋（也可能新加一个）：把 talent_slots 的结果换成升级后的说明，返回 [[名字, 说明]]。"""
    groups: dict = {}
    for part in _stage(equip, equip_level).get("parts") or ():
        # isToken 的部分改的是召唤物（比如海嗣）的天赋，不是干员本人的
        bundle = part.get("addOrOverrideTalentDataBundle") if isinstance(part, dict) and not part.get("isToken") else None
        if not isinstance(bundle, dict):
            continue
        for candidate in bundle.get("candidates") or ():
            if isinstance(candidate, dict):
                index = int(number(candidate.get("talentIndex", -1)))
                groups.setdefault(index if index >= 0 else ("new", candidate.get("name")), []).append(candidate)
    found = [list(slot) for slot in slots]
    for key, candidates in groups.items():
        shown = _talent(_best(candidates, phase, level, potential), "upgradeDescription")
        if shown is None:
            continue
        slot = next((s for s in found if s[0] == key), None)
        if slot is not None:
            slot[1:] = shown
        else:
            found.append([key, *shown])
    return [slot[1:] for slot in found]


# ---------- 从三张表里摘出卫戍干员 ----------
def pick_season(activity: dict, season: str = "") -> tuple[str, dict] | None:
    """卫戍协议的活动数据：森空岛给的赛季（seasonId）；没给就用最近开的那期。"""
    seasons = ((activity.get("activity") or {}).get("AUTOCHESS") or {})
    seasons = {k: v for k, v in seasons.items() if isinstance(v, dict)}
    if not seasons:
        return None
    if season:
        return (season, seasons[season]) if season in seasons else None
    basic = activity.get("basicInfo") or {}
    latest = max(seasons, key=lambda k: (number((basic.get(k) or {}).get("startTime")), k))
    return latest, seasons[latest]


def chess_levels(version: dict) -> dict[str, list[dict]]:
    """一个版本里每名干员的普通 / 精锐两档：精英阶段、等级、模组、卫戍效果。"""
    chess = version.get("charChessDataDict") or {}
    found: dict[str, list[dict]] = {}
    for shop in (version.get("charShopChessDatas") or {}).values():
        if not isinstance(shop, dict) or not isinstance(shop.get("charId"), str):
            continue
        for chess_id in (shop.get("chessId"), shop.get("goldenChessId")):
            data = chess.get(chess_id) if isinstance(chess_id, str) else None
            if not isinstance(data, dict):
                continue
            status = data.get("status") if isinstance(data.get("status"), dict) else {}
            equip_level = int(number(status.get("equipLevel")))
            found.setdefault(shop["charId"], []).append({
                "golden": bool(data.get("isGolden")),
                "phase": phase_number(status.get("evolvePhase")),
                "level": int(number(status.get("charLevel"))),
                "equip": shop.get("defaultUniEquipId") if equip_level and shop.get("defaultUniEquipId") else None,
                "equip_level": equip_level,
                "effect": effect_lines(data.get("desc")),
            })
    return found


def _effect(version: dict, effect_id) -> dict:
    found = (version.get("effectInfoDataDict") or {}).get(effect_id) if isinstance(effect_id, str) else None
    return found if isinstance(found, dict) else {}


def item_entries(version: dict) -> dict[str, dict]:
    """装备：普通 / 精锐两档的效果。ids 是能对上森空岛装备编号的几种写法（商店编号、精锐编号、装置编号）。"""
    traps = version.get("trapChessDataDict") or {}
    found = {}
    for shop in (version.get("trapShopChessDatas") or {}).values():
        if not isinstance(shop, dict) or not isinstance(shop.get("itemId"), str):
            continue
        levels, ids, name = [], [shop["itemId"]], ""
        for chess_id, golden in ((shop.get("itemId"), False), (shop.get("goldenItemId"), True)):
            trap = traps.get(chess_id) if isinstance(chess_id, str) else None
            if not isinstance(trap, dict):
                continue
            ids += [x for x in (chess_id, trap.get("charId")) if isinstance(x, str) and x not in ids]
            effect = _effect(version, trap.get("effectId"))
            name = name or str(effect.get("effectName") or "")
            if lines := effect_lines(effect.get("effectDesc")):
                levels.append({"golden": golden, "effect": lines})
        if name and levels:
            found[shop["itemId"]] = {"name": wiki.clean(name), "ids": ids, "levels": levels}
    return found


def bond_entries(version: dict) -> dict[str, dict]:
    found = {}
    for bond_id, bond in (version.get("bondInfoDict") or {}).items():
        if isinstance(bond, dict) and bond.get("name") and (lines := effect_lines(bond.get("desc"))):
            found[bond_id] = {"name": wiki.clean(bond["name"]), "levels": [{"golden": False, "effect": lines}]}
    return found


def band_entries(version: dict) -> dict[str, dict]:
    """分队：名字在它的效果（effectInfoDataDict）里；说明第一行的【名字】去掉。"""
    found = {}
    for band_id, band in (version.get("bandDataListDict") or {}).items():
        if not isinstance(band, dict):
            continue
        effect = _effect(version, band.get("effectId"))
        name = wiki.clean(effect.get("effectName") or "")
        lines = effect_lines(band.get("bandDesc") or effect.get("effectDesc"))
        if lines and lines[0] in (f"【{name}】", name):
            lines = lines[1:]
        if name and lines:
            found[band_id] = {"name": name, "levels": [{"golden": False, "effect": lines}]}
    return found


KIND_TABLES = {"char": "chars", "item": "items", "bond": "bonds", "band": "bands"}


def draft(activity: dict, season: str = "") -> dict | None:
    picked = pick_season(activity, season)
    if picked is None:
        return None
    name, versions = picked
    return {
        "format": FORMAT,
        "season": name,
        "versions": {
            v: {
                "chars": chess_levels(data), "items": item_entries(data),
                "bonds": bond_entries(data), "bands": band_entries(data),
            }
            for v, data in versions.items() if isinstance(data, dict)
        },
    }


def add_characters(data: dict, characters: dict) -> None:
    """补上名字、这个精英阶段和等级的基础属性、已解锁的天赋。"""
    for version in data["versions"].values():
        chars = version["chars"]
        for char_id, levels in list(chars.items()):
            char = characters.get(char_id)
            if not isinstance(char, dict):
                chars[char_id] = {"name": "", "levels": levels}
                continue
            for level in levels:
                level["attrs"] = attributes(char, level["phase"], level["level"])
                level["talents"] = talent_slots(char, level["phase"], level["level"])
            chars[char_id] = {"name": str(char.get("name") or ""), "levels": levels}


def add_equips(data: dict, equips: dict) -> None:
    """加上模组的属性和天赋升级，算出卡片上显示的数值。"""
    for version in data["versions"].values():
        for char in version["chars"].values():
            for level in char["levels"]:
                equip = equips.get(level.pop("equip", None) or "")
                equip = equip if isinstance(equip, dict) else None
                bonus = module_bonus(equip, level["equip_level"])
                level["module"] = bool(bonus)
                level["stats"] = stat_rows(level.pop("attrs", {}), bonus)
                level["talents"] = module_talents(
                    level.get("talents") or [], equip, level["equip_level"], level["phase"], level["level"]
                )


def extract(activity: dict, characters: dict, equips: dict, season: str = "") -> dict | None:
    data = draft(activity, season)
    if data is None:
        return None
    add_characters(data, characters)
    add_equips(data, equips)
    return data


# ---------- 卡片用 ----------
def effect_blocks(info: dict | None) -> list[tuple[str, list[str]]]:
    """装备、盟约、分队卡上的「效果」：[(普通 / 精锐 / 空, 每行文字)]；两档一样时只写一遍、不带标签。"""
    levels = [l for l in (info or {}).get("levels") or () if l.get("effect")]
    if len(levels) > 1 and any(l["effect"] != levels[0]["effect"] for l in levels):
        return [(merge_label(1 if l.get("golden") else 0), l["effect"]) for l in levels]
    return [("", levels[0]["effect"])] if levels else []


def merge_label(merge: int) -> str:
    return {0: "普通", 1: "精锐"}.get(merge, f"合成 {merge}")


def rows(traits, info: dict | None) -> list[dict]:
    """百科卡「合成等级」每一行：森空岛的精英阶段和等级，配上游戏数据里同一档的数值、天赋和卫戍效果。
    精英阶段或等级对不上时只配卫戍效果（数值和天赋按那一档算的，不一定准）。"""
    levels = (info or {}).get("levels") or []
    traits = [t for t in traits or () if isinstance(t, dict)]
    found = []
    for trait in traits:
        merge = int(number(trait.get("mergeLevel")))
        golden, phase, level = merge >= 1, int(number(trait.get("evolvePhase"))), int(number(trait.get("level")))
        same = [l for l in levels if l.get("golden") == golden]
        exact = next((l for l in same if l.get("phase") == phase and l.get("level") == level), None)
        match = exact or (same[0] if same else None)
        found.append({
            "label": merge_label(merge),
            "phase": trait.get("evolvePhase", "—"),
            "level": trait.get("level", "—"),
            "stats": (exact or {}).get("stats") or [],
            "module": bool((exact or {}).get("module")),
            "talents": (exact or {}).get("talents") or [],
            "effect": (match or {}).get("effect") or [],
        })
    if not traits:
        for l in sorted(levels, key=lambda l: bool(l.get("golden"))):
            found.append({
                "label": merge_label(1 if l.get("golden") else 0), "phase": l.get("phase", "—"), "level": l.get("level", "—"),
                "stats": l.get("stats") or [], "module": bool(l.get("module")),
                "talents": l.get("talents") or [], "effect": l.get("effect") or [],
            })
    return found


# ---------- 下载与缓存 ----------
class GameData:
    def __init__(self, path: Path, proxy: str = "", url: str = DEFAULT_URL, transport: httpx.AsyncBaseTransport | None = None):
        self.path = path  # 摘录文件
        self.proxy = proxy
        self.url = (url or "").strip()
        self.transport = transport  # 测试用
        self._data: dict | None = None
        self._loaded = False
        self._task: asyncio.Task | None = None
        self._tried: dict[tuple[str, str], float] = {}  # 想要的 (赛季, 版本) -> 最近一次下载的时间
        self.error: tuple[int, str] | None = None  # 最近一次下载失败：(时间, 错误类型)

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def data(self) -> dict | None:
        if not self._loaded:
            self._loaded = True
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("format") == FORMAT and isinstance(data.get("versions"), dict):
                    self._data = data
            except (OSError, ValueError):
                self._data = None
        return self._data

    @staticmethod
    def _want(version_info) -> tuple[str, str]:
        info = version_info if isinstance(version_info, dict) else {}
        return str(info.get("seasonId") or ""), str(info.get("versionId") or "")

    def _version(self, data: dict, version: str) -> str | None:
        versions = list(data["versions"])
        if not versions:
            return None
        lowered = {v.lower(): v for v in versions}
        return lowered.get(version.lower()) or versions[-1]

    def find(self, kind: str, entry_id: str, names=(), version_info=None) -> dict | None:
        """一个干员 / 装备 / 盟约 / 分队（kind 是 wiki 的种类）的游戏数据：先按编号找，再按名字找。
        森空岛的赛季在摘录里时才有；版本对不上时用摘录里最新的版本。"""
        data = self.data()
        season, version = self._want(version_info)
        if data is None or (season and data.get("season") != season):
            return None
        table = (data["versions"].get(self._version(data, version)) or {}).get(KIND_TABLES.get(kind, ""))
        if not isinstance(table, dict):
            return None
        found = table.get(entry_id) or next((e for e in table.values() if entry_id in (e.get("ids") or ())), None)
        wanted = {n for n in names if n}
        if found is None and wanted:
            found = next((e for e in table.values() if e.get("name") in wanted), None)
        return found if isinstance(found, dict) else None

    def lookup(self, char_id: str, name: str = "", version_info=None) -> dict | None:
        return self.find("char", char_id, (name,), version_info)

    def stale(self, version_info=None) -> bool:
        data = self.data()
        if data is None:
            return True
        season, version = self._want(version_info)
        if season and data.get("season") != season:
            return True
        if version and version.lower() not in {v.lower() for v in data["versions"]}:
            return True
        return time.time() - number(data.get("fetched")) > MAX_AGE

    def ensure(self, version_info=None) -> bool:
        """需要的话在后台下载；返回这次有没有开始下载。"""
        if not self.enabled or self.running or not self.stale(version_info):
            return False
        want = self._want(version_info)
        if time.time() - self._tried.get(want, 0) < RETRY_AFTER:
            return False
        self._tried[want] = time.time()
        self._task = asyncio.create_task(self.refresh(want[0]))
        return True

    async def refresh(self, season: str = "") -> bool:
        started = time.perf_counter()
        workdir = Path(tempfile.mkdtemp(prefix="gamedata-", dir=self.path.parent))
        try:
            await asyncio.wait_for(self._download(workdir), timeout=900)
            data = await asyncio.to_thread(self._build, workdir, season)
            self.error = None
            if data is None:
                # 新赛季刚开、数据表还没更新：旧摘录留着，RETRY_AFTER 之后有人查干员再试
                logger.info("卫戍游戏数据里还没有赛季 %s", season or "（最新）")
                return False
            self._data, self._loaded = data, True
            count = len(next(reversed(data["versions"].values()), {}).get("chars") or {})
            logger.info(
                "卫戍游戏数据已更新：%s %s · %d 名干员 · %.0f 秒",
                data["season"], "/".join(data["versions"]), count, time.perf_counter() - started,
            )
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 下载不了就先不显示数值，过一阵再试
            self.error = (int(time.time()), type(exc).__name__)
            logger.warning("卫戍游戏数据下载失败 (%s)", type(exc).__name__)
            return False
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    async def _download(self, workdir: Path) -> None:
        base = self.url.rstrip("/") + "/"
        timeout = httpx.Timeout(60.0, connect=15.0)
        async with httpx.AsyncClient(
            proxy=None if self.transport else (self.proxy or None), trust_env=False,
            timeout=timeout, follow_redirects=True, transport=self.transport,
        ) as client:
            for name in TABLES:
                async with client.stream("GET", f"{base}{name}.json") as response:
                    response.raise_for_status()
                    size = 0
                    with open(workdir / f"{name}.json", "wb") as out:
                        async for chunk in response.aiter_bytes():
                            size += len(chunk)
                            if size > MAX_BYTES:
                                raise ValueError(f"{name}.json 太大")
                            out.write(chunk)

    def _build(self, workdir: Path, season: str) -> dict | None:
        """一张一张地读，读完就丢，省内存。"""
        def load(name: str) -> dict:
            value = json.loads((workdir / f"{name}.json").read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError(f"{name}.json 格式不对")
            return value

        data = draft(load("activity_table"), season)
        if data is None:
            return None
        add_characters(data, load("character_table"))
        add_equips(data, load("battle_equip_table"))
        data["fetched"] = int(time.time())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self.path.parent, suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False, separators=(",", ":"))
            os.replace(name, self.path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
        return data

    def note(self, version_info=None, what: str = "干员的数值、天赋和卫戍效果") -> str:
        """查百科时拿不到游戏数据的原因（给用户看）；摘录里有这个赛季、只是没有这一项时返回空串。"""
        if not self.enabled:
            return ""
        data, (season, _) = self.data(), self._want(version_info)
        if data is not None and (not season or data.get("season") == season):
            return ""
        if self.running:
            return f"{what}要用的游戏数据正在后台下载，过一两分钟再查就有了。"
        if self.error:
            return f"{what}要用的游戏数据下载失败了，过几个小时会自动重试。"
        return f"游戏数据里还没有这个赛季的卫戍协议，数据表更新后会自动补上{what}。"

    def status(self) -> str:
        """给 /卫戍 诊断 看的一行。"""
        if not self.enabled:
            return "游戏数据：已关闭（插件设置里的游戏数据地址是空的），百科不显示数值、天赋和卫戍效果"
        data = self.data()
        parts = []
        if data is not None:
            days = (time.time() - number(data.get("fetched"))) / 86400
            count = len(next(reversed(data["versions"].values()), {}).get("chars") or {})
            parts.append(f"{data.get('season')} {'/'.join(data['versions'])} · {count} 名干员 · {days:.1f} 天前下载")
        else:
            parts.append("还没下载（第一次查干员时下载）")
        if self.running:
            parts.append("正在下载")
        if self.error:
            parts.append(f"最近一次下载失败：{self.error[1]}（{time.strftime('%m-%d %H:%M', time.localtime(self.error[0]))}）")
        return "游戏数据：" + " · ".join(parts)

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
