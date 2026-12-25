"""Generate fake Spotify recently-played responses for development, tests and CI.

Run it with `make fake`. It invents a small music catalogue, three playlists and a week
of listening, then writes what an hourly sync would have saved, in the same layout as
the real raw zone. One file per fetch holds the last 50 plays at that moment, and beside
it is one file for each playlist those plays were started from (ADR 0008):

    data/fake/raw/spotify_api/recently_played/dt=YYYY-MM-DD/<fetched_at>.json
    data/fake/raw/spotify_api/playlists/dt=YYYY-MM-DD/<fetched_at>_<playlist id>.json

It also writes a fake export, the download as Spotify would deliver it, beside the fake
raw zone and never in it (see export/fake_export.py). Its records carry a made-up `ip_addr`,
and a raw zone never holds one:

    data/fake/export/Streaming_History_Audio_<year>.json

Then it lands the cleaned copy of that export in the fake raw zone, in the folder of the
generator's fixed delivery date, with `ip_addr` dropped. The export's uploader does the
cleaning and the landing (see export/upload_export.py): this file only calls it.

Last it writes fake answers to the track lookups, for the fake export's own tracks, into
the fake raw zone's folder for them (see lookups/fake_tracks.py): most found, one not found, and
one track left with no answer, as if not looked up yet:

    data/fake/raw/spotify_api/tracks/found/<track id>.json
    data/fake/raw/spotify_api/tracks/not_found/<track id>.json

Everything comes from a seeded random generator and a fixed start date, so the same
seed always gives the same files. The export and the answers each draw from a generator
of their own, so neither can move the API's files. Nothing here reads RAW_ROOT or
touches real plays.

The path is relative, like every path the Makefile uses: run it from the repo root.
With the default week, the data is sure to include the awkward cases a real response
has shown (see build_plays, CONTEXT_CYCLE and build_playlists), and three awkward albums
(see craft_albums). A run of a day or two may miss some.
"""

import argparse
import copy
import json
import random
import shutil
import string
import sys
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

from ingestion.export import fake_export
from ingestion.export.fake_export import FAKE_EXPORT_DIR
from ingestion.lookups import fake_tracks
from ingestion.raw_zone import (
    EXPORT_DIR,
    PLAYLIST_DIR,
    SOURCE_DIR,
    TRACK_DIR,
    playlist_path,
    raw_path,
)

# Fake data always lands here. There is no flag to point it anywhere else.
FAKE_RAW_ROOT = Path("data/fake/raw")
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
ALBUM_IMAGE_SIZES = (640, 300, 64)  # a real cover's three sizes, in pixels, widest first

# The album artist of the fake compilation: on that album's own list and on no track.
# Written out, not drawn, so it takes nothing from the seeded generator.
VARIOUS_ARTISTS = {
    "id": "FakeVariousArtists0001",
    "name": "Fake Various Artists",
    "uri": "spotify:artist:FakeVariousArtists0001",
}

# What each session was played from, in turn. None is a play with no context,
# which the real API returns too.
CONTEXT_CYCLE = ["playlist", "album", None, "playlist", "artist"]

# The playlists, by position in build_playlists. Playlist sessions take them in turn.
# Sessions 0, 3 and 5 are the first three from a playlist, and a week has at least seven
# sessions, so the default week plays from all three. That each then shows up in more
# than one hourly fetch isn't proven, only tested on many seeds: missing one would take
# 50 newer plays inside a single hour.
RENAMED, UNREADABLE, PRIVATE = 0, 1, 2


def fake_id(rng: random.Random) -> str:
    """A 22-character ID shaped like Spotify's."""
    return "".join(rng.choices(ID_ALPHABET, k=22))


def to_ms(moment: datetime) -> int:
    """Whole milliseconds since 1970, the unit Spotify's cursors use."""
    return (moment - EPOCH) // timedelta(milliseconds=1)


def to_iso(moment: datetime) -> str:
    """Spotify's played_at format: UTC, millisecond precision, Z suffix."""
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def album_images(number: int) -> list[dict]:
    """An album's cover in the three sizes a real one comes in, widest first."""
    # A reserved domain, not Spotify's image server.
    return [
        {
            "height": size,
            "url": f"https://images.example/fake-album-{number:02d}-{size}.jpg",
            "width": size,
        }
        for size in ALBUM_IMAGE_SIZES
    ]


def build_catalogue(rng: random.Random) -> list[dict]:
    """Invent artists, albums and tracks. Returns the tracks as API track objects.

    Every draw from rng here comes before the playlists and the plays, so one more draw,
    one fewer, or two swapped would move the whole week (a test pins it). An album's ID,
    release date and artist are drawn, as they always were. The rest of what a real album
    carries is worked out from the album's number and its tracks, with no draw at all.
    """
    artists = []
    for number in range(1, ARTIST_COUNT + 1):
        artist_id = fake_id(rng)
        artists.append(
            {
                "id": artist_id,
                "name": f"Fake Artist {number:02d}",
                "uri": f"spotify:artist:{artist_id}",
            }
        )

    # Each album as the API sends it inside a track, paired with the artist it belongs to.
    albums = []
    for number in range(1, ALBUM_COUNT + 1):
        # Three kinds of draw, in this order: the ID, the year then the month, the artist.
        album_id = fake_id(rng)
        release_date = f"{rng.randint(1990, 2025)}-{rng.randint(1, 12):02d}-01"
        album_artist = rng.choice(artists)
        album = {
            # Every third album is a single. craft_albums makes one a compilation.
            "album_type": "single" if number % 3 == 0 else "album",
            "artists": [dict(album_artist)],
            "id": album_id,
            "images": album_images(number),
            "name": f"Fake Album {number:02d}",
            "release_date": release_date,
            "release_date_precision": "day",
            "total_tracks": 0,  # counted as the tracks below are put on it
            "uri": f"spotify:album:{album_id}",
        }
        albums.append((album, album_artist))

    tracks = []
    for number in range(1, TRACK_COUNT + 1):
        album, album_artist = rng.choice(albums)
        album["total_tracks"] += 1
        credited = [album_artist]
        # About one track in five has a second artist, so a track can map to many artists.
        if rng.random() < 0.2:
            credited.append(rng.choice([a for a in artists if a is not album_artist]))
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
                # One object for all of an album's tracks, so every copy of it is the same.
                "album": album,
            }
        )
    return tracks


def craft_albums(plays: list[dict]) -> None:
    """Make the first three albums played the awkward ones the catalogue models must read.

    - The first becomes a compilation. Its own artist is VARIOUS_ARTISTS, who is on none
      of its tracks, or any track: an artist the models only meet in an album's list.
    - The second keeps only the year of its release date, with the precision to match.
    - The third has no images.

    They are picked by the order of play, not by number, so they are always albums that
    were played, whatever the seed. A run that plays three albums has all three cases, and
    a longer run of the same seed picks the same three. Nothing here is drawn from the
    seeded generator, and no play, track or track artist changes.
    """
    # A dict keeps its keys in the order they first went in: the order of first play.
    played = {play["track"]["album"]["id"]: play["track"]["album"] for play in plays}
    albums = list(played.values())
    if len(albums) > 0:
        albums[0].update(album_type="compilation", artists=[dict(VARIOUS_ARTISTS)])
    if len(albums) > 1:
        albums[1].update(release_date=albums[1]["release_date"][:4], release_date_precision="year")
    if len(albums) > 2:
        albums[2]["images"] = []


def build_playlists(rng: random.Random) -> list[dict]:
    """Invent the three playlists I play from, as the details a real lookup returns.

    Each is here for a case the loader and dim_playlist have to cope with:

    - RENAMED is renamed part-way through the week (see build_playlist_answers).
    - UNREADABLE never gets an answer, like a playlist made by Spotify, which answers
      404 to an app in development mode. Its details below are never written anywhere.
    - PRIVATE has "public" set to false. It also has no cover and a null description.
      Spotify's docs allow both, though my own playlists haven't shown either yet.
    """
    owner_id = "fake_listener"
    owner = {
        "display_name": "Fake Listener",
        "external_urls": {"spotify": f"https://open.spotify.com/user/{owner_id}"},
        "href": f"https://api.spotify.com/v1/users/{owner_id}",
        "id": owner_id,
        "type": "user",
        "uri": f"spotify:user:{owner_id}",
    }
    playlists = []
    for number in range(1, 4):
        playlist_id = fake_id(rng)
        playlists.append(
            {
                "collaborative": False,
                "description": "",  # what most real playlists have
                "external_urls": {"spotify": f"https://open.spotify.com/playlist/{playlist_id}"},
                "id": playlist_id,
                # A reserved domain, not Spotify's image server. Sizes are null in real answers.
                "images": [
                    {
                        "height": None,
                        "url": f"https://images.example/fake-playlist-{number:02d}.jpg",
                        "width": None,
                    }
                ],
                "name": f"Fake Playlist {number:02d}",
                "owner": dict(owner),
                "public": True,
                "snapshot_id": "".join(rng.choices(ID_ALPHABET, k=32)),
                "uri": f"spotify:playlist:{playlist_id}",
            }
        )
    playlists[PRIVATE]["public"] = False
    playlists[PRIVATE]["images"] = []
    playlists[PRIVATE]["description"] = None
    return playlists


def renamed(playlist: dict) -> dict:
    """The same playlist after an edit: a new name and description, so a new snapshot_id."""
    return {
        **playlist,
        "name": f"{playlist['name']}, renamed",
        "description": "Renamed part-way through the week.",
        # Backwards is enough to be different, and needs no extra random draw.
        "snapshot_id": playlist["snapshot_id"][::-1],
    }


def build_context(rng: random.Random, kind: str | None, playlist: dict) -> dict | None:
    """Where a session was played from: a playlist, an album, an artist, or nowhere."""
    if kind is None:
        return None
    if kind == "playlist":
        return {"type": "playlist", "uri": playlist["uri"]}
    return {"type": kind, "uri": f"spotify:{kind}:{fake_id(rng)}"}


def build_plays(
    rng: random.Random, catalogue: list[dict], playlists: list[dict], days: int
) -> list[dict]:
    """Invent the listening: one to three sessions a day, tracks played back to back.

    Returns the plays oldest first. played_at is set to when each track stopped,
    which is what Spotify's played_at marks: the end of the play (ADR 0032).
    """
    plays = []
    session_number = 0
    playlist_sessions = 0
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
            kind = CONTEXT_CYCLE[session_number % len(CONTEXT_CYCLE)]
            # Playlist sessions take the playlists in turn, starting with RENAMED.
            playlist = playlists[playlist_sessions % len(playlists)]
            context = build_context(rng, kind, playlist)
            playlist_sessions += kind == "playlist"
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


def build_week(seed: int, days: int) -> tuple[list[tuple[datetime, dict]], list[dict]]:
    """The hourly responses and the playlists behind them, from one seeded generator."""
    rng = random.Random(seed)
    catalogue = build_catalogue(rng)
    playlists = build_playlists(rng)
    plays = build_plays(rng, catalogue, playlists, days)
    craft_albums(plays)
    last_fetch = plays[-1]["played_at"] + FETCH_EVERY

    responses = []
    fetched_at = FIRST_FETCH
    while fetched_at <= last_fetch:
        responses.append((fetched_at, build_response(plays, fetched_at)))
        fetched_at += FETCH_EVERY
    return responses, playlists


def build_responses(seed: int, days: int) -> list[tuple[datetime, dict]]:
    """Every hourly fetch from the fixed start date until an hour after the last play.

    Returns (fetched_at, response) pairs, oldest fetch first. Consecutive responses
    overlap: a play stays in every response until 50 newer plays push it out.
    """
    return build_week(seed, days)[0]


def playlists_in(response: dict) -> list[str]:
    """The playlist IDs in a response's plays: each once, in the order the sync asks."""
    found = []
    for item in response["items"]:
        context = item["context"]
        if context and context["type"] == "playlist":
            playlist_id = context["uri"].rpartition(":")[2]
            if playlist_id not in found:
                found.append(playlist_id)
    return found


def build_playlist_answers(seed: int, days: int) -> list[tuple[datetime, str, dict]]:
    """What the sync would have saved about playlists, for the same seed and days.

    Returns (fetched_at, playlist id, details), oldest fetch first. Each fetch has one
    answer for every readable playlist among its plays, so a playlist is answered again
    every hour it stays in the last 50, as it is for real: the sync keeps no memory of
    what it fetched before.

    The rename lands half-way through the fetches that see the RENAMED playlist. Answers
    before it carry the old name and snapshot_id, answers from it on carry the new ones.
    """
    responses, playlists = build_week(seed, days)
    details = {playlist["id"]: playlist for playlist in playlists}
    unreadable = playlists[UNREADABLE]["id"]
    before = playlists[RENAMED]
    after = renamed(before)

    sightings = [fetched_at for fetched_at, r in responses if before["id"] in playlists_in(r)]
    # With one sighting there is no "part-way", so the playlist keeps its first name.
    renamed_from = sightings[len(sightings) // 2] if len(sightings) > 1 else None

    answers = []
    for fetched_at, response in responses:
        for playlist_id in playlists_in(response):
            if playlist_id == unreadable:
                continue
            answer = details[playlist_id]
            if answer is before and renamed_from is not None and fetched_at >= renamed_from:
                answer = after
            # A copy each time, so changing one answer can't change another.
            answers.append((fetched_at, playlist_id, copy.deepcopy(answer)))
    return answers


def write_json(path: Path, body: dict) -> None:
    """Write one fake raw file, creating its folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Encoding and line endings are spelled out so every machine writes the same bytes.
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8", newline="\n")


def write_responses(root: Path, responses: list[tuple[datetime, dict]]) -> None:
    """Write each response to its own file under root."""
    for fetched_at, response in responses:
        write_json(raw_path(root, fetched_at), response)


def write_playlist_answers(root: Path, answers: list[tuple[datetime, str, dict]]) -> None:
    """Write each playlist answer to its own file under root, as the sync does."""
    for fetched_at, playlist_id, details in answers:
        write_json(playlist_path(root, fetched_at, playlist_id), details)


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
    answers = build_playlist_answers(args.seed, args.days)
    # Built from the finished responses, so the export holds the same plays the API returned.
    export = fake_export.build_export(args.seed, responses)
    # Built from the finished export and responses, with a generator of their own.
    lookups = fake_tracks.build_answers(args.seed, export, responses)

    # The clean-up below deletes five folders. If any folder on the way to them were a
    # symlink, the delete would follow it out of the fake data, possibly into real plays
    # or the real download.
    target = FAKE_RAW_ROOT / SOURCE_DIR
    playlist_target = FAKE_RAW_ROOT / PLAYLIST_DIR
    # Where the cleaned fake export lands in the fake raw zone: every delivery's folder.
    export_target = FAKE_RAW_ROOT / EXPORT_DIR
    # Where the fake answers to the track lookups land: beside the plays and the playlists.
    track_target = FAKE_RAW_ROOT / TRACK_DIR
    on_the_way = (
        FAKE_RAW_ROOT.parent,
        FAKE_RAW_ROOT,
        target.parent,
        playlist_target.parent,
        export_target.parent,
        track_target.parent,
    )
    # The download's folder sits in data/fake too, which on_the_way already covers.
    cleared = (target, playlist_target, export_target, track_target, FAKE_EXPORT_DIR)
    for folder in (*on_the_way, *cleared):
        if folder.is_symlink():
            sys.exit(f"Refusing to run: {folder} is a symlink. Fake data needs a real folder.")

    # Start clean, so files from an earlier run with other settings don't linger. The
    # fake raw zone is write-once to the uploader, so a cleaned file left from an earlier
    # run would be kept as "already there": clearing the folder is what makes two runs
    # give the same files.
    for folder in cleared:
        if folder.exists():
            shutil.rmtree(folder)
    write_responses(FAKE_RAW_ROOT, responses)
    write_playlist_answers(FAKE_RAW_ROOT, answers)
    # The fake download goes beside the fake raw zone, never in it: it holds `ip_addr`.
    fake_export.write_export(FAKE_EXPORT_DIR, export)
    # The fake raw zone gets the cleaned copy, landed by the uploader's own functions:
    # the same cleaning, proof and landing `make upload FAKE=1 CONFIRM=1` does. Imported
    # here, not at the top: the uploader reads this file's FAKE_RAW_ROOT.
    from ingestion.export import upload_export

    try:
        landed_in, landed, _ = upload_export.land_fake()
    except upload_export.UploadError as problem:
        sys.exit(f"Could not land the cleaned fake export: {problem}")
    # The fake answers to the track lookups, as `make enrich` would have saved them.
    fake_tracks.write_answers(FAKE_RAW_ROOT, lookups)

    items = [item for _, response in responses for item in response["items"]]
    distinct = {(item["played_at"], item["track"]["id"]) for item in items}
    played = sorted(item["played_at"] for item in items)
    empty = sum(1 for _, response in responses if not response["items"])
    print(f"Wrote {len(responses)} fake responses to {target} (seed {args.seed})")
    print(f"Plays: {len(distinct)} distinct, across {len(items)} rows in all responses")
    print(f"Date range: {played[0]} to {played[-1]}")
    print(f"Empty responses: {empty}")

    played_from = {playlist_id for _, r in responses for playlist_id in playlists_in(r)}
    answered = {playlist_id for _, playlist_id, _ in answers}
    names = {(playlist_id, details["name"]) for _, playlist_id, details in answers}
    print(f"Playlist answers: {len(answers)}, written to {playlist_target}")
    print(
        f"  {len(played_from)} playlists played from, "
        f"{len(played_from - answered)} never readable, "
        f"{len(names) - len(answered)} renamed part-way"
    )

    records = [record for _, file_records in export for record in file_records]
    # The export stops before the week does, so it holds most of the API's plays, not all.
    also_in_api = fake_export.shared_plays(export, responses)
    print(f"Wrote {len(export)} fake export files to {FAKE_EXPORT_DIR}")
    print(
        f"Export records: {len(records)}, "
        f"holding {also_in_api} of the API's {len(distinct)} plays too"
    )
    print(f"Export date range: {records[0]['ts']} to {records[-1]['ts']}")
    print(f"Landed {landed} cleaned fake export files, with ip_addr dropped, in {landed_in}")

    own = fake_tracks.own_tracks(export, responses)
    found = sum(1 for lookup in lookups if lookup.found)
    print(
        f"Wrote {len(lookups)} fake track answers to {track_target}: "
        f"{found} found, {len(lookups) - found} not found"
    )
    print(
        f"  {len(own)} tracks only the fake export has, "
        f"{len(own) - len(lookups)} not looked up yet"
    )


if __name__ == "__main__":
    main()
