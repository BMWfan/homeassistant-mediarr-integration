# Home Assistant integration module
"""Opt-in paired diagnostic. No Mediarr cache reads, writes or policy changes."""
import asyncio
import re
from statistics import median
import time

COUNT = 8
ORDER = (("original", 2), ("transcode", 4), ("transcode", 2), ("original", 4))
TIMEOUT = 180


class Interrupted(Exception):
    """Do not publish partial samples as a valid comparison."""


def select(rows, source, kind):
    keys = {}
    def added(row):
        try:
            return int(row.get("added") or 0)
        except (ValueError, TypeError):
            return 0
    movies = (r for r in rows if r.get("media_type") == "movie" and r.get("_image_source") == source)
    for row in sorted(movies, key=added, reverse=True):
        number = str(row.get("key", ""))
        revision = row.get(f"_{kind}_revision")
        if (row.get("_image_source") == source and row.get(f"_has_{kind}")
                and re.fullmatch(r"[0-9]{1,19}", number)
                and isinstance(revision, str) and re.fullmatch("[a-f0-9]{16}", revision)):
            keys.setdefault(number, (None, number, kind, revision))
            if len(keys) == COUNT:
                break
    return list(keys.values())


async def compare(keys, measure, valid, report, current=lambda: True):
    """Prime both paths, then run mirrored rounds against the identical row."""
    if len(keys) != COUNT:
        raise ValueError("Incomplete sample")
    completed = 0

    async def request(key, mode):
        nonlocal completed
        if not valid():
            raise Interrupted
        async with asyncio.timeout(15):
            metrics = await measure(key, mode)
        if not valid():
            raise Interrupted
        completed += 1
        report.update(completed=completed)
        return metrics

    for index, key in enumerate(keys):
        if not current():
            raise Interrupted
        modes = ("original", "transcode")
        for mode in modes[::-1] if index % 2 else modes:
            await request(key, mode)

    batches = []
    for mode, limit in ORDER + ORDER[::-1]:
        if not current():
            raise Interrupted
        semaphore = asyncio.Semaphore(limit)
        started = time.monotonic()

        async def sample(key):
            async with semaphore:
                queued = (time.monotonic() - started) * 1000
                metrics = await request(key, mode)
                return (*metrics, queued, (time.monotonic() - started) * 1000)

        tasks = [asyncio.create_task(sample(key)) for key in keys]
        try:
            samples = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        fetch, ready, received, output, queue, end = zip(*samples)
        batches.append({
            "mode": mode, "limit": limit,
            "row_ms": round(max(end), 1), "first_ms": round(min(end), 1),
            "queue_max_ms": round(max(queue), 1),
            "queue_median_ms": round(median(queue), 1),
            "fetch_median_ms": round(median(fetch), 1),
            "ready_median_ms": round(median(ready), 1),
            "received_bytes": sum(received), "output_bytes": sum(output),
        })
    if not valid() or not current():
        raise Interrupted
    report.update(status="complete", batches=batches, count=COUNT)


async def run(artwork, get, keys, valid, report, current=lambda: True):
    async def measure(key, mode):
        _, metrics = await artwork.measure(get, key, mode)
        return metrics

    try:
        async with asyncio.timeout(TIMEOUT):
            await compare(keys, measure, valid, report, current)
    except asyncio.CancelledError:
        report.update(status="cancelled")
        raise
    except Interrupted:
        report.update(status="interrupted")
    except TimeoutError:
        report.update(status="timeout")
    except Exception:
        # Transport errors may contain private addresses.
        report.update(status="failed")


def setup(hass):
    from homeassistant.components import websocket_api
    from .library import DOMAIN, configured_sources, image_transport, source_scope, ws_schema

    data = hass.data[DOMAIN]
    if "artwork_diagnostic" in data:
        return
    state = data["artwork_diagnostic"] = {"report": {"status": "idle"}}

    @websocket_api.websocket_command({
        "type": "mediarr/artwork_benchmark",
        ws_schema.Optional("action", default="status"): ws_schema.In(["start", "status", "cancel"]),
        ws_schema.Optional("kind", default="thumb"): ws_schema.In(["thumb", "art"]),
        ws_schema.Optional("source", default=0): int,
    })
    @websocket_api.async_response
    async def command(hass, connection, msg):
        def error(code):
            connection.send_error(msg["id"], code, "Artwork diagnostic unavailable.")

        if not connection.user.is_admin:
            return error("unauthorized")
        task = state.get("task")
        active = task and not task.done()
        if task and task.cancelled():
            state["report"]["status"] = "cancelled"
        if msg["action"] == "cancel" and active:
            task.cancel()
            state["report"]["status"] = "cancelled"
        if msg["action"] == "start":
            if active or time.monotonic() < state.get("next", 0):
                return error("busy")
            client = data["library_client"]
            artwork = client.artwork
            sources = configured_sources(hass)
            index, kind = msg["source"], msg["kind"]
            if (type(index) is not int or not 0 <= index < len(sources)
                    or sources[index]["provider"] != "plex"):
                return error("invalid_source")
            cache = getattr(client, "_snapshot_cache", None)
            if (not cache or cache.scope != source_scope(sources) or not cache.data
                    or not cache.data.get("complete")):
                return error("load_library")
            keys = select(cache.data["groups"]["plex"], index, kind)
            if len(keys) < COUNT:
                return error("insufficient_data")
            generation = artwork.generation
            scope = cache.scope
            selected = cache.data

            def valid():
                nonlocal selected
                if cache.scope != scope or not cache.data or not cache.data.get("complete"):
                    return False
                if selected is not cache.data:
                    if select(cache.data["groups"]["plex"], index, kind) != keys:
                        return False
                    selected = cache.data
                return (artwork.idle() and generation == artwork.generation
                        and not (artwork.worker and not artwork.worker.done())
                        and data.get("library_client") is client)

            if not valid():
                return error("foreground_or_warmup")
            report = {"kind": kind, "status": "running", "completed": 0}
            state.update(report=report, next=time.monotonic() + 240)
            state["task"] = artwork.diagnostic = hass.async_create_background_task(
                run(artwork, image_transport(hass, sources[index]), keys, valid, report,
                    lambda: configured_sources(hass) == sources),
                "mediarr-artwork-diagnostic")
        connection.send_result(msg["id"], dict(state["report"]))

    websocket_api.async_register_command(hass, command)
