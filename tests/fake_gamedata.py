"""测试用的假游戏数据表：结构照 ArknightsGameData 的 activity_table / character_table / battle_equip_table，
内容和数值都是编的，只有百科用到的字段。"""

from __future__ import annotations

import json


def frame(level, hp, atk, defense, res=0.0, block=1, interval=2.85):
    return {"level": level, "data": {
        "maxHp": hp, "atk": atk, "def": defense, "magicResistance": res, "blockCnt": block,
        "baseAttackTime": interval, "attackSpeed": 100.0, "cost": 15,
    }}


def character(name, talents=None):
    return {
        "name": name,
        "phases": [
            {"maxLevel": 50, "attributesKeyFrames": [frame(1, 500, 100, 20), frame(50, 1000, 200, 50)]},
            {"maxLevel": 50, "attributesKeyFrames": [frame(1, 1000, 200, 50), frame(50, 1490, 298, 99)]},
            {"maxLevel": 80, "attributesKeyFrames": [frame(1, 1490, 298, 99, 10.0), frame(80, 1880, 376, 138, 10.0)]},
        ],
        "talents": talents if talents is not None else [
            {"candidates": [
                {"unlockCondition": {"phase": "PHASE_1", "level": 1}, "requiredPotentialRank": 0, "name": "鼓舞",
                 "description": "攻击力<@ba.kw>+{atk:0%}</>", "blackboard": [{"key": "atk", "value": 0.08}]},
                {"unlockCondition": {"phase": "PHASE_1", "level": 1}, "requiredPotentialRank": 4, "name": "鼓舞",
                 "description": "攻击力+10%（+2%）", "blackboard": []},
                {"unlockCondition": {"phase": "PHASE_2", "level": 1}, "requiredPotentialRank": 0, "name": "鼓舞",
                 "description": "攻击力<@ba.kw>+{atk:0%}</>", "blackboard": [{"key": "atk", "value": 0.12}]},
            ]},
            {"candidates": [
                {"unlockCondition": {"phase": "PHASE_2", "level": 40}, "requiredPotentialRank": 0, "name": "迟来",
                 "description": "精英 2 的 40 级才解锁", "blackboard": []},
            ]},
            {"candidates": [
                {"unlockCondition": {"phase": "PHASE_0", "level": 1}, "requiredPotentialRank": 0, "name": "隐藏",
                 "description": "不该显示", "isHideTalent": True, "blackboard": []},
            ]},
        ],
    }


def chess(golden, phase, level, equip_level, desc):
    return {"isGolden": golden, "status": {"evolvePhase": f"PHASE_{phase}", "charLevel": level, "equipLevel": equip_level},
            "desc": desc}


def version(char_id, normal=(1, 40), golden=(2, 30), gain="+2", item="测试长剑", band="测试分队", bond="迅捷"):
    return {
        "trapShopChessDatas": {"shop_item": {"itemId": "chess_item_x_a", "goldenItemId": "chess_item_x_b", "itemType": "EQUIP"}},
        "trapChessDataDict": {
            "chess_item_x_a": {"charId": "trap_x", "isGolden": False, "effectId": "eff_x"},
            "chess_item_x_b": {"charId": "trap_x", "isGolden": True, "effectId": "eff_gx"},
        },
        "effectInfoDataDict": {
            "eff_x": {"effectName": item, "effectDesc": "攻击力<@ba.vup>+10%</>"},
            "eff_gx": {"effectName": item, "effectDesc": "攻击力<@ba.vup>+20%</>，卖掉时获得{showtag_value_1}资金"},
            "eff_band": {"effectName": band, "effectDesc": "不该用到"},
        },
        # 盟约说明里是真的换行；分队说明里是字面上的 \n（数据表里就是这样）
        "bondInfoDict": {"bond_x": {"name": bond, "desc": f"【{bond}】干员攻击速度提升\n<在场<@autochess.dgreen>3</>名【{bond}】干员>生命提升"}},
        "bandDataListDict": {"band_x": {"effectId": "eff_band", "bandDesc": f"【{band}】\\n<@autochess.dgreen>被动效果</>：初始资金+3"}},
        "charShopChessDatas": {
            "shop_1": {"charId": char_id, "chessId": "c_a", "goldenChessId": "c_b", "defaultUniEquipId": "eq_x"},
            "shop_diy": {"charId": None, "chessId": "c_diy", "goldenChessId": None},
        },
        "charChessDataDict": {
            "c_a": chess(False, *normal, 0, f"<获得时>盟约层数<@ba.vup>{gain}</>；<战斗中>攻击力<@ba.vup>+5%</>"),
            "c_b": chess(True, *golden, 2, "<战斗中>攻击力<@ba.vup>+10%</>"),
            "c_diy": chess(False, 1, 1, 0, "自选干员"),
        },
    }


def tables(season="act9autochess", versions=("V9_1", "V9_2"), char_id="char_x", name="测试医疗", **kwargs):
    """三张表：最新的赛季是 season，里面有 versions 几个版本，最后一个版本的获得时层数是 +3。"""
    built = {v: version(char_id, gain="+3" if i == len(versions) - 1 else "+2", **kwargs) for i, v in enumerate(versions)}
    activity = {
        "basicInfo": {"act1autochess": {"startTime": 1}, season: {"startTime": 100}},
        "activity": {"AUTOCHESS": {"act1autochess": {"V1_1": version("char_old")}, season: built}},
    }
    equips = {"eq_x": {"phases": [
        {"equipLevel": 1, "attributeBlackboard": [{"key": "atk", "value": 20.0}], "parts": []},
        {"equipLevel": 2, "attributeBlackboard": [{"key": "max_hp", "value": 100.0}, {"key": "atk", "value": 30.0}], "parts": [
            {"isToken": False, "addOrOverrideTalentDataBundle": {"candidates": [
                {"talentIndex": 0, "unlockCondition": {"phase": "PHASE_2", "level": 1}, "requiredPotentialRank": 0,
                 "name": "鼓舞", "upgradeDescription": "攻击力+{atk:0%}，且防御力+5%", "blackboard": [{"key": "atk", "value": 0.15}]},
            ]}},
            {"isToken": True, "addOrOverrideTalentDataBundle": {"candidates": [
                {"talentIndex": 0, "unlockCondition": {"phase": "PHASE_2", "level": 1}, "requiredPotentialRank": 0,
                 "name": "鼓舞", "upgradeDescription": "召唤物的天赋", "blackboard": []},
            ]}},
        ]},
    ]}}
    return {
        "activity_table": activity,
        "character_table": {char_id: character(name), "char_old": character("旧赛季干员")},
        "battle_equip_table": equips,
    }


def transport(httpx, tables_by_name, calls=None, fail=False):
    """把 <任意地址>/<表名>.json 换成上面的表；fail=True 时都回 404。"""
    def handle(request):
        if calls is not None:
            calls.append(str(request.url))
        name = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        if fail or name not in tables_by_name:
            return httpx.Response(404)
        return httpx.Response(200, content=json.dumps(tables_by_name[name], ensure_ascii=False).encode())

    return httpx.MockTransport(handle)
