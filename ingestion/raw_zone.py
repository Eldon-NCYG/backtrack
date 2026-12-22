"""The layout of a raw zone, shared by everything that writes to one or reads from one.

A raw zone holds source data exactly as it arrived. Real plays and fake plays live in
different raw zones, but both use this layout, so the loader reads them the same way.
"""

from datetime import date, datetime
from pathlib import Path

# One folder per source and endpoint, under the raw zone's root.
SOURCE_DIR = Path("spotify_api/recently_played")
PLAYLIST_DIR = Path("spotify_api/playlists")
# The lifetime export's audio files, outside `spotify_api/`, which is all the API's loader lists.
EXPORT_DIR = Path("spotify_export/streaming_history")

# The raw zone's root inside the S3 bucket. The function's role may only add objects under
# this prefix (infra/modules/sync/sync_function.tf), so every key the sync uploads starts here.
S3_ROOT = Path("raw")


def raw_path(root: Path, fetched_at: datetime) -> Path:
    """Where one response lives in a raw zone: a folder per fetch date, a file per fetch."""
    return root / SOURCE_DIR / f"dt={fetched_at:%Y-%m-%d}" / f"{fetched_at:%Y%m%dT%H%M%SZ}.json"


def playlist_path(root: Path, fetched_at: datetime, playlist_id: str) -> Path:
    """Where one playlist's details live: a folder per fetch date, a file per fetch and playlist."""
    name = f"{fetched_at:%Y%m%dT%H%M%SZ}_{playlist_id}.json"
    return root / PLAYLIST_DIR / f"dt={fetched_at:%Y-%m-%d}" / name


def export_path(root: Path, delivered: date, name: str) -> Path:
    """Where one file of an export lives: a folder per delivery, the file named as Spotify sent it.

    A second export gets a folder of its own, so it never meets the first one's file names
    in a zone that is write-once (ADR 0026).
    """
    return root / EXPORT_DIR / f"delivered={delivered:%Y-%m-%d}" / name
