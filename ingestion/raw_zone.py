"""The layout of a raw zone, shared by everything that writes to one or reads from one.

A raw zone holds source data exactly as it arrived. Real plays and fake plays live in
different raw zones, but both use this layout, so the loader reads them the same way.
"""

from datetime import datetime
from pathlib import Path

# One folder per source and endpoint, under the raw zone's root.
SOURCE_DIR = Path("spotify_api/recently_played")


def raw_path(root: Path, fetched_at: datetime) -> Path:
    """Where one response lives in a raw zone: a folder per fetch date, a file per fetch."""
    return root / SOURCE_DIR / f"dt={fetched_at:%Y-%m-%d}" / f"{fetched_at:%Y%m%dT%H%M%SZ}.json"
