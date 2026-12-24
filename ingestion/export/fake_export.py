"""Generate a fake Spotify export: the download as Spotify would deliver it, with invented plays.

`make fake` writes it beside the fake raw zone, never in it:

    data/fake/export/Streaming_History_Audio_<year>.json
    data/fake/export/Streaming_History_Audio_<year>_<n>.json

It is a download, not a raw zone, so each record still carries an `ip_addr`. The address
is made up, from the ranges reserved for documentation. The uploader's job is to drop it
(phase 3), and a raw zone never holds one, fake or real.

Each file is a JSON array of records with the 23 fields a real export has (FIELDS). The
records are two stretches of old listening, then most of the fake API's own week: the
same plays, with the same track URIs, so the union in `stg_plays` has plays both sources
hold. The old stretches also hold what the later steps must cope with (see craft_plays
and craft_records).

The week is not a plain copy of the API's plays. It differs the way a real export was
measured to differ from the sync's plays (ADR 0032, and see overlap_sittings,
uncounted_play, missed_sitting, played_twice and before_the_end):

- A record's `ts` is the play's end in whole seconds, at or just before the API's
  played_at.
- A play the API returned ran for 30 seconds or more and was not skipped.
- A play that was skipped, and one under 30 seconds, are records with no API play.
- One sitting of whole plays has no API play: a gap in the sync.
- One play is recorded twice, with two listen times.
- The export ends before the week does, so the API's last plays have no record.

Everything is drawn from a seeded generator of the export's own. It is handed the fake
API's finished responses and never that generator, so the API's files can't move.
"""

import json
import random
import string
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

# The fake download always lands here. There is no flag to point it anywhere else.
FAKE_EXPORT_DIR = Path("data/fake/export")
# The day the fake export was delivered: an invented date, after the fake API's default
# week. It is fixed, so it doesn't follow a longer run (--days) past it.
FAKE_DELIVERED = date(2026, 11, 20)

# The fields of one record, in the order every record carries them.
FIELDS = (
    "ts",
    "platform",
    "ms_played",
    "conn_country",
    "ip_addr",
    "master_metadata_track_name",
    "master_metadata_album_artist_name",
    "master_metadata_album_album_name",
    "spotify_track_uri",
    "episode_name",
    "episode_show_name",
    "spotify_episode_uri",
    "audiobook_title",
    "audiobook_uri",
    "audiobook_chapter_uri",
    "audiobook_chapter_title",
    "reason_start",
    "reason_end",
    "shuffle",
    "skipped",
    "offline",
    "offline_timestamp",
    "incognito_mode",
)
TRACK_FIELDS = FIELDS[5:9]

# The start of the three address ranges reserved for documentation (RFC 5737): 192.0.2.0/24,
# 198.51.100.0/24 and 203.0.113.0/24. No real host has an address in them.
DOCUMENTATION_RANGES = ("192.0.2", "198.51.100", "203.0.113")
PLATFORMS = ("Fake Phone OS 1.0 (FakePhone1,1)", "Fake Desktop OS 2.0", "fake_web_player")
ID_ALPHABET = string.ascii_letters + string.digits
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
SESSION_BREAK = timedelta(minutes=31)
# The most records in one file. A year with more is cut into numbered files.
FILE_RECORDS = 100


class Stretch(NamedTuple):
    """A run of days of old listening, from long before the fake API's week."""

    start: datetime
    days: int
    conn_country: str
    # What `incognito_mode` holds on its plays. A real export has null on some records.
    incognito_mode: bool | None


# The second stretch runs over a new year, so one stretch lands in two years' files.
OLD_STRETCHES = (
    Stretch(datetime(2019, 3, 10, tzinfo=UTC), 5, "NZ", None),
    Stretch(datetime(2023, 12, 28, tzinfo=UTC), 7, "AU", False),
)

# Tracks only the export knows: (track, artist, album). The fake API never returns them,
# so they have no ISRC or album ID until phase 3's lookups. The names are not ASCII on
# purpose: accents, macrons, Japanese, and an emoji that takes four bytes in UTF-8.
ONLY_HERE = (
    ("Fake Tráck Uno", "Fake Ärtist Åsa", "Fake Álbum Añejo"),
    ("Fake Tráck Dos", "Fake Ärtist Åsa", "Fake Álbum Añejo"),
    ("Fake Trück Drei", "Fake Ärtist Åsa", "Fake Albüm Zwei"),
    ("Fake Track Whā", "Fake Artist Ōtepoti", "Fake Album Tāwhiri"),
    ("Fake Track 五 (フェイク)", "フェイク・アーティスト", "Fake Album 三"),
    ("Fake Track Six 🎧", "フェイク・アーティスト", "Fake Album 三"),
)

# Which of the old plays, counted oldest first, become the awkward cases. The stretches
# hold at least 48 plays (twelve days, a sitting or more a day, four plays or more each),
# so every position exists whatever the seed.
PODCAST_AT = 3
AUDIOBOOK_AT = 7
OFFLINE_AT = 11
SKIPPED_AT = 14
SHORT_AT = 17
INCOGNITO_AT = -5  # in the second stretch, whose plays say false, not null
DUPLICATE_AT = -9
TIED_AT = -13
SKIPPED_MS = 45_000  # skipped, but past the 30 seconds that count as a stream
SHORT_MS = 9_000  # under 30 seconds

# The week the fake API has too. What the API takes as a play: 30 seconds or more.
MIN_STREAM_MS = 30_000
# How many of the API's last sittings the export stops before: it was asked for while the
# week was still running. A week with no more sittings than this is kept whole.
SITTINGS_AFTER_THE_EXPORT = 2
# Which of the week's sittings, counted oldest first, get the awkward cases. A week too
# short to have a sitting goes without its case: a run of a day or two may miss some.
SKIPPED_AFTER = 0  # ends with one more play, skipped after SKIPPED_MS
SHORT_AFTER = 1  # ends with one more play, of SHORT_MS and not skipped
TWICE_IN = 2  # its second play is in the export twice, with two listen times
# The plays in the sitting the sync missed.
MISSED_PLAYS = 3


def fake_id(rng: random.Random) -> str:
    """A 22-character ID shaped like Spotify's."""
    return "".join(rng.choices(ID_ALPHABET, k=22))


def fake_ip(rng: random.Random) -> str:
    """A made-up address from one of the three documentation ranges, never a real one."""
    return f"{rng.choice(DOCUMENTATION_RANGES)}.{rng.randint(1, 254)}"


def to_ts(moment: datetime) -> str:
    """The export's `ts` format: UTC, whole seconds, Z suffix."""
    return moment.strftime(TS_FORMAT)


def parse_played_at(played_at: str) -> datetime:
    """The moment in the API's played_at, which has milliseconds."""
    return datetime.strptime(played_at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def overlap_ts(played_at: str) -> str:
    """The export's `ts` for a play the fake API also returned, from the API's played_at.

    Both mark the end of a play (ADR 0032): the export's `ts` is when a stream ended, and
    the API's played_at was measured against it on real plays and lines up with it. The
    API keeps milliseconds and `ts` has no fraction, so played_at is cut to whole
    seconds. That puts `ts` at or just before played_at, never a whole second away, which
    is inside the one second the union in `stg_plays` allows between the two.

    Nothing else works out an overlapping `ts`, so the rule lives here and nowhere else.
    """
    return to_ts(parse_played_at(played_at))


def parse_ts(ts: str) -> datetime:
    """The moment in an export's `ts`."""
    return datetime.strptime(ts, TS_FORMAT).replace(tzinfo=UTC)


def export_track(track: dict) -> dict:
    """What the export says about a track the API returned: its URI and three names."""
    return {
        "name": track["name"],
        # The export names one artist. For an API track that is the first one credited.
        "artist": track["artists"][0]["name"],
        "album": track["album"]["name"],
        "uri": track["uri"],
        "duration_ms": track["duration_ms"],
    }


def only_here_tracks(rng: random.Random) -> list[dict]:
    """The tracks only the export knows, each with a drawn ID and length."""
    return [
        {
            "name": name,
            "artist": artist,
            "album": album,
            "uri": f"spotify:track:{fake_id(rng)}",
            "duration_ms": rng.randint(120_000, 320_000),
        }
        for name, artist, album in ONLY_HERE
    ]


def api_plays(responses: list[tuple[datetime, dict]]) -> list[dict]:
    """Every different play in the fake API's responses, oldest first.

    A play is in every hourly response until 50 newer ones push it out, so it is taken
    once, on played_at and track ID, the key of a play (ADR 0021).
    """
    plays = {}
    for _, response in responses:
        # A response is newest first. Reversed, two plays with one played_at stay in order.
        for item in reversed(response["items"]):
            plays.setdefault((item["played_at"], item["track"]["id"]), item)
    return sorted(plays.values(), key=lambda item: item["played_at"])


def old_sittings(rng: random.Random, catalogue: list[dict], stretch: Stretch) -> list[list[dict]]:
    """Invent one stretch of old listening: a sitting or two a day, tracks back to back."""
    sittings = []
    free_from = stretch.start
    for day in range(stretch.days):
        midnight = stretch.start + timedelta(days=day)
        for hour in sorted(rng.sample(range(7, 22), k=rng.randint(1, 2))):
            planned = midnight + timedelta(hours=hour, minutes=rng.randint(0, 59))
            # A sitting can't start until the one before it has ended, plus a break. So
            # the clock only moves forward, and no two old plays share a `ts`.
            clock = max(planned, free_from)
            sitting = []
            for _ in range(rng.randint(4, 10)):
                track = rng.choice(catalogue)
                ms_played = track["duration_ms"]
                if rng.random() < 0.2:  # skipped part-way through
                    ms_played = rng.randint(5_000, track["duration_ms"])
                clock += timedelta(milliseconds=ms_played)
                sitting.append({"ts": to_ts(clock), "ms_played": ms_played, "track": track})
            sittings.append(sitting)
            free_from = clock + SESSION_BREAK
    return sittings


def overlap_sittings(plays: list[dict]) -> list[list[dict]]:
    """The fake API's plays as the export would hold them, grouped into sittings.

    The API gives no listen time, so it is worked out the way overlap_ts reads played_at,
    as the play's end: a play ran for the gap since the play before it ended. When the
    gap is longer than the track, something else came between, so the play starts a new
    sitting and is taken to have run for the whole track. Two plays the API stamped with
    one played_at have no gap to read, so the second is taken as whole too.

    The API lists a play only when it ran for 30 seconds or more and was not skipped
    (ADR 0032). So the record of a play the API returned says the same: it is never
    skipped, and a gap shorter than MIN_STREAM_MS is recorded as MIN_STREAM_MS.
    """
    sittings: list[list[dict]] = []
    previous_end = None
    for item in plays:
        track = export_track(item["track"])
        ended = parse_played_at(item["played_at"])
        ms_played = track["duration_ms"]
        if previous_end is None:
            sittings.append([])
        else:
            gap = (ended - previous_end) // timedelta(milliseconds=1)
            if gap > track["duration_ms"]:
                sittings.append([])
            elif gap > 0:
                ms_played = max(gap, MIN_STREAM_MS)
        sittings[-1].append(
            {
                "ts": overlap_ts(item["played_at"]),
                "ms_played": ms_played,
                "track": track,
                "skipped": False,
            }
        )
        previous_end = ended
    return sittings


def before_the_end(sittings: list[list[dict]]) -> list[list[dict]]:
    """The week's sittings the export holds: all but the last SITTINGS_AFTER_THE_EXPORT.

    An export stops on the day it was asked for and the sync runs on, so the newest plays
    are ones only the API has. A week with too few sittings to leave any out is kept
    whole.
    """
    if len(sittings) <= SITTINGS_AFTER_THE_EXPORT:
        return sittings
    return sittings[:-SITTINGS_AFTER_THE_EXPORT]


def uncounted_play(sitting: list[dict], ms_played: int, skipped: bool) -> dict:
    """One more play straight after a sitting's last one: a play the API never listed.

    The API leaves out a play that was skipped and a play under 30 seconds (ADR 0032),
    so the export has records in the week that no API play matches. The play is of the
    sitting's first track and ends `ms_played` after the sitting did, well inside the
    break before the next sitting, so no API play is anywhere near it.
    """
    ended = parse_ts(sitting[-1]["ts"]) + timedelta(milliseconds=ms_played)
    return {
        "ts": to_ts(ended),
        "ms_played": ms_played,
        "track": sitting[0]["track"],
        "skipped": skipped,
    }


def played_twice(play: dict) -> dict:
    """A second record of a play, with the same `ts` and track and a shorter ms_played.

    A real export holds such pairs, and `stg_plays` keeps the record that played longest
    (ADR 0032). The shorter one says it was skipped.
    """
    return {**play, "ms_played": play["ms_played"] // 2, "skipped": True}


def missed_sitting(
    rng: random.Random, sittings: list[list[dict]], tracks: list[dict]
) -> list[dict]:
    """A sitting the sync missed: whole plays, in the longest silence between two sittings.

    The sync keeps the last 50 plays and runs every half hour, so it can miss plays, and
    the export has them all the same (ADR 0032). These are plays the API would have
    listed: 30 seconds or more, not skipped. They sit in the middle of the longest break
    between two of the export's sittings, so they are a session of their own. Returns no
    plays when there is no break to put them in.
    """
    breaks = [
        (parse_ts(earlier[-1]["ts"]), parse_ts(later[0]["ts"]))
        for earlier, later in pairwise(sittings)
    ]
    if not breaks:
        return []
    # max() gives the first of two equally long breaks, so the pick is the same each run.
    start, end = max(breaks, key=lambda ends: ends[1] - ends[0])
    # Whole seconds, as every `ts` is.
    clock = start + timedelta(seconds=(end - start) // timedelta(seconds=2))
    sitting = []
    for track in rng.sample(tracks, k=min(MISSED_PLAYS, len(tracks))):
        clock += timedelta(milliseconds=track["duration_ms"])
        sitting.append(
            {
                "ts": to_ts(clock),
                "ms_played": track["duration_ms"],
                "track": track,
                "skipped": False,
            }
        )
    return sitting


def craft_week(
    rng: random.Random, sittings: list[list[dict]], tracks: list[dict]
) -> list[list[dict]]:
    """Turn the week's sittings into what the export holds of them. Returns the sittings.

    The sittings handed in are the fake API's own plays (overlap_sittings). What comes
    back ends before the week does, and holds the records with no API play and the play
    recorded twice. Each case is picked by its place, not by chance.
    """
    kept = [list(sitting) for sitting in before_the_end(sittings)]
    missed = missed_sitting(rng, kept, tracks)
    if len(kept) > SKIPPED_AFTER:
        kept[SKIPPED_AFTER].append(uncounted_play(kept[SKIPPED_AFTER], SKIPPED_MS, skipped=True))
    if len(kept) > SHORT_AFTER:
        kept[SHORT_AFTER].append(uncounted_play(kept[SHORT_AFTER], SHORT_MS, skipped=False))
    if len(kept) > TWICE_IN and len(kept[TWICE_IN]) > 1:
        # The shorter record goes first, so being first in the file is not what keeps
        # the longer one.
        kept[TWICE_IN].insert(1, played_twice(kept[TWICE_IN][1]))
    if missed:
        kept.append(missed)
    return kept


def craft_plays(plays: list[dict]) -> None:
    """Make two old plays the short ones the 30-second stream flag has to tell apart.

    One is skipped after 45 seconds: skipped, but still a stream. One runs for 9 seconds:
    under the 30 seconds that count. Only how long each played changes, before the
    records are built, so `skipped` and the reasons around it follow.
    """
    plays[SKIPPED_AT]["ms_played"] = SKIPPED_MS
    plays[SHORT_AT]["ms_played"] = SHORT_MS


def sitting_records(
    rng: random.Random, sitting: list[dict], conn_country: str, incognito_mode: bool | None
) -> list[dict]:
    """One sitting's records: one device, one address and one shuffle setting throughout.

    A play that says whether it was skipped is taken at its word. One that doesn't, an
    old play, was skipped when it stopped before the track's end.
    """
    platform = rng.choice(PLATFORMS)
    ip_addr = fake_ip(rng)
    shuffle = rng.random() < 0.3
    records = []
    reason_start = "clickrow"  # the first play of a sitting was picked by hand
    for play in sitting:
        track = play["track"]
        skipped = play.get("skipped", play["ms_played"] < track["duration_ms"])
        reason_end = "fwdbtn" if skipped else "trackdone"
        records.append(
            {
                "ts": play["ts"],
                "platform": platform,
                "ms_played": play["ms_played"],
                "conn_country": conn_country,
                "ip_addr": ip_addr,
                "master_metadata_track_name": track["name"],
                "master_metadata_album_artist_name": track["artist"],
                "master_metadata_album_album_name": track["album"],
                "spotify_track_uri": track["uri"],
                "episode_name": None,
                "episode_show_name": None,
                "spotify_episode_uri": None,
                "audiobook_title": None,
                "audiobook_uri": None,
                "audiobook_chapter_uri": None,
                "audiobook_chapter_title": None,
                "reason_start": reason_start,
                "reason_end": reason_end,
                "shuffle": shuffle,
                "skipped": skipped,
                "offline": False,
                "offline_timestamp": None,
                "incognito_mode": incognito_mode,
            }
        )
        # The next play starts the way this one ended.
        reason_start = reason_end
    return records


def craft_records(rng: random.Random, records: list[dict]) -> list[dict]:
    """Turn a few old records into the cases the uploader, the loader and the union must read.

    - A podcast episode: the track fields are null and the episode fields are set.
    - An audiobook chapter: the track and episode fields are null.
    - An offline play, the only kind here with an `offline_timestamp`: the second, since
      1970, the play started. Its unit in a real export is not known yet.
    - A play in incognito mode.
    - One pair of exact duplicates: a record written twice, every field the same.
    - One pair tied on ms_played: the same `ts`, track and listen time, and another
      `platform`. Nothing in the two records says which to keep, so `stg_plays` breaks
      the tie by file name and then position (ADR 0032).

    Each is picked by its place among the old plays, not by chance, so every seed has
    them all. Returns the records with each copy added after its twin.
    """
    podcast = records[PODCAST_AT]
    podcast.update(dict.fromkeys(TRACK_FIELDS))
    podcast.update(
        episode_name="Fake Episode 12: Kōrero mō te Pūoro",
        episode_show_name="Fake Pōdcast Show",
        spotify_episode_uri=f"spotify:episode:{fake_id(rng)}",
    )

    audiobook = records[AUDIOBOOK_AT]
    audiobook.update(dict.fromkeys(TRACK_FIELDS))
    # The shape of these two URIs is a guess: a real export's weren't read.
    audiobook.update(
        audiobook_title="Fake Audiobook",
        audiobook_uri=f"spotify:show:{fake_id(rng)}",
        audiobook_chapter_uri=f"spotify:episode:{fake_id(rng)}",
        audiobook_chapter_title="Fake Chapter 3",
    )

    offline = records[OFFLINE_AT]
    ended = datetime.strptime(offline["ts"], TS_FORMAT).replace(tzinfo=UTC)
    started = ended - timedelta(milliseconds=offline["ms_played"])
    offline.update(offline=True, offline_timestamp=int(started.timestamp()))

    records[INCOGNITO_AT]["incognito_mode"] = True

    duplicated = records[DUPLICATE_AT]
    tied = records[TIED_AT]
    # The tied copy was reported by another device: the next platform along.
    other_platform = PLATFORMS[(PLATFORMS.index(tied["platform"]) + 1) % len(PLATFORMS)]
    crafted = []
    for record in records:
        crafted.append(record)
        if record is duplicated:
            crafted.append(dict(record))
        if record is tied:
            crafted.append({**record, "platform": other_platform})
    return crafted


def split_into_files(records: list[dict]) -> list[tuple[str, list[dict]]]:
    """Cut the records, oldest first, into files named as Spotify names them.

    A year's records go in one file named for the year. A year with more than
    FILE_RECORDS is cut into files numbered from 0. Returns (file name, records) pairs.
    """
    by_year: dict[str, list[dict]] = {}
    for record in sorted(records, key=lambda record: record["ts"]):
        by_year.setdefault(record["ts"][:4], []).append(record)

    files = []
    for year, in_year in by_year.items():
        if len(in_year) <= FILE_RECORDS:
            files.append((f"Streaming_History_Audio_{year}.json", in_year))
            continue
        for number, start in enumerate(range(0, len(in_year), FILE_RECORDS)):
            name = f"Streaming_History_Audio_{year}_{number}.json"
            files.append((name, in_year[start : start + FILE_RECORDS]))
    return files


def build_export(seed: int, responses: list[tuple[datetime, dict]]) -> list[tuple[str, list[dict]]]:
    """The fake export for a seed and the fake API's responses of the same seed.

    Two stretches of old listening, then what the export holds of the API's week
    (craft_week). Returns (file name, records) pairs, oldest file first. The responses are read and
    never changed. The generator here is the export's own, seeded from the seed, so
    nothing it draws can move what the fake API's generator made.
    """
    rng = random.Random(f"fake export {seed}")
    week = api_plays(responses)
    week_tracks = {item["track"]["uri"]: export_track(item["track"]) for item in week}
    # Old plays are of tracks only the export knows and of tracks the API knows too.
    catalogue = [*only_here_tracks(rng), *week_tracks.values()]

    old = [(stretch, old_sittings(rng, catalogue, stretch)) for stretch in OLD_STRETCHES]
    craft_plays([play for _, sittings in old for sitting in sittings for play in sitting])
    records = [
        record
        for stretch, sittings in old
        for sitting in sittings
        for record in sitting_records(rng, sitting, stretch.conn_country, stretch.incognito_mode)
    ]
    records = craft_records(rng, records)

    # Everything above is drawn before the week is, so the old stretches, and the tracks
    # only they play, don't move when the week's cases change.
    for sitting in craft_week(rng, overlap_sittings(week), list(week_tracks.values())):
        records += sitting_records(rng, sitting, "NZ", False)
    return split_into_files(records)


def shared_plays(
    export: list[tuple[str, list[dict]]], responses: list[tuple[datetime, dict]]
) -> int:
    """How many of the fake API's plays the fake export holds too.

    A play is in both when a record has its track and the `ts` overlap_ts gives its
    played_at. A play recorded twice is one play.
    """
    held = {
        (record["ts"], record["spotify_track_uri"])
        for _, records in export
        for record in records
    }
    return sum(
        1
        for item in api_plays(responses)
        if (overlap_ts(item["played_at"]), item["track"]["uri"]) in held
    )


def write_export(folder: Path, files: list[tuple[str, list[dict]]]) -> None:
    """Write each file of the fake download into folder, creating it."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, records in files:
        # Names that aren't ASCII are written as text, not as \u escapes, in UTF-8. The
        # encoding and line endings are spelled out so every machine writes the same bytes.
        body = json.dumps(records, ensure_ascii=False, indent=2) + "\n"
        (folder / name).write_text(body, encoding="utf-8", newline="\n")
