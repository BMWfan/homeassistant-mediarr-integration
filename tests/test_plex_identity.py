"""Stable keys for notification routes, independent of title or image search."""
import unittest
from unittest.mock import AsyncMock, Mock
from xml.etree.ElementTree import Element

from custom_components.mediarr.server.plex import (
    PlexMediarrSensor,
    _resolve_connection_config,
)


class PlexIdentityTests(unittest.IsolatedAsyncioTestCase):
    def test_stale_ha_entry_does_not_fall_back_to_manual_credentials(self):
        config_entries = Mock()
        config_entries.async_entries.return_value = [Mock(domain="plex")]
        config_entries.async_get_entry.return_value = None
        hass = Mock(config_entries=config_entries)

        resolved = _resolve_connection_config(
            hass,
            {
                "auth_method": "home_assistant_plex",
                "plex_entry_id": "stale-entry",
                "url": "https://other.invalid",
                "token": "synthetic-manual-token",
            },
        )

        self.assertIsNone(resolved)

    def test_manual_configuration_still_resolves_without_ha_selection(self):
        hass = Mock()

        resolved = _resolve_connection_config(
            hass,
            {"url": "plex.invalid", "token": "synthetic-manual-token"},
        )

        self.assertEqual(
            resolved,
            {
                "entry_id": None,
                "url": "http://plex.invalid",
                "token": "synthetic-manual-token",
                "verify_ssl": True,
            },
        )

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
