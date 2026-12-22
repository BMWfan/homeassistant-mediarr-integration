# Bounded measurements, grouped by configured source and artwork kind.
import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
from statistics import median
from threading import Lock

from PIL import Image, ImageOps

SIZES = {"thumb": (360, 540), "art": (1280, 720)}
MAX_IMAGE = 5 * 1024 * 1024
_DECODE = Lock()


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
    """Reserve foreground capacity. Existing requests drain on a downshift."""
    def __init__(self):
        self.limit = 4
        self.active = self.slow = self.fast = 0
        self.changed = asyncio.Event()

    def observe(self, seconds):
        self.slow = self.slow + 1 if seconds >= 1.2 else 0
        self.fast = self.fast + 1 if seconds <= .45 else 0
        if self.slow >= 3:
            self.limit = max(2, self.limit - 1)
            self.slow = 0
        elif self.fast >= 6:
            self.limit = min(4, self.limit + 1)
            self.fast = 0

    @asynccontextmanager
    async def slot(self, banner):
        while self.active >= self.limit - int(banner and self.limit == 2):
            self.changed.clear()
            await self.changed.wait()
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1
            self.changed.set()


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
