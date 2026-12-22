# Private, bounded Plex library renditions.
from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import closing
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import time

import aiohttp
from aiohttp import web

_LOGGER = logging.getLogger(__name__)
MAX_IMAGE = 5 * 1024 * 1024
DISK_BYTES = 128 * 1024 * 1024
DAY = 86400
SIZES = {"thumb": (360, 540), "art": (1280, 720)}
TYPES = {"image/jpeg", "image/png", "image/webp", "image/avif", "image/gif"}
ERRORS = {404: web.HTTPNotFound, 502: web.HTTPBadGateway}


def _matches(body, mime):
    """Reject error pages even if an upstream proxy labels them as images."""
    if mime == "image/webp":
        return body[:4] == b"RIFF" and body[8:12] == b"WEBP"
    if mime == "image/avif":
        return body[4:12] in (b"ftypavif", b"ftypavis")
    return body.startswith({
        "image/jpeg": b"\xff\xd8\xff",
        "image/png": b"\x89PNG\r\n\x1a\n",
        "image/gif": (b"GIF87a", b"GIF89a"),
    }[mime])


def _error(status):
    headers = {"Cache-Control": "no-store"}
    if status == 413:
        return web.HTTPRequestEntityTooLarge(
            max_size=MAX_IMAGE, actual_size=MAX_IMAGE + 1, headers=headers
        )
    return ERRORS[status](headers=headers)


def _disk(directory, key, value=None):
    """Run only on the HA executor. Persist no URLs, credentials or item names."""
    digest = hashlib.sha256(json.dumps((key, SIZES[key[2]])).encode()).hexdigest()
    directory = Path(directory)
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        return None
    path = directory / "renditions.sqlite"
    if path.is_symlink():
        return None
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS images "
                   "(id TEXT PRIMARY KEY, created INTEGER, mime TEXT, body BLOB)")
        now = int(time.time())
        if value is None:
            row = db.execute(
                "SELECT body, mime FROM images WHERE id=? AND created BETWEEN ? AND ? "
                "AND length(body) BETWEEN 1 AND ?", (digest, now-DAY+1, now, MAX_IMAGE)
            ).fetchone()
            if row and row[1] in TYPES and _matches(*row):
                return row
            return None
        body, mime = value
        db.execute("INSERT OR REPLACE INTO images VALUES (?, ?, ?, ?)",
                   (digest, now, mime, body))
        db.execute("DELETE FROM images WHERE created<=?", (now-DAY,))
        db.execute("DELETE FROM images WHERE rowid IN (SELECT rowid FROM "
                   "(SELECT rowid, sum(length(body)) OVER (ORDER BY rowid DESC) AS bytes, "
                   "row_number() OVER (ORDER BY rowid DESC) AS pos FROM images) "
                   "WHERE bytes>? OR pos>4096)", (DISK_BYTES,))


async def _fetch(get, key):
    _, number, kind, revision = key
    path = f"/library/metadata/{number}/{kind}"
    width, height = SIZES[kind]
    params = {"url": path + (f"?v={revision}" if revision else ""), "width": width, "height": height,
              "minSize": 0, "upscale": 0}
    for route, query in (("/photo/:/transcode", params), (path, None)):
        async with get(route, params=query) as response:
            if query and response.status in (400, 404, 405, 415, 501):
                continue  # Older Plex without photo transcoding.
            if response.status == 413 or (response.status == 200 and (response.content_length or 0) > MAX_IMAGE):
                raise _error(413)
            if response.status != 200 or response.content_type not in TYPES:
                raise _error(404 if response.status < 500 else 502)
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                if len(body) + len(chunk) > MAX_IMAGE:
                    raise _error(413)
                body.extend(chunk)
            if not _matches(body, response.content_type):
                raise _error(404)
            return bytes(body), response.content_type


class Artwork:
    def __init__(self, hass, cache):
        self.hass = hass
        self.cache = cache
        self.slots = asyncio.Semaphore(4)
        self.banners = asyncio.Semaphore(2)
        self.locks = {}
        self.failed = OrderedDict()
        self.disk_lock = asyncio.Lock()

    async def disk(self, key, value=None):
        if not key[3] or not hasattr(self.hass, "config"):
            return None
        async with self.disk_lock:
            try:
                return await self.hass.async_add_executor_job(
                    _disk, self.hass.config.path(".mediarr-artwork"), key, value
                )
            except (OSError, sqlite3.Error):
                _LOGGER.debug("Artwork disk cache unavailable")
                return None

    async def load(self, key, get):
        # Waiters recheck both caches and failures. A cancelled leader releases
        # its slot and the next waiter may safely retry.
        state = self.locks.setdefault(key, [asyncio.Lock(), 0])
        state[1] += 1
        start = time.monotonic()
        try:
            async with state[0]:
                cached = self.cache.get(key)
                if cached and time.monotonic()-cached[0] < (DAY if key[3] else 300):
                    self.cache.move_to_end(key)
                    return cached[1:], "memory"
                failure = self.failed.get(key)
                if failure and failure[0] > time.monotonic():
                    raise _error(failure[1])
                self.failed.pop(key, None)
                value = await self.disk(key)
                origin = "disk"
                if not value:
                    origin = "plex"
                    try:
                        async with asyncio.timeout(25):
                            if key[2] == "art":
                                async with self.banners:
                                    value = await self.fetch(get, key, start)
                            else:
                                value = await self.fetch(get, key, start)
                    except (aiohttp.ClientError, TimeoutError, web.HTTPException) as exc:
                        status = exc.status if isinstance(exc, web.HTTPException) else 502
                        delay = {413: 300, 404: 60, 502: 5}[status]
                        self.failed[key] = (time.monotonic()+delay, status)
                        if len(self.failed) > 1024:
                            self.failed.popitem(last=False)
                        raise _error(status) from None
                body, mime = value
                item = (body, mime, '"' + hashlib.sha256(body).hexdigest() + '"')
                self.cache[key] = (time.monotonic(), *item)
                self.cache.move_to_end(key)
                while len(self.cache) > 256 or sum(len(v[1]) for v in self.cache.values()) > 32*1024*1024:
                    self.cache.popitem(last=False)
                return item, origin
        finally:
            state[1] -= 1
            if not state[1]:
                del self.locks[key]

    async def fetch(self, get, key, start):
        async with self.slots:
            sent = time.monotonic()
            try:
                async with asyncio.timeout(15):
                    value = await _fetch(get, key)
            finally:
                _LOGGER.debug("Artwork %s before_plex_ms=%.1f plex_ms=%.1f",
                              key[2], (sent-start)*1000, (time.monotonic()-sent)*1000)
            # Bound bodies retained while writes contend for the executor.
            await self.disk(key, value)
            return value
