# Unit tests with no real services
"""Synthetic artwork benchmark tests."""
import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from custom_components.mediarr.artwork_benchmark import COUNT, ORDER, run, select, setup
from custom_components.mediarr.snapshot_cache import source_scope


class BenchmarkTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.rows = [{"key": str(i), "media_type": "movie", "_image_source": 0, "_has_thumb": True,
                      "_thumb_revision": "a"*16} for i in range(COUNT)]
        self.keys = select(self.rows, 0, "thumb")

    async def test_mirrored_batches(self):
        calls = []
        active = 0

        async def measure(get, key, mode):
            nonlocal active
            active += 1
            calls.append((key, mode, active))
            await asyncio.sleep(.002)
            active -= 1
            return None, (1, 2, 300, 100)

        result = {}
        await run(SimpleNamespace(measure=measure), None, self.keys, lambda: True, result)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["completed"], COUNT * 10)
        self.assertEqual(len(result["batches"]), 8)
        for i, (mode, cap) in enumerate(ORDER + ORDER[::-1]):
            batch = result["batches"][i]
            group = calls[(i+2)*COUNT:(i+3)*COUNT]
            self.assertEqual([(k, m) for k, m, _ in group], [(k, mode) for k in self.keys])
            self.assertEqual(max(n for _, _, n in group), cap)
            self.assertEqual(batch["received_bytes"], COUNT * 300)
            self.assertGreater(batch["queue_max_ms"], 0)
            self.assertGreater(batch["row_ms"], batch["first_ms"])
        self.assertNotIn("aaaaaaaa", json.dumps(result))

    async def test_fail_closed(self):
        async def fail(*args):
            raise ValueError("private")
        for valid, expected in [(False, "interrupted"), (True, "failed")]:
            result = {}
            await run(SimpleNamespace(measure=fail), None, self.keys, lambda: valid, result)
            self.assertEqual(result, {"status": expected})
        self.assertEqual(select(self.rows, 1, "thumb"), [])
        self.assertEqual(select(self.rows, 0, "art"), [])
        self.assertEqual(len(select([self.rows[0]]*10, 0, "thumb")), 1)

    async def test_admin_start_status_cancel(self):
        sources = [{"provider": "plex", "url": "https://example.invalid"}]
        cache = SimpleNamespace(scope=source_scope(sources),
                                data={"complete": True, "groups": {"plex": self.rows}})
        artwork = SimpleNamespace(worker=None, generation=0, idle=lambda: True)
        data = {"library_client": SimpleNamespace(artwork=artwork, _snapshot_cache=cache)}
        hass = SimpleNamespace(data={"mediarr": data},
                               async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        conn = Mock()
        with patch("homeassistant.components.websocket_api.async_register_command") as register, \
                patch("custom_components.mediarr.library.configured_sources", return_value=sources):
            setup(hass)
            setup(hass)
            register.assert_called_once()
            command = register.call_args.args[1].__wrapped__
            msg = dict(id=1, action="start", source=0, kind="thumb")
            conn.user.is_admin = False
            await command(hass, conn, msg)
            self.assertEqual(conn.send_error.call_args.args[1], "unauthorized")
            conn.user.is_admin = True
            await command(hass, conn, msg)
            self.assertEqual(conn.send_result.call_args.args[1]["status"], "running")
            await command(hass, conn, msg)
            self.assertEqual(conn.send_error.call_args.args[1], "busy")
            await command(hass, conn, dict(msg, action="cancel"))
            await asyncio.sleep(0)
            await command(hass, conn, dict(msg, action="status"))
            self.assertEqual(conn.send_result.call_args.args[1]["status"], "cancelled")
            await command(hass, conn, msg)
            self.assertEqual(conn.send_error.call_args.args[1], "busy")

    async def test_incomplete_refresh_invalidates_identical_keys(self):
        sources = [{"provider": "plex"}]
        cache = SimpleNamespace(scope=source_scope(sources),
                                data={"complete": True, "groups": {"plex": self.rows}})
        async def change(*args):
            cache.data = {**cache.data, "complete": False}
            return None, (1, 2, 3, 4)
        artwork = SimpleNamespace(worker=None, generation=0, idle=lambda: True, measure=change)
        data = {"library_client": SimpleNamespace(artwork=artwork, _snapshot_cache=cache)}
        hass = SimpleNamespace(data={"mediarr": data},
                               async_create_background_task=lambda coro, name: asyncio.create_task(coro))
        conn = Mock()
        conn.user.is_admin = True
        with patch("homeassistant.components.websocket_api.async_register_command") as register, \
                patch("custom_components.mediarr.library.configured_sources", return_value=sources):
            setup(hass)
            await register.call_args.args[1].__wrapped__(
                hass, conn, dict(id=1, action="start", source=0, kind="thumb"))
            await artwork.diagnostic
            self.assertEqual(data["artwork_diagnostic"]["report"]["status"], "interrupted")

    async def test_foreground_cancels_pending_measurement(self):
        from custom_components.mediarr.artwork import Artwork
        from unittest.mock import AsyncMock
        artwork = Artwork(None, {})
        artwork._load = AsyncMock(return_value=None)
        artwork.diagnostic = asyncio.create_task(asyncio.sleep(60))
        await artwork.load(self.keys[0], None)
        with self.assertRaises(asyncio.CancelledError):
            await artwork.diagnostic

    async def test_source_change_after_priming(self):
        calls = []
        async def sample(get, key, mode):
            calls.append(mode)
            return None, (1, 2, 3, 4)
        result = {}
        await run(SimpleNamespace(measure=sample), None, self.keys, lambda: True,
                  result, lambda: len(calls) < COUNT * 2)
        self.assertEqual(len(calls), COUNT * 2)
        self.assertEqual(result["status"], "interrupted")
        self.assertNotIn("batches", result)
        rows = [dict(self.rows[0], media_type="tv", added=9), dict(self.rows[1], added=2)]
        self.assertEqual(select(rows, 0, "thumb"), self.keys[1:2])

    async def test_first_pass_separate_from_warm_batches_and_balanced_after_413(self):
        from aiohttp import web
        calls = []
        async def sample(get, key, mode):
            calls.append((key, mode))
            if key == self.keys[1] and mode == "original":
                raise web.HTTPRequestEntityTooLarge(max_size=10, actual_size=11)
            ready = (40 if mode == "original" else 90) if len(calls) <= 18 else 7
            return None, (2, ready, 30, 20)

        spare = (None, "88", "thumb", "a"*16)
        result = {}
        await run(SimpleNamespace(measure=sample), None, self.keys+[spare], lambda: True, result)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["oversized_originals"], 1)
        self.assertEqual(result["first_pass"]["original_wins"], 8)
        self.assertEqual(result["first_pass"]["transcode_wins"], 0)
        self.assertEqual(result["first_pass"]["transcode"]["first_in_pair_median_ms"], 90)
        self.assertEqual([m for _, m in calls[:18:2]],
                         ["original", "transcode", "transcode", "original", "transcode",
                          "original", "transcode", "original", "transcode"])
        self.assertEqual(len(calls), 82)
        for i, batch in enumerate(result["batches"]):
            self.assertEqual(batch["ready_median_ms"], 7)
            self.assertEqual([k for k, _ in calls[18+8*i:26+8*i]],
                             self.keys[:1]+self.keys[2:]+[spare])
        result = {}
        await run(SimpleNamespace(measure=sample), None, self.keys, lambda: True, result)
        self.assertEqual(result["status"], "insufficient_data")
        self.assertNotIn("batches", result)
        self.assertNotIn("first_pass", result)

    def test_candidate_budget(self):
        rows = [dict(self.rows[0], key=str(i)) for i in range(1000)]
        self.assertEqual(len(select(rows, 0, "thumb")), 10)
