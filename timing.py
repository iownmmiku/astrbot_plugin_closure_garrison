"""每条指令的分段耗时：森空岛、存档、素材、点评、出图、发送各占了多少时间，写进指令日志那一行。

同一段里同时进行的几件事（比如群排行同时拉三个人的战绩）按重叠后的实际时长算，不重复累加；
不同段之间可能重叠（点评和素材下载同时进行），所以各段加起来不一定等于总耗时。
不在指令里（后台轮询、播报）时什么也不记。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

ORDER = ("森空岛", "存档", "素材", "点评", "出图", "发送")


class Phases:
    def __init__(self):
        self._lock = threading.Lock()  # 出图在线程里跑
        self._active: dict[str, tuple[int, float]] = {}  # 段名 -> (正在进行几件, 从什么时候开始)
        self.totals: dict[str, float] = {}

    def enter(self, name: str) -> None:
        with self._lock:
            count, since = self._active.get(name, (0, 0.0))
            self._active[name] = (count + 1, time.perf_counter() if count == 0 else since)

    def leave(self, name: str) -> None:
        with self._lock:
            count, since = self._active[name]
            if count > 1:
                self._active[name] = (count - 1, since)
                return
            del self._active[name]
            self.totals[name] = self.totals.get(name, 0.0) + time.perf_counter() - since

    def summary(self) -> str:
        """「森空岛 1520 ms · 出图 210 ms」；不到 1 ms 的段不写，什么都没记时是空串。"""
        names = [n for n in ORDER if n in self.totals] + sorted(n for n in self.totals if n not in ORDER)
        return " · ".join(
            f"{name} {self.totals[name] * 1000:.0f} ms" for name in names if self.totals[name] >= 0.0005
        )


_current: ContextVar[Phases | None] = ContextVar("weishu_phases", default=None)


@contextmanager
def measure() -> Iterator[Phases]:
    """包住一条指令；里面（包括它开的子任务和 to_thread）的 phase() 都记到返回的这张表上。"""
    phases = Phases()
    token = _current.set(phases)
    try:
        yield phases
    finally:
        _current.reset(token)


@contextmanager
def phase(name: str) -> Iterator[None]:
    """记一段耗时；不在 measure() 里时什么也不做。可以包 await。"""
    phases = _current.get()
    if phases is None:
        yield
        return
    phases.enter(name)
    try:
        yield
    finally:
        phases.leave(name)
