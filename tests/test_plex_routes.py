"""Synthetic Plex route selection and recovery tests."""

import unittest

from custom_components.mediarr.server.plex import PlexRouteClient, _plex_routes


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
    def test_route_urls_drop_query_and_fragment_credentials(self):
        routes = _plex_routes(
            {
                "url": "https://direct.invalid/library?X-Plex-Token=synthetic-token#secret",
                "server_identity": "server-fixture",
            }
        )

        self.assertEqual(routes[0]["url"], "https://direct.invalid/library")
        self.assertNotIn("synthetic-token", str(routes))

    def test_explicit_connections_do_not_add_an_empty_route(self):
        routes = _plex_routes(
            {
                "connections": [
                    {"uri": "https://direct.invalid", "is_plex_direct": True},
                    {"uri": "https://relay.invalid", "relay": True},
                ]
            }
        )

        self.assertEqual(
            [route["url"] for route in routes],
            ["https://direct.invalid", "https://relay.invalid"],
        )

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
        self.assertTrue(
            any(
                "X-Plex-Token" in kwargs.get("headers", {})
                for url, kwargs in session.calls
                if url.endswith("/library/sections")
            )
        )

    async def test_direct_request_failure_falls_back_to_relay_without_redirects(self):
        session = Session()

        def get(url, **kwargs):
            session.calls.append((url, kwargs))
            if url.endswith("/identity"):
                return Response(200, {"MediaContainer": {"machineIdentifier": "server-fixture"}})
            if url.startswith("https://direct.invalid"):
                return Response(503)
            if url.startswith("https://relay.invalid"):
                return Response(200, {"MediaContainer": {"Directory": []}})
            return Response(503)

        session.get = get
        client = PlexRouteClient(
            session,
            "synthetic-token",
            {
                "server_identity": "server-fixture",
                "connections": [
                    {"uri": "https://direct.invalid", "is_plex_direct": True},
                    {"uri": "https://relay.invalid", "relay": True},
                ],
            },
        )

        value, route = await client.fetch("/library/sections")

        self.assertEqual(route["url"], "https://relay.invalid")
        self.assertEqual(value["MediaContainer"], {"Directory": []})
        request_calls = [
            (url, kwargs)
            for url, kwargs in session.calls
            if url.endswith("/library/sections")
        ]
        self.assertEqual([url for url, _ in request_calls], [
            "https://direct.invalid/library/sections",
            "https://relay.invalid/library/sections",
        ])
        self.assertTrue(all(kwargs["allow_redirects"] is False for _, kwargs in session.calls))
