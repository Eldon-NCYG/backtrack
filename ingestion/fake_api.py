"""Generate fake Spotify recently-played responses for development, tests and CI.

Run it with `make fake`. It invents a small music catalogue and a week of listening,
then writes what an hourly sync would have saved: one JSON file per fetch, each holding
the last 50 plays at that moment, in the same layout as the real raw zone:

    data/fake/raw/spotify_api/recently_played/dt=YYYY-MM-DD/<fetched_at>.json

Everything comes from a seeded random generator and a fixed start date, so the same
seed always gives the same files. Nothing here reads RAW_ROOT or touches real plays.

The path is relative, like every path the Makefile uses: run it from the repo root.
With the default week, the data is sure to include the awkward cases a real response
has shown (see build_plays and CONTEXT_CYCLE). A run of a day or two may miss some.
"""

import argparse
import json
import random
import shutil
import string
import sys
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

# Fake data always lands here. There is no flag to point it anywhere else.
FAKE_RAW_ROOT = Path("data/fake/raw")
SOURCE_DIR = Path("spotify_api/recently_played")

HREF = "https://api.spotify.com/v1/me/player/recently-played?limit=50"
PAGE_SIZE = 50  # the most plays the API will ever return
FIRST_FETCH = datetime(2026, 11, 1, tzinfo=UTC)
FETCH_EVERY = timedelta(hours=1)
SESSION_BREAK = timedelta(minutes=31)  # longer than the 30 minute gap that splits sessions
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

ID_ALPHABET = string.ascii_letters + string.digits
ARTIST_COUNT = 12
ALBUM_COUNT = 15
TRACK_COUNT = 40

# What each session was played from, in turn. None is a play with no context,
# which the real API returns too.
CONTEXT_CYCLE = ["playlist", "album", None, "playlist", "artist"]


def fake_id(rng: random.Random) -> str:
    """A 22-character ID shaped like Spotify's."""
    return "".join(rng.choices(ID_ALPHABET, k=22))


def to_ms(moment: datetime) -> int:
    """Whole milliseconds since 1970, the unit Spotify's cursors use."""
    return (moment - EPOCH) // timedelta(milliseconds=1)


def to_iso(moment: datetime) -> str:
    """Spotify's played_at format: UTC, millisecond precision, Z suffix."""
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def build_catalogue(rng: random.Random) -> list[dict]:
    """Invent artists, albums and tracks. Returns the tracks as API track objects."""
    artists = [
        {"id": fake_id(rng), "name": f"Fake Artist {number:02d}"}
        for number in range(1, ARTIST_COUNT + 1)
    ]
    albums = [
        {
            "id": fake_id(rng),
            "name": f"Fake Album {number:02d}",
            "release_date": f"{rng.randint(1990, 2025)}-{rng.randint(1, 12):02d}-01",
            "artist": rng.choice(artists),
        }
        for number in range(1, ALBUM_COUNT + 1)
    ]

    tracks = []
    for number in range(1, TRACK_COUNT + 1):
        album = rng.choice(albums)
        credited = [album["artist"]]
        # About one track in five has a second artist, so a track can map to many artists.
        if rng.random() < 0.2:
            credited.append(rng.choice([a for a in artists if a is not album["artist"]]))
        track_id = fake_id(rng)
        tracks.append(
            {
                "id": track_id,
                "name": f"Fake Track {number:03d}",
                "uri": f"spotify:track:{track_id}",
                "duration_ms": rng.randint(120_000, 320_000),
                "explicit": rng.random() < 0.1,
                # ISRC-shaped, but made up.
                "external_ids": {"isrc": f"ZZFAK26{number:05d}"},
                "artists": [dict(artist) for artist in credited],
                "album": {
                    "id": album["id"],
                    "name": album["name"],
                    "release_date": album["release_date"],
                },
            }
        )
    return tracks


def build_context(rng: random.Random, kind: str | None) -> dict | None:
    """Where a session was played from: a playlist, an album, an artist, or nowhere."""
    if kind is None:
        return None
    return {"type": kind, "uri": f"spotify:{kind}:{fake_id(rng)}"}


def build_plays(rng: random.Random, catalogue: list[dict], days: int) -> list[dict]:
    """Invent the listening: one to three sessions a day, tracks played back to back.

    Returns the plays oldest first. played_at is set to when each track stopped.
    Whether Spotify means the start or the end is still an open question.
    """
    plays = []
    session_number = 0
    free_from = FIRST_FETCH
    for day in range(days):
        midnight = FIRST_FETCH + timedelta(days=day)
        # Sessions start between 07:00 and 19:59, so the first fetches of day one find nothing.
        for hour in sorted(rng.sample(range(7, 20), k=rng.randint(1, 3))):
            planned = midnight + timedelta(
                hours=hour, minutes=rng.randint(0, 59), seconds=rng.randint(0, 59)
            )
            # A session can't start until the one before it has ended, plus a break.
            clock = max(planned, free_from)
            context = build_context(rng, CONTEXT_CYCLE[session_number % len(CONTEXT_CYCLE)])
            for _ in range(rng.randint(3, 25)):
                track = rng.choice(catalogue)
                listened_ms = track["duration_ms"]
                if rng.random() < 0.2:  # skipped part-way through
                    listened_ms = rng.randint(5_000, track["duration_ms"])
                clock += timedelta(milliseconds=listened_ms)
                plays.append({"played_at": clock, "track": track, "context": context})
            free_from = clock + SESSION_BREAK
            session_number += 1

    # A real response has shown two different tracks with the same played_at, to the
    # millisecond. Copy one timestamp onto the next play so the fake data has that too.
    # The pair comes from the middle of the week, so it sits inside full responses, and
    # from one session, so the copy doesn't move a play across a session break.
    for earlier, later in pairwise(plays[len(plays) // 2 :]):
        same_session = later["played_at"] - earlier["played_at"] < SESSION_BREAK
        if same_session and earlier["track"]["id"] != later["track"]["id"]:
            later["played_at"] = earlier["played_at"]
            break
    return plays


def build_response(plays: list[dict], fetched_at: datetime) -> dict:
    """What the API would have returned at fetched_at: the last 50 plays, newest first."""
    visible = [play for play in plays if play["played_at"] <= fetched_at][-PAGE_SIZE:]
    response = {"href": HREF, "limit": PAGE_SIZE, "next": None, "cursors": None, "items": []}
    if not visible:
        # Nothing played yet. The real API answers this way too: no items, null cursors.
        return response
    response["cursors"] = {
        "after": str(to_ms(visible[-1]["played_at"])),
        "before": str(to_ms(visible[0]["played_at"])),
    }
    response["items"] = [
        {
            "track": play["track"],
            "played_at": to_iso(play["played_at"]),
            "context": play["context"],
        }
        for play in reversed(visible)
    ]
    return response


def build_responses(seed: int, days: int) -> list[tuple[datetime, dict]]:
    """Every hourly fetch from the fixed start date until an hour after the last play.

    Returns (fetched_at, response) pairs, oldest fetch first. Consecutive responses
    overlap: a play stays in every response until 50 newer plays push it out.
    """
    rng = random.Random(seed)
    plays = build_plays(rng, build_catalogue(rng), days)
    last_fetch = plays[-1]["played_at"] + FETCH_EVERY

    responses = []
    fetched_at = FIRST_FETCH
    while fetched_at <= last_fetch:
        responses.append((fetched_at, build_response(plays, fetched_at)))
        fetched_at += FETCH_EVERY
    return responses


def raw_path(root: Path, fetched_at: datetime) -> Path:
    """Where one response lives in a raw zone: a folder per fetch date, a file per fetch."""
    return root / SOURCE_DIR / f"dt={fetched_at:%Y-%m-%d}" / f"{fetched_at:%Y%m%dT%H%M%SZ}.json"


def write_responses(root: Path, responses: list[tuple[datetime, dict]]) -> None:
    """Write each response to its own file under root."""
    for fetched_at, response in responses:
        path = raw_path(root, fetched_at)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Encoding and line endings are spelled out so every machine writes the same bytes.
        path.write_text(json.dumps(response, indent=2) + "\n", encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate fake recently-played responses.")
    parser.add_argument("--seed", type=int, default=1, help="same seed, same files (default 1)")
    parser.add_argument(
        "--days", type=int, default=7, help="days of listening (default 7; fewer may miss cases)"
    )
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days must be at least 1")

    responses = build_responses(args.seed, args.days)

    # The clean-up below deletes a folder. If any folder on the way to it were a symlink,
    # the delete would follow it out of the fake raw zone, possibly into real plays.
    target = FAKE_RAW_ROOT / SOURCE_DIR
    for folder in (FAKE_RAW_ROOT.parent, FAKE_RAW_ROOT, target.parent, target):
        if folder.is_symlink():
            sys.exit(f"Refusing to run: {folder} is a symlink. Fake data needs a real folder.")

    # Start clean, so files from an earlier run with other settings don't linger.
    if target.exists():
        shutil.rmtree(target)
    write_responses(FAKE_RAW_ROOT, responses)

    items = [item for _, response in responses for item in response["items"]]
    distinct = {(item["played_at"], item["track"]["id"]) for item in items}
    played = sorted(item["played_at"] for item in items)
    empty = sum(1 for _, response in responses if not response["items"])
    print(f"Wrote {len(responses)} fake responses to {target} (seed {args.seed})")
    print(f"Plays: {len(distinct)} distinct, across {len(items)} rows in all responses")
    print(f"Date range: {played[0]} to {played[-1]}")
    print(f"Empty responses: {empty}")


if __name__ == "__main__":
    main()
