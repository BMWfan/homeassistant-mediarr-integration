"""Run from checkout with Python 3.11+, aiohttp and Pillow. Never accepts secrets in argv."""
import argparse
import asyncio
from getpass import getpass, GetPassWarning
import warnings
import hashlib
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from urllib.parse import urlsplit

import aiohttp

# Isolate the two pure Python modules from Home Assistant's integration bootstrap.
package = ModuleType("local_diagnostic")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components" / "mediarr")]
sys.modules[package.__name__] = package
from local_diagnostic.artwork import Artwork
from local_diagnostic.artwork_benchmark import COUNT, run, select


def origin(value):
    url = urlsplit(value)
    if (url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1"))):
        raise ValueError
    if not url.hostname or url.username is not None or url.path not in ("", "/") or url.query or url.fragment:
        raise ValueError
    return value.rstrip("/")


async def main(kind):
    if not sys.stdin.isatty():
        raise ValueError
    base = origin(input("Plex HTTPS origin or http://127.0.0.1:32400: ").strip())
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        value = getpass("Local Plex token (hidden): ").strip()
        if not value:
            raise ValueError
    async with aiohttp.ClientSession(
        headers={"X-Plex-Token": value, "Accept": "application/json"},
        timeout=aiohttp.ClientTimeout(total=12), trust_env=False
    ) as session:
        def get(path, **kwargs):
            return session.get(base + path, allow_redirects=False, **kwargs)

        async def sample():
            async with get("/library/recentlyAdded", params={"X-Plex-Container-Size": 100,
                                                             "X-Plex-Container-Start": 0}) as response:
                if response.status != 200:
                    raise ValueError
                items = (await response.json())["MediaContainer"]["Metadata"]
            return select(({
                "key": item.get("ratingKey"), "media_type": item.get("type"), "added": item.get("addedAt"), "_image_source": 0,
                "_has_" + kind: bool(item.get(kind)),
                "_" + kind + "_revision": hashlib.sha256(str(item.get(kind)).encode()).hexdigest()[:16],
            } for item in items if item.get("type") == "movie"), 0, kind)

        keys = await sample()
        if len(keys) != COUNT:
            return {"status": "insufficient_data"}
        report = {"kind": kind, "environment": "standalone"}
        artwork = Artwork(SimpleNamespace(async_add_executor_job=asyncio.to_thread), {})
        await run(artwork, get, keys, lambda: True, report)
        if report["status"] == "complete" and keys != await sample():
            return {"status": "interrupted"}
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("thumb", "art"))
    try:
        result = asyncio.run(main(parser.parse_args().kind))
    except (Exception, KeyboardInterrupt):
        result = {"status": "failed"}
    print(json.dumps(result))
    sys.exit(0 if result["status"] == "complete" else 1)
