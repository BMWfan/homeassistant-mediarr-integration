"""Stable keys for notification routes, independent of title or image search."""
import unittest
from unittest.mock import AsyncMock, Mock
from xml.etree.ElementTree import Element

from custom_components.mediarr.server.plex import PlexMediarrSensor


class PlexIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_key_is_scoped_to_movie_or_series(self):
        sensor = Mock()
        sensor._current_item_ids = set()
        sensor._get_plex_images = AsyncMock(return_value=("poster", "back", "main"))
        for kind, key, parent, expected in [
            ("movie", "12", "", ("movie", "12")),
            ("episode", "12", "47", ("tv", "47")),
            ("episode", "12", "", (None, None)),
            ("episode", "12", "0", (None, None)),
            ("movie", "../12", "", (None, None)),
            ("clip", "12", "", (None, None)),
        ]:
            item = Element("Video", type=kind, title="Same", ratingKey=key, grandparentRatingKey=parent)
            data = await PlexMediarrSensor._process_item(sensor, item)
            self.assertEqual((data.get("media_type"), data.get("plex_id")), expected)
            self.assertNotIn("tmdb_id", data)
