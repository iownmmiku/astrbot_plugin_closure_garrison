"""卫戍百科：在森空岛的赛季资源（garrison/guide/resource）里按名字找盟约、干员、装备和分队。

只用接口已经返回的字段；说明文字的字段名不固定，按常见的几个名字去找，找不到就不显示。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

KINDS = {"bond": "盟约", "char": "干员", "item": "装备", "band": "分队"}
KIND_WORDS = {"盟约": "bond", "干员": "char", "装备": "item", "分队": "band", "策略": "band"}
_TAG = re.compile(r"<[@$][^>]*>|</>")
TEXT_FIELDS = (
    ("effect", "效果"),
    ("desc", "说明"),
    ("description", "说明"),
    ("usage", "用法"),
    ("detail", "详情"),
    ("content", "说明"),
    ("tips", "提示"),
)


@dataclass(frozen=True)
class Entry:
    kind: str
    id: str
    name: str
    data: dict = field(compare=False, repr=False)

    @property
    def label(self) -> str:
        return f"{KINDS[self.kind]}「{self.name}」"


def clean(text) -> str:
    """去掉游戏富文本标记（<@ba.kw>…</>），把门槛记号 <…> 里的字留下。"""
    text = _TAG.sub("", str(text or "")).replace("\\n", "\n")
    return text.replace("<", "").replace(">", "").strip()


def band_name(band: dict) -> str:
    initiator, name = band.get("initiatorName") or "", band.get("name") or ""
    return f"{initiator} · {name}" if initiator and name else (initiator or name or str(band.get("strategyId") or ""))


def entries(resource: dict) -> list[Entry]:
    found = [Entry("bond", str(b.get("bondId")), b.get("name") or "", b) for b in resource.get("bonds") or ()]
    found += [Entry("char", str(c.get("charId")), c.get("name") or "", c) for c in resource.get("chars") or ()]
    found += [Entry("item", str(i.get("itemId")), i.get("name") or "", i) for i in resource.get("items") or ()]
    found += [Entry("band", str(s.get("strategyId")), band_name(s), s) for s in resource.get("strategies") or ()]
    return [e for e in found if e.name]


def _names(entry: Entry) -> list[str]:
    names = [entry.name]
    if entry.kind == "band":
        names += [entry.data.get("name") or "", entry.data.get("initiatorName") or ""]
    return [re.sub(r"\s|·", "", n).lower() for n in names if n]


def search(resource: dict, query: str, kind: str | None = None) -> list[Entry]:
    """先找名字完全一样的，没有再找包含这几个字的；kind 限定种类。"""
    needle = re.sub(r"\s|·", "", query or "").lower()
    if not needle:
        return []
    pool = [e for e in entries(resource) if kind is None or e.kind == kind]
    exact = [e for e in pool if needle in _names(e)]
    if exact:
        return exact
    return [e for e in pool if any(needle in name for name in _names(e))]


def texts(data: dict) -> list[tuple[str, str]]:
    """条目里能读出来的说明文字：[(标题, 正文)]，相同的正文只留一份。"""
    found, seen = [], set()
    for key, title in TEXT_FIELDS:
        value = data.get(key)
        if isinstance(value, str) and (body := clean(value)) and body not in seen:
            seen.add(body)
            found.append((title, body))
    return found


def bond_members(resource: dict, bond_id: str) -> list[dict]:
    """盟约里的干员：干员资料里写了这个盟约的，加上盟约资料里列出的。按等阶排。"""
    listed = {c.get("charId") for c in (_bond(resource, bond_id).get("chars") or ()) if isinstance(c, dict)}
    members = [
        c for c in resource.get("chars") or ()
        if c.get("charId") in listed or any(b.get("bondId") == bond_id for b in c.get("bonds") or ())
    ]
    return sorted(members, key=lambda c: (_number(c.get("shopLevel")), c.get("name") or ""))


def char_bonds(resource: dict, char: dict) -> list[dict]:
    ids = [b.get("bondId") for b in char.get("bonds") or () if b.get("bondId")]
    ids += [
        b.get("bondId") for b in resource.get("bonds") or ()
        if any(c.get("charId") == char.get("charId") for c in b.get("chars") or () if isinstance(c, dict))
    ]
    catalog = {b.get("bondId"): b for b in resource.get("bonds") or ()}
    return [catalog.get(i) or {"bondId": i, "name": i} for i in dict.fromkeys(ids)]


def _bond(resource: dict, bond_id: str) -> dict:
    return next((b for b in resource.get("bonds") or () if b.get("bondId") == bond_id), {})


def _number(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
