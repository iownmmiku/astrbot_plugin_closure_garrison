"""卡片素材（干员头像、装备 / 盟约 / 分队图标、赛季背景）的本地缓存和并发预取。

渲染前先用 prefetch 把这张卡要用、本地还没有的图并发下载进缓存，渲染时就只读磁盘；
原来渲染里逐张串行下载的逻辑保留为兜底。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import time
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image

from .bonds import equipment_ids
from .render_support import validate_dimensions

MAX_BYTES = 12 * 1024 * 1024
CACHE_DAYS = 30  # 图片缓存超过这么多天没用到就删（下次要用时重新下载）


def cache_file(cache_dir: Path, url: str) -> Path:
    return cache_dir / hashlib.sha256(url.encode()).hexdigest()


def decode(body: bytes) -> Image.Image:
    with Image.open(BytesIO(body)) as img:
        validate_dimensions(img)
        return img.convert("RGBA")


def save(cache_dir: Path, url: str, body: bytes) -> None:
    """先写临时文件再改名，并发的两次渲染只会看到完整的图。"""
    fd, name = tempfile.mkstemp(dir=cache_dir)
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(body)
        os.replace(name, cache_file(cache_dir, url))
    finally:
        Path(name).unlink(missing_ok=True)


def touch(path: Path) -> None:
    """渲染用到缓存里的图时记一下（修改时间一天最多改一次），清理时按它判断还用不用。"""
    try:
        if time.time() - path.stat().st_mtime > 86400:
            os.utime(path)
    except OSError:
        pass


def prune(cache_dir: Path, max_age_days: int = CACHE_DAYS) -> tuple[int, int]:
    """删掉 max_age_days 天没用到的缓存图，以及写到一半留下、超过一天的临时文件；返回 (张数, 字节数)。"""
    now = time.time()
    count = size = 0
    if not cache_dir.is_dir():
        return 0, 0
    for path in cache_dir.iterdir():
        try:
            stat = path.stat()
            if not path.is_file():
                continue
            age = now - stat.st_mtime
            if age > max_age_days * 86400 or (path.name.startswith("tmp") and age > 86400):
                path.unlink()
                count, size = count + 1, size + stat.st_size
        except OSError:
            continue
    return count, size


def missing(cache_dir: Path, urls) -> list[str]:
    return sorted({u for u in urls if u and u.startswith("https://") and not cache_file(cache_dir, u).exists()})


async def _download(client: httpx.AsyncClient, url: str) -> bytes:
    body = bytearray()
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > MAX_BYTES:
                raise ValueError("图片过大")
    return bytes(body)


async def prefetch(
    cache_dir: Path,
    urls,
    proxy: str = "",
    concurrency: int = 8,
    timeout: float = 8.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """并发下载缺的图，返回成功缓存的张数。单张失败只是跳过，渲染时会画占位。"""
    todo = missing(cache_dir, urls)
    if not todo:
        return 0
    cache_dir.mkdir(parents=True, exist_ok=True)
    gate = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(
        proxy=None if transport else (proxy or None), trust_env=False, timeout=timeout, transport=transport
    ) as client:

        async def one(url: str) -> int:
            async with gate:
                try:
                    body = await _download(client, url)
                    await asyncio.to_thread(decode, body)
                    save(cache_dir, url, body)
                    return 1
                except (httpx.HTTPError, OSError, ValueError, Image.DecompressionBombError):
                    return 0

        return sum(await asyncio.gather(*(one(url) for url in todo)))


def card_urls(resource: dict, *, records=(), char_ids=(), item_ids=(), players=(),
              bonds: bool = False, portraits: bool = False) -> set[str]:
    """一张卡要用的素材地址：赛季背景和 Logo、分队图标（来自 records）、盟约图标（bonds=True 时）、
    单局用半身像，其余卡片用头像。另有指定装备的图标、玩家头像。"""
    chars = {c.get("charId"): c for c in resource.get("chars") or ()}
    items = {i.get("itemId"): i for i in resource.get("items") or ()}
    bond_map = {b.get("bondId"): b for b in resource.get("bonds") or ()}
    bands = {s.get("strategyId"): s for s in resource.get("strategies") or ()}
    image = (resource.get("image") or [{}])[0] or {}
    urls = {image.get("logoPc") or image.get("logoMobile")}
    if not portraits:
        urls.add(image.get("backgroundPc") or image.get("backgroundMobile"))
    for record in records:
        urls.add((bands.get(record.get("bandId")) or {}).get("iconUrl"))
        if bonds:
            for row in record.get("bondInfo") or ():
                if row.get("activate"):
                    urls.add((bond_map.get(row.get("bondId")) or {}).get("iconUrl"))
    field = "halfBodyUrl" if portraits else "avatarUrl"
    urls.update((chars.get(c) or {}).get(field) for c in char_ids)
    urls.update((items.get(i) or {}).get("iconUrl") for i in item_ids)
    urls.update(p.get("avatar_url") for p in players)
    return {u for u in urls if u}


def squad_ids(records) -> tuple[set[str], set[str]]:
    """这些对局阵容里出现的干员和装备。"""
    chars, items = set(), set()
    for record in records:
        for member in record.get("chessSquad") or ():
            char_id = (member.get("chessInfo") or {}).get("charId") or member.get("charId")
            if char_id:
                chars.add(char_id)
            items.update(equipment_ids(member))
    return chars, items
