"""Generate fake answers to the track lookups: what `make enrich` would have saved.

`make fake` writes them into the fake raw zone, in the lookups' own folder, one file per
track (see raw_zone.py):

    data/fake/raw/spotify_api/tracks/found/<track id>.json
    data/fake/raw/spotify_api/tracks/not_found/<track id>.json

The answers are for the fake export's own tracks: the ones it plays that the fake API
never returned, which are the tracks a real `make enrich` would ask about. They hold the
three cases the loader and the models must cope with, and a fourth:

- Most are found: a track object with the fields a fake API track has, so its ISRC, its
  album and its artists can be read the way a play's are.
- One was not found: Spotify's error object, in the folder for tracks it doesn't have.
- One has not been looked up yet: it has no file at all.
- One of the found answers carries another `id` than the one asked for, as Spotify's
  does for a track it has relinked. Its file is still named for the ID asked for.

Each is picked by its place among the export's own tracks, in the order they were first
played, not by chance. So a run whose export plays four of its own tracks or more has
all four cases. The default week plays six.

Everything drawn comes from a seeded generator of the lookups' own. It is handed the
finished fake export and the fake API's finished responses and never their generators,
so neither's files can move.
"""

import json
import random
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from ingestion.export.fake_export import fake_id
from ingestion.raw_zone import track_path

TRACK_URI_START = "spotify:track:"
ALBUM_IMAGE_SIZES = (640, 300, 64)  # a real cover's three sizes, in pixels, widest first
# What Spotify's regular error object holds: a status and a message.
NOT_FOUND = {"error": {"status": 404, "message": "Resource not found"}}

# Which of the export's own tracks, counted in the order they were first played, become
# the awkward cases.
NOT_LOOKED_UP_AT = -1
NOT_FOUND_AT = -2
RELINKED_AT = 0
# The fewest own tracks an export must play for the first one to be the relinked answer.
# With fewer, every found answer is a plain one.
RELINKED_FROM = 4


class Lookup(NamedTuple):
    """One saved answer: the ID that was asked for, whether it was found, and the body."""

    track_id: str
    found: bool
    answer: dict


def own_tracks(export: list[tuple[str, list[dict]]], responses: list[tuple[datetime, dict]]):
    """The tracks the fake export plays that the fake API never returned.

    Each once, in the order they were first played, as the export names them: the URI
    and the names of the track, its one artist and its album.
    """
    in_the_api = {item["track"]["uri"] for _, response in responses for item in response["items"]}
    records = sorted(
        (record for _, records in export for record in records), key=lambda record: record["ts"]
    )
    own: dict[str, dict] = {}
    for record in records:
        uri = record["spotify_track_uri"]
        if uri is None or uri in in_the_api:
            continue
        own.setdefault(
            uri,
            {
                "id": uri.removeprefix(TRACK_URI_START),
                "name": record["master_metadata_track_name"],
                "artist": record["master_metadata_album_artist_name"],
                "album": record["master_metadata_album_album_name"],
            },
        )
    return list(own.values())


def album_images(number: int) -> list[dict]:
    """An album's cover in three sizes, widest first, on a reserved domain."""
    return [
        {
            "height": size,
            "url": f"https://images.example/fake-lookup-album-{number:02d}-{size}.jpg",
            "width": size,
        }
        for size in ALBUM_IMAGE_SIZES
    ]


def build_answers(
    seed: int, export: list[tuple[str, list[dict]]], responses: list[tuple[datetime, dict]]
) -> list[Lookup]:
    """The fake answers for a seed, its fake export and the fake API's responses.

    Returns one Lookup for every own track that was looked up, in the order the tracks
    were first played. The track left out is the one not looked up yet. Both arguments
    are read and never changed.
    """
    rng = random.Random(f"fake lookups {seed}")
    own = own_tracks(export, responses)
    not_looked_up = own[NOT_LOOKED_UP_AT:]
    not_found = own[NOT_FOUND_AT:NOT_LOOKED_UP_AT]
    found = own[:NOT_FOUND_AT]
    relinked = found[RELINKED_AT] if len(own) >= RELINKED_FROM else None
    assert len(found) + len(not_found) + len(not_looked_up) == len(own)

    # An artist and an album are each made once, the first time a found track names
    # them, so two tracks of one album carry the same album.
    artists: dict[str, dict] = {}
    albums: dict[str, dict] = {}
    answers = []
    for number, track in enumerate(found, start=1):
        if track["artist"] not in artists:
            artist_id = fake_id(rng)
            artists[track["artist"]] = {
                "id": artist_id,
                "name": track["artist"],
                "uri": f"spotify:artist:{artist_id}",
            }
        artist = artists[track["artist"]]
        if track["album"] not in albums:
            album_id = fake_id(rng)
            albums[track["album"]] = {
                "album_type": "album",
                "artists": [dict(artist)],
                "id": album_id,
                "images": album_images(len(albums) + 1),
                "name": track["album"],
                "release_date": f"{rng.randint(1990, 2018)}-{rng.randint(1, 12):02d}-01",
                "release_date_precision": "day",
                # Counted across the export's own tracks, found or not.
                "total_tracks": sum(1 for other in own if other["album"] == track["album"]),
                "uri": f"spotify:album:{album_id}",
            }
        # A relinked track comes back under the ID Spotify plays now, not the one asked for.
        answered_id = fake_id(rng) if track is relinked else track["id"]
        answer = {
            "id": answered_id,
            "name": track["name"],
            "uri": f"{TRACK_URI_START}{answered_id}",
            "duration_ms": rng.randint(120_000, 320_000),
            "explicit": False,
            # ISRC-shaped, but made up, and none the fake API gives.
            "external_ids": {"isrc": f"ZZFAK19{number:05d}"},
            "artists": [dict(artist)],
            "album": albums[track["album"]],
        }
        answers.append(Lookup(track["id"], True, answer))
    answers += [Lookup(track["id"], False, dict(NOT_FOUND)) for track in not_found]
    return answers


def write_answers(root: Path, answers: list[Lookup]) -> None:
    """Write each answer to its place under root, creating the folders."""
    for track_id, found, answer in answers:
        path = track_path(root, track_id, found)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Names that aren't ASCII are written as text, in UTF-8. The encoding and line
        # endings are spelled out so every machine writes the same bytes.
        body = json.dumps(answer, ensure_ascii=False, indent=2) + "\n"
        path.write_text(body, encoding="utf-8", newline="\n")
