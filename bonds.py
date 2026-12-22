"""Infer active bond tiers from Skland's rules and end-of-match roster."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass

_RICH_TAG = re.compile(r"<@[^>]+>|</>")
_THRESHOLD = re.compile(
    r"<(?:(?:首次)?达到(?P<layers>\d+)层|"
    r"在场(?P<people>\d+)名(?P<distinct>不同)?(?:【[^】]+】干员|(?P<elite>精锐状态的干员)))>"
)
_ROMAN = ("Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ", "Ⅷ", "Ⅸ", "Ⅹ", "Ⅺ", "Ⅻ")

# 变形同构体 makes its carrier count as a member of the bond given by the other equipment it
# carries. Pairs from ArknightsGameData activity_table, trapChessDataDict.*.giveBondId, keyed by
# base equipment ID (both grades give the same bond); identical in every version of the season
# so far (V3_1 规程·序列Ⅰ, V3_1_1 序列I).
_TRANSFER_SEASON = "act3autochess"
_TRANSFER_ITEM = "chess_item_6_03_e"
_TRANSFER_BONDS = {
    "chess_item_1_01_e": "victoriaShip",
    "chess_item_1_02_e": "steadShip",
    "chess_item_2_01_e": "indomShip",
    "chess_item_2_03_e": "victoriaShip",
    "chess_item_2_04_e": "sargonShip",
    "chess_item_2_09_e": "docShip",
    "chess_item_2_10_e": "skillfulShip",
    "chess_item_3_01_e": "siracusaShip",
    "chess_item_3_02_e": "preciShip",
    "chess_item_3_03_e": "yanShip",
    "chess_item_3_04_e": "swiftShip",
    "chess_item_3_06_e": "egirShip",
    "chess_item_3_07_e": "arcaneShip",
    "chess_item_3_08_e": "victoriaShip",
    "chess_item_3_09_e": "victoriaShip",
    "chess_item_3_10_e": "raidShip",
    "chess_item_3_12_e": "ursusShip",
    "chess_item_3_14_e": "iberiaShip",
    "chess_item_4_04_e": "kazimierzShip",
    "chess_item_4_05_e": "victoriaShip",
    "chess_item_4_09_e": "lethaniaShip",
    "chess_item_4_10_e": "kjeragShip",
    "chess_item_5_07_e": "victoriaShip",
    "chess_item_6_11_e": "victoriaShip",
}


@dataclass(frozen=True)
class ActiveBond:
    id: str
    label: str
    roster_based: bool = False
    tier: int = 1
    layer: int = 0


def equipment_ids(member: dict) -> Iterator[str]:
    for entry in member.get("equips") or ():
        item_id = entry
        if isinstance(entry, dict):
            item_id = entry.get("equipId") or entry.get("itemId") or entry.get("id")
        if isinstance(item_id, str) and item_id:
            yield item_id


def _number(value: object) -> int:
    try:
        return int(str(value))
    except ValueError:
        return 0


def chess_grade(member: dict) -> int:
    """自选棋子晋升后 mergeLevel 仍可能为 0，当前棋子编号能直接标识精锐。"""
    grade = _number(member.get("mergeLevel"))
    info = member.get("chessInfo") or {}
    golden = info.get("goldenChessId")
    if grade == 0 and isinstance(golden, str) and golden and member.get("chessId") == golden:
        return 1
    return grade


def _roster_counts(record, catalog, chars, use_transfers):
    native: dict[str, set[str]] = defaultdict(set)
    for char_id, char in chars.items():
        native[char_id].update(bond["bondId"] for bond in char.get("bonds") or () if bond.get("bondId"))
    for bond_id, bond in catalog.items():
        for char in bond.get("chars") or ():
            if char.get("charId"):
                native[char["charId"]].add(bond_id)

    total: Counter[str] = Counter()
    distinct: dict[str, set[str]] = defaultdict(set)
    elites = 0
    for member in record.get("chessSquad") or ():
        info = member.get("chessInfo") or {}
        char_id = info.get("charId") or member.get("charId")
        elites += chess_grade(member) > 0
        recorded = {bid for bid in info.get("bondIds") or () if isinstance(bid, str)}
        affiliations = recorded or native[char_id]
        if use_transfers:
            items = {item_id.rpartition("_")[0] for item_id in equipment_ids(member)}
            if _TRANSFER_ITEM in items:
                extra = {_TRANSFER_BONDS[item] for item in items if item in _TRANSFER_BONDS}
                # A multi-slot loadout can contain several possible partners. Avoid guessing.
                if len(extra) == 1:
                    # 转职只追加盟约，战绩已列出的同一盟约也只计一次。
                    affiliations = native[char_id] | recorded | extra
        total.update(affiliations)
        if char_id:
            for bond_id in affiliations:
                distinct[bond_id].add(char_id)
    return {key: len(ids) for key, ids in distinct.items()}, total, elites


def _transfers_apply(version: dict) -> bool:
    """The pairing table belongs to a season, not to one version: phases within it keep the pairs."""
    season = version.get("seasonId")
    if season:
        return season == _TRANSFER_SEASON
    return str(version.get("versionId") or "").startswith("V3_")


def active_bonds(record: dict, catalog: dict, chars: dict, version: dict) -> list[ActiveBond]:
    activated = {
        row["bondId"]: _number(row.get("layer"))
        for row in record.get("bondInfo") or ()
        if row.get("activate") and row.get("bondId")
    }
    if not activated:
        return []
    recorded_version = record.get("versionId")
    same_version = not recorded_version or recorded_version == version.get("versionId")
    distinct, total, elites = _roster_counts(record, catalog, chars, same_version and _transfers_apply(version))
    result = []
    for bond_id, layer in sorted(activated.items(), key=lambda item: -item[1]):
        bond = catalog.get(bond_id) or {}
        name = bond.get("name") or bond_id
        if not bond or not same_version:
            result.append(ActiveBond(bond_id, f"{name} · {layer}层", layer=layer))
            continue
        base_count = _number(bond.get("activeCount"))
        harmony = int("maniShip" in activated and bond.get("bondType") == 1)
        tier = 1
        participants = None
        roster_based = False
        effect = _RICH_TAG.sub("", bond.get("effect") or "")
        for match in _THRESHOLD.finditer(effect):
            if layer_threshold := match["layers"]:
                tier += layer >= int(layer_threshold)
                continue
            if int(match["people"]) <= base_count:
                continue  # The match already reports whether the base tier is active.
            roster_based = True
            if match["elite"]:
                count, unit = elites, "名精锐"
            else:
                count = (distinct.get(bond_id, 0) if match["distinct"] else total[bond_id]) + harmony
                unit = "人"
            tier += count >= int(match["people"])
            if count >= base_count:
                participants = f"{count}{unit}"
        parts = [f"{name} {_ROMAN[tier - 1]}"]
        if participants:
            parts.append(participants)
        if layer or not participants:
            parts.append(f"{layer}层")
        result.append(ActiveBond(bond_id, " · ".join(parts), roster_based, tier, layer))
    return result


def core_bonds(record: dict, catalog: dict, chars: dict, version: dict, limit: int = 2) -> tuple[str, ...]:
    """这局的「主盟约」：档位最高、其次层数最多的 limit 个激活盟约，按 ID 排好，用来归类阵容。"""
    ranked = sorted(active_bonds(record, catalog, chars, version), key=lambda b: (-b.tier, -b.layer, b.id))
    return tuple(sorted(bond.id for bond in ranked[:limit]))
