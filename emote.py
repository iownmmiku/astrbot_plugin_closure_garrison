"""卫戍协议官方表情（卫戍专用表情套组）：按战况挑表情和一句播报。

图片放在 emotes/：游戏内「卫戍专用」表情套组，以及卫戍协议终端主题「“全能的”可露希尔」
的道具图（closure.png）和入口图（closure_banner.png）。版权归鹰角网络，取自 PRTS wiki。
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

from PIL import Image

EMOTE_DIR = Path(__file__).resolve().parent / "emotes"

LINES = {
    "happy": ("防线稳固，模拟成功", "这一局打得漂亮", "节奏很好，继续保持", "干得好，博士"),
    "cooperate": ("并肩作战，模拟成功", "配合默契，全员通过", "这就是同盟的力量"),
    "sorry": ("有人没撑住，下次一起过", "差一位队友就全员通过了", "互相补位，再来一局"),
    "sad": ("差一点，再来一局", "防线被突破了，调整后再战", "这局不太顺"),
    "dying": ("连续中断，先歇一歇？", "阵容是不是该换换了", "再输就要冷静一下了"),
    "scared": ("奖杯掉得有点多……", "这局损失不小", "稳住，别上头"),
    "playingcool": ("胜率很能打", "这个赛季稳了", "保持这个状态"),
    "noproblem": ("表现平稳，没问题", "稳扎稳打", "继续加油"),
    "thinking": ("数据整理完毕", "看看哪里还能优化", "研究一下阵容吧"),
    "respect": ("致敬，新的纪录", "这一手值得记住", "了不起"),
    "thanks": ("本周辛苦了，各位博士", "感谢每一次出战", "下周继续"),
    "call": ("还没人出战，来一局？", "防线空着呢，快来", "等你们开一局"),
}


@lru_cache(maxsize=32)
def image(name: str) -> Image.Image | None:
    """表情或可露希尔的主题图（closure、closure_banner），找不到时返回 None。"""
    try:
        with Image.open(EMOTE_DIR / f"{name}.png") as img:
            return img.convert("RGBA")
    except OSError:
        return None


def line(name: str, seed: object) -> str:
    """同一局（同一个 seed）总是同一句，换一局换一句。"""
    lines = LINES.get(name) or LINES["thinking"]
    digest = hashlib.md5(str(seed).encode("utf-8")).digest()
    return lines[digest[0] % len(lines)]


def for_match(win: bool, losing_streak: int = 0, trophy_change: int = 0, record_broken: bool = False) -> str:
    if win:
        return "respect" if record_broken else "happy"
    if losing_streak >= 3:
        return "dying"
    if trophy_change <= -50:
        return "scared"
    return "sad"


def for_team(wins: int, total: int) -> str:
    if wins == total:
        return "cooperate"
    return "sad" if wins == 0 else "sorry"


def for_rate(win_rate: float, games: int) -> str:
    if games == 0:
        return "call"
    if win_rate >= 0.6:
        return "playingcool"
    if win_rate >= 0.4:
        return "noproblem"
    return "thinking"
