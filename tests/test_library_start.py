# Startup and pagination regression tests.
"""Bounded Plex reads and startup without a foreground dashboard."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from custom_components.mediarr import library as m


class LibraryStart(unittest.IsolatedAsyncioTestCase):
    async def test_order_and_limit(self):
        client = object.__new__(m.LibraryClient)
        active = peak = 0

        async def get(source, path, **params):
            nonlocal active, peak
            offset = params["X-Plex-Container-Start"]
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(.01 if offset == 100 else 0)
            active -= 1
            return {"MediaContainer": {"totalSize": 721,
                    "Metadata": list(range(offset, min(offset + 100, 721)))}}

        client.get = get
        self.assertEqual(await m.plex_records(client.get, {}, "1"), list(range(721)))
        self.assertEqual(peak, 3)

    async def test_short_pages_and_empty_page(self):
        client = object.__new__(m.LibraryClient)
        pages = [[1, 2], [3], []]
        client.get = AsyncMock(side_effect=[
            {"MediaContainer": {"totalSize": 4, "Metadata": page}} for page in pages])
        with self.assertRaises(m.MediaDetailsError):
            await m.plex_records(client.get, {}, "1")
        self.assertEqual([c.kwargs["X-Plex-Container-Start"] for c in client.get.call_args_list],
                         [0, 2, 3])

    async def test_startup_uses_regular_snapshot_only_with_plex(self):
        client = object.__new__(m.LibraryClient)
        client.hass = SimpleNamespace(data={})
        client.snapshot = AsyncMock()
        with patch.object(m, "configured_sources", return_value=[]) as sources:
            await client.warm_library()
            client.snapshot.assert_not_awaited()
            sources.return_value = [{"provider": "plex"}]
            await client.warm_library()
            client.snapshot.assert_awaited_once_with()

    async def test_invalid_page_rejected(self):
        for bad in [{"offset": 1}, {"totalSize": "unknown"}, {"Metadata": None}]:
            with self.assertRaises(m.MediaDetailsError):
                await m.plex_records(AsyncMock(return_value={"MediaContainer": bad}), {}, "1")
