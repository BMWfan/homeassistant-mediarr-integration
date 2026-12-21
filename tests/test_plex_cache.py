# Synthetic Plex responses and a real temporary image cache.
import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, Mock
from xml.etree.ElementTree import Element, SubElement

from custom_components.mediarr.library import plex_item
from custom_components.mediarr.server.plex import PlexMediarrSensor


class PlexCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache = Path(directory.name)
        hass = Mock(async_add_executor_job=asyncio.to_thread)
        hass.config.path.return_value = directory.name
        self.response = MagicMock(status=200, content_type="image/jpeg")
        self.response.read = AsyncMock(return_value=b"first")
        self.session = MagicMock()
        self.session.get.return_value.__aenter__.return_value = self.response
        self.sensor = PlexMediarrSensor(hass, self.session, {
            "url": "http://plex.invalid", "token": "", "tmdb_api_key": "", "max_items": 10
        }, [1])
        root = Element("MediaContainer")
        self.movie = SubElement(root, "Video", type="movie", title="Orbit",
                                ratingKey="42", thumb="/library/metadata/42/thumb/1")
        self.sensor._fetch_recently_added = AsyncMock(return_value=root)
        self.sensor._enhanced_tmdb_search = AsyncMock(return_value=7)
        self.sensor._get_tmdb_images = AsyncMock(return_value=("/fallback", "", ""))

    async def poster(self):
        await self.sensor.async_update()
        return self.sensor._attributes["data"][0]["poster"]

    def file(self, url):
        self.assertTrue(url.startswith("/local/mediarr/cache/"))
        return self.cache / Path(url).name

    async def test_poster_revision(self):
        first = await self.poster()
        self.assertEqual(self.file(first).read_bytes(), b"first")
        self.assertEqual(await self.poster(), first)
        self.session.get.assert_called_once()
        self.movie.set("thumb", "/library/metadata/42/thumb/2")
        self.response.read.return_value = b"second"
        second = await self.poster()
        self.assertNotEqual(first, second)
        self.assertEqual(self.file(second).read_bytes(), b"second")
        self.assertIn(plex_item(self.movie.attrib)["_thumb_revision"], second)
        self.assertFalse(self.file(first).exists())
        self.assertEqual(self.session.get.call_count, 2)

    async def test_poster_fallback(self):
        await self.poster()
        self.movie.set("thumb", "/library/metadata/42/thumb/2")
        self.response.status = 503
        self.assertEqual(await self.poster(), "/fallback")
        self.response.status = 200
        self.response.read.return_value = b"recovered"
        self.assertEqual(self.file(await self.poster()).read_bytes(), b"recovered")

    async def test_server_isolation(self):
        first = await self.poster()
        self.sensor._base_url = "http://another.invalid"
        self.response.read.return_value = b"another"
        other = await self.poster()
        self.assertNotEqual(other, first)
        self.assertEqual(self.file(other).read_bytes(), b"another")
        self.assertEqual(self.file(first).read_bytes(), b"first")

    async def test_upgrade(self):
        legacy = self.cache / "plex_42_poster.jpg"
        legacy.write_bytes(b"old")
        unrelated = self.cache / "jellyfin_42_poster.jpg"
        unrelated.write_bytes(b"other")
        self.assertEqual(self.file(await self.poster()).read_bytes(), b"first")
        self.assertFalse(legacy.exists())
        self.assertTrue(unrelated.exists())

    async def test_series_and_art(self):
        item = {"grandparentThumb": "/show/thumb/1", "grandparentArt": "/show/art/1"}
        first = await self.sensor._get_plex_images(item, "9", is_show=True)
        item["grandparentThumb"] = "/show/thumb/2"
        second = await self.sensor._get_plex_images(item, "9", is_show=True)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(first[1], second[1])
        self.assertEqual(self.session.get.call_count, 3)

    async def test_incomplete_refresh_retains_cached_images(self):
        existing = self.file(await self.poster())
        legacy = self.cache / "plex_78_poster.jpg"
        legacy.write_bytes(b"old")
        self.sensor._sections = [1, 2]
        fetch = self.sensor._fetch_recently_added
        fetch.side_effect = [None, None, Element("MediaContainer"), None]
        for _ in range(2):
            await self.sensor.async_update()
            self.assertTrue(existing.exists())
            self.assertTrue(legacy.exists())
        fetch.side_effect = [Element("MediaContainer"), Element("MediaContainer")]
        await self.sensor.async_update()
        self.assertFalse(existing.exists())
        self.assertFalse(legacy.exists())

    async def test_reject_invalid_images_and_retry(self):
        self.response.content_type = "text/html"
        self.assertEqual(await self.poster(), "/fallback")
        self.response.content_type = "image/jpeg"
        self.response.read.return_value = b""
        self.assertEqual(await self.poster(), "/fallback")
        self.response.read.return_value = b"valid"
        self.assertEqual(self.file(await self.poster()).read_bytes(), b"valid")

    async def test_origin_and_header(self):
        self.movie.set("thumb", "https://other.invalid/image")
        self.assertEqual(await self.poster(), "/fallback")
        self.session.get.assert_not_called()
        self.movie.set("thumb", "/library/metadata/42/thumb/1?version=2")
        await self.poster()
        args, kwargs = self.session.get.call_args
        self.assertEqual(args[0], "http://plex.invalid/library/metadata/42/thumb/1?version=2")
        self.assertFalse(kwargs["allow_redirects"])
        self.assertIn("X-Plex-Token", kwargs["headers"])
