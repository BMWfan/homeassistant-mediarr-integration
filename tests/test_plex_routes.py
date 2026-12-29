"""Synthetic Plex route selection and recovery tests."""

import unittest

from custom_components.mediarr.server.plex import PlexRouteClient


class Response:
    def __init__(self, status, payload=None):
        self.status = status
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def json(self, **kwargs):
        return self.payload

    async def text(self):
        return self.payload if isinstance(self.payload, str) else ""

    async def read(self):
        return self.payload if isinstance(self.payload, bytes) else b""


class Session:
    def __init__(self):
        self.calls = []
        self.local_up = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.endswith("/identity"):
            return Response(200, {"MediaContainer": {"machineIdentifier": "server-fixture"}})
        if url.startswith("http://local.invalid"):
            return Response(200 if self.local_up else 503, {"MediaContainer": {"Directory": []}})
        if url.startswith("https://direct.invalid"):
            return Response(200, {"MediaContainer": {"Directory": []}})
        return Response(503)


class PlexRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_failover_then_higher_priority_recovery(self):
        session = Session()
        client = PlexRouteClient(
            session,
            "synthetic-token",
            {
                "url": "https://direct.invalid",
                "server_identity": "server-fixture",
                "connections": [
                    {"uri": "http://local.invalid", "local": True},
                    {"uri": "https://direct.invalid", "is_plex_direct": True},
                ],
            },
        )

        first, route = await client.fetch("/library/sections")
        self.assertEqual(route["url"], "https://direct.invalid")
        self.assertEqual(first["MediaContainer"], {"Directory": []})
        self.assertFalse(any("X-Plex-Token" in kwargs for url, kwargs in session.calls if url.endswith("/identity")))

        session.local_up = True
        _, route = await client.fetch("/library/sections")
        self.assertEqual(route["url"], "http://local.invalid")

    async def test_identity_mismatch_never_uses_that_route(self):
        session = Session()

        def get(url, **kwargs):
            session.calls.append((url, kwargs))
            if url.startswith("http://wrong.invalid") and url.endswith("/identity"):
                return Response(200, {"MediaContainer": {"machineIdentifier": "other-server"}})
            if url.startswith("https://direct.invalid") and url.endswith("/identity"):
                return Response(200, {"MediaContainer": {"machineIdentifier": "server-fixture"}})
            if url.startswith("https://direct.invalid"):
                return Response(200, {"MediaContainer": {"Directory": []}})
            return Response(500)

        session.get = get
        client = PlexRouteClient(
            session,
            "synthetic-token",
            {
                "url": "https://direct.invalid",
                "server_identity": "server-fixture",
                "connections": [
                    {"uri": "http://wrong.invalid", "local": True},
                    {"uri": "https://direct.invalid", "is_plex_direct": True},
                ],
            },
        )
        await client.fetch("/library/sections")
        self.assertFalse(any(url.startswith("http://wrong.invalid") and not url.endswith("/identity") for url, _ in session.calls))
        self.assertTrue(any("X-Plex-Token" in kwargs for url, kwargs in session.calls if url.endswith("/library/sections")))
