# Synthetic Plex transports, with real image decoding on the executor.
import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from custom_components.mediarr.library import websocket_library
import unittest

from PIL import Image

from custom_components.mediarr.artwork import Artwork
from custom_components.mediarr.artwork_policy import Capacity, Comparison, resize


def jpeg(size):
    out = BytesIO()
    Image.new("RGB", size, "purple").save(out, "JPEG")
    return out.getvalue()


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.loader = Artwork(SimpleNamespace(async_add_executor_job=asyncio.to_thread), OrderedDict())
        self.calls = []
        self.original = jpeg((800, 1200))
        self.small = jpeg((360, 540))
        self.jobs = [(("scope", str(n), "thumb", "a"*16), None) for n in range(8)]
        self.delay = {True: .03, False: .001}

    @asynccontextmanager
    async def get(self, route, params):
        scaled = bool(params)
        self.calls.append((params["url"].split("?")[0] if scaled else route, scaled))
        await asyncio.sleep(self.delay[scaled])
        body = self.small if scaled else self.original

        async def chunks(size):
            yield body

        yield SimpleNamespace(status=200, content_length=len(body), content_type="image/jpeg",
                              content=SimpleNamespace(iter_chunked=chunks))

    async def test_both_routes_order_and_preference(self):
        for faster in (False, True):
            self.loader.cache.clear()
            self.loader.profiles.clear()
            self.calls.clear()
            self.delay = {faster: .001, not faster: .04}
            await self.loader.warm(self.jobs[:4], lambda _: self.get, lambda: True)
            self.assertEqual([x[1] for x in self.calls], [True, False, False, True]*2)
            for i in range(0, 8, 2):
                self.assertEqual(self.calls[i][0], self.calls[i+1][0])
            profile = self.loader.profile(self.jobs[0][0])
            self.assertEqual(profile.original, not faster)
            self.assertEqual(profile.summary()["pairs"], 4)
            self.assertNotIn("scope", str(profile.summary()))
            self.assertNotIn("metadata", str(profile.summary()))
            self.assertFalse(self.loader.profile(("other","1","thumb","")).original)
            await self.loader.load(self.jobs[4][0], self.get)
            self.assertEqual(len(self.calls), 9)
            self.assertEqual(self.calls[-1][1], faster)

    async def test_resize_bounds_and_junk(self):
        self.assertIsNone(resize(b"not an image", "thumb"))
        for size, kind, expected in [((800,1200),"thumb",(360,540)),
                                     ((1920,1080),"art",(1280,720)),
                                     ((120,200),"thumb",(120,200))]:
            with Image.open(BytesIO(resize(jpeg(size),kind))) as result:
                self.assertEqual(result.size, expected)

    async def test_foreground_never_waits_for_optional_comparison(self):
        probing = asyncio.Event()
        unblock = asyncio.Event()
        original = self.loader.measure

        async def measure(get, key, mode):
            if mode == "original":
                probing.set()
                await unblock.wait()
            return await original(get, key, mode)

        self.loader.measure = measure
        worker = asyncio.create_task(self.loader.warm(self.jobs[:1], lambda _: self.get, lambda: True))
        try:
            await asyncio.wait_for(probing.wait(), 2)
            hit = await asyncio.wait_for(self.loader.load(self.jobs[0][0], self.get), .5)
            self.assertEqual(hit[1], "memory")
        finally:
            unblock.set()
            await worker
        self.assertFalse(self.loader.profile(self.jobs[0][0]).pairs)

    async def test_coalesced_snapshot_diagnostics_are_admin_only(self):
        shared = dict(revision="one", complete=True, cache={}, groups={}, errors=[])
        client = SimpleNamespace(artwork=self.loader, image_urls={}, snapshot=AsyncMock(return_value=shared))
        tasks = []
        hass = SimpleNamespace(data={"mediarr":{"library_client":client}},
            async_create_background_task=lambda coro,*args,**kwargs: tasks.append(asyncio.create_task(coro)))
        for admin in (True, False):
            connection = SimpleNamespace(user=SimpleNamespace(is_admin=admin), send_result=Mock(),
                async_create_task=lambda coro: tasks.append(asyncio.create_task(coro)))
            websocket_library(hass, connection, {"id":1, "type":"mediarr/library"})
            await asyncio.gather(*tasks)
            self.assertEqual("artwork" in connection.send_result.call_args.args[1]["cache"], admin)
            self.assertEqual(shared["cache"], {})

    async def test_banner_queue_cannot_take_cover_slots(self):
        slots = Capacity()
        entered = asyncio.Event()

        async def banner():
            async with slots.slot(True):
                entered.set()
        async with slots.slot(True), slots.slot(True):
            task = asyncio.create_task(banner())
            await asyncio.sleep(0)
            self.assertFalse(entered.is_set())
            async with slots.slot(False), slots.slot(False):
                self.assertEqual(slots.limit, 4)
                self.assertTrue(slots.all_images.locked())
                self.assertFalse(entered.is_set())
        await asyncio.wait_for(task, 1)
        self.assertFalse(slots.all_images.locked())

    async def test_rotating_idle_batches(self):
        self.loader.hass.async_create_background_task = lambda coro, name: asyncio.create_task(coro)
        self.loader.warm = AsyncMock()
        rows = [dict(key=str(i),added=i,_image_source=0,_has_thumb=True,_has_art=True,
                     _thumb_revision="a"*16,_art_revision="b"*16) for i in range(10000)]
        args = [{"provider":"plex"}], rows, lambda _: "scope", lambda _: self.get, lambda: True
        batches = []
        for _ in range(2):
            self.loader.schedule(*args)
            await self.loader.worker
            jobs = self.loader.warm.call_args.args[0]
            self.assertEqual(len(jobs), 48)
            self.assertEqual(len(set(key for key,_ in jobs)), 48)
            batches.append([key for key, _ in jobs])
            self.loader.scheduled -= 901
        self.assertEqual(batches[0][:16], batches[1][:16])
        self.assertTrue(set(batches[0][16:]).isdisjoint(batches[1][16:]))

    async def test_idle_only_bounded_scope_and_cancellation(self):
        self.loader.hass.async_create_background_task = lambda coro, name: asyncio.create_task(coro)
        sources = [{"provider":"plex"}]
        rows = [dict(key=str(i),added=i,_image_source=0,_has_thumb=True,_has_art=True,
                     _thumb_revision="a"*16,_art_revision="b"*16) for i in range(10000)]
        args = sources, rows, lambda _: "scope", lambda _: self.get, lambda: False
        self.loader.schedule(*args)
        worker = self.loader.worker
        self.assertEqual(len(self.loader.warm_plan), 16)
        self.assertEqual(self.loader.warm_plan[0][1], "9999")
        self.loader.schedule(*args)
        self.assertIs(self.loader.worker, worker)
        await worker
        self.assertFalse(self.calls)
        self.loader.foreground = 1
        self.loader.schedule(sources, rows[:4], *args[2:-1], lambda: True)
        await asyncio.sleep(.25)
        self.assertFalse(self.calls)
        self.loader.stop()
        with self.assertRaises(asyncio.CancelledError):
            await self.loader.worker

    def test_incomplete_or_inconclusive_pairs_do_not_change_default(self):
        profile = Comparison()
        profile.pairs = [((3,4,50,5), (9,10,5,5))]*3
        self.assertFalse(profile.original)
        profile.pairs = [((8,9,50,5), (9,10,5,5))]*4
        self.assertFalse(profile.original)

    async def test_complete_refresh_schedules_work_without_awaiting_images(self):
        from custom_components.mediarr.library import LibraryClient
        client = object.__new__(LibraryClient)
        client.hass = self.loader.hass
        client.artwork = self.loader
        client.hass.async_create_background_task = lambda coro, name: asyncio.create_task(coro)
        row = dict(key="7", added=123, _image_source=0, _has_thumb=True, _thumb_revision="a"*16)
        result = {"complete": False, "groups": {"plex": [row]}}
        client._collect_snapshot = AsyncMock(return_value=result)
        sources = [{"provider":"plex"}]
        await client._fetch_snapshot(sources)
        self.assertIsNone(self.loader.worker)
        result["complete"] = True
        self.assertIs(await client._fetch_snapshot(sources), result)
        self.assertFalse(self.loader.worker.done())
        self.loader.stop()
        with self.assertRaises(asyncio.CancelledError):
            await self.loader.worker

    async def test_prepared_cache_does_not_trigger_extra_comparisons(self):
        key = self.jobs[0][0]
        await self.loader.load(key, self.get)
        self.loader.last_request = 0
        await self.loader.warm(self.jobs[:1], lambda _: self.get, lambda: True)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.loader.profile(key).summary()["status"], "insufficient_data")

    async def test_disk_hit_preserves_remaining_lifetime(self):
        from unittest.mock import patch
        from custom_components.mediarr import artwork
        key = self.jobs[0][0]
        self.loader.disk = AsyncMock(return_value=(self.small, "image/jpeg", 50))
        with patch.object(artwork.time, "time", return_value=50+7*86400-10):
            self.assertEqual((await self.loader.load(key, self.get))[1], "disk")
        self.assertAlmostEqual(artwork.time.monotonic()-self.loader.cache[key][0],
                               7*86400-10, delta=1)
        self.loader.disk = AsyncMock(return_value=None)
        self.loader.cache[key] = (self.loader.cache[key][0]-11, *self.loader.cache[key][1:])
        self.assertEqual((await self.loader.load(key, self.get))[1], "plex")

    async def test_warm_skips_missing_items_and_stops_on_outage(self):
        from aiohttp import web
        self.loader.load = AsyncMock(side_effect=[web.HTTPNotFound(), web.HTTPNotFound(), None])
        await self.loader.warm(self.jobs[:3], lambda _: self.get, lambda: True)
        self.assertEqual(self.loader.load.await_count, 3)
        self.loader.load = AsyncMock(side_effect=web.HTTPBadGateway())
        await self.loader.warm(self.jobs, lambda _: self.get, lambda: True)
        self.assertEqual(self.loader.load.await_count, 2)

    async def test_persistence_bounds_include_active_write_and_stop(self):
        from unittest.mock import patch
        from custom_components.mediarr import artwork
        self.loader.hass.config = SimpleNamespace()
        self.loader.hass.async_create_background_task = lambda coro, name: asyncio.create_task(coro)
        stalled = asyncio.Event()
        async def hold(key, value):
            await stalled.wait()
        self.loader.disk = hold
        with patch.object(artwork, "PENDING_BYTES", 10):
            for key, _ in self.jobs:
                self.loader.persist(key, (b"1234", "image/jpeg"))
                await asyncio.sleep(0)
            self.assertEqual(self.loader.pending_bytes, 8)
            self.assertEqual(len(self.loader.pending), 2)
            await self.loader.stop_writer()
            self.assertFalse(self.loader.pending)
            self.assertEqual(self.loader.pending_bytes, 0)
        with patch.object(artwork, "PENDING_COUNT", 2):
            for key, _ in self.jobs:
                self.loader.persist(key, (b"12", "image/jpeg"))
            self.assertEqual(len(self.loader.pending), 2)
            await self.loader.stop_writer()
            self.assertFalse(self.loader.pending)

    async def test_unload_does_not_clear_replacement_writer(self):
        self.loader.hass.config = SimpleNamespace()
        self.loader.hass.async_create_background_task = lambda coro, name: asyncio.create_task(coro)
        resume = asyncio.Event()
        async def hold(key, value):
            await resume.wait()
        self.loader.disk = hold
        value = (self.small, "image/jpeg")
        self.loader.persist(self.jobs[0][0], value)
        await asyncio.sleep(0)
        old = self.loader.writer
        old.add_done_callback(lambda _: self.loader.persist(self.jobs[1][0], value))
        await self.loader.stop_writer()
        self.assertIsNot(old, self.loader.writer)
        self.assertIn(self.jobs[1][0], self.loader.pending)
        resume.set()
        await self.loader.writer
        self.assertEqual(self.loader.pending_bytes, 0)
