# Bounded measurements, grouped by configured source and artwork kind.
import asyncio
from contextlib import asynccontextmanager, nullcontext
from io import BytesIO
from statistics import median
from threading import Lock

from PIL import Image, ImageOps

SIZES = {"thumb": (360, 540), "art": (1280, 720)}
MAX_IMAGE = 5 * 1024 * 1024
_DECODE = Lock()


def valid_rendition(body, mime):
    """Decode only on an executor. Preserve original bytes for clients and ETags."""
    if not isinstance(body, bytes) or not 0 < len(body) <= MAX_IMAGE:
        return False
    try:
        with _DECODE, Image.open(BytesIO(body), formats=("JPEG", "PNG", "WEBP", "GIF", "AVIF")) as image:
            if Image.MIME.get(image.format) != mime or image.width * image.height > 16_000_000:
                return False
            image.load()
            return True
    except (OSError, KeyError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError):
        return False


def resize(body, kind):
    """Run on the HA executor. Never enlarge or crop a poster."""
    try:
        with _DECODE, Image.open(BytesIO(body)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP", "GIF", "AVIF"}:
                return None
            if image.width * image.height > 16_000_000:
                return None
            image.draft("RGB", SIZES[kind])
            image = ImageOps.exif_transpose(image)
            image.thumbnail(SIZES[kind], Image.Resampling.LANCZOS)
            out = BytesIO()
            image.convert("RGB").save(out, "JPEG", quality=86)
            return out.getvalue()
    except (OSError, KeyError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


class Capacity:
    """Bound upstream traffic without treating a slow first render as overload."""
    limit = 4

    def __init__(self):
        self.all_images = asyncio.Semaphore(self.limit)
        self.banners = asyncio.Semaphore(2)

    @asynccontextmanager
    async def slot(self, banner):
        # Wait for banner capacity first so queued banners cannot block covers.
        async with self.banners if banner else nullcontext():
            async with self.all_images:
                yield


class Comparison:
    """One bounded calibration per source and kind, never on a foreground miss."""
    def __init__(self):
        self.pairs = []
        self.attempts = 0

    @property
    def original(self):
        if len(self.pairs) < 4:
            return False
        ratios = [o[1] / max(t[1], .001) for o, t in self.pairs]
        return median(ratios) < .85 and sum(r < 1 for r in ratios) >= 3

    def summary(self):
        result = {"status": "measured" if len(self.pairs) >= 4 else "insufficient_data",
                  "pairs": len(self.pairs), "attempts": self.attempts,
                  "preferred": "original" if self.original else "transcode"}
        for idx, mode in enumerate(("original", "transcode")):
            if self.pairs:
                result[mode] = {
                    name: round(median(pair[idx][i] for pair in self.pairs), 1)
                    for i, name in enumerate(("fetch_ms", "ready_ms", "received_bytes", "output_bytes"))
                }
        return result
