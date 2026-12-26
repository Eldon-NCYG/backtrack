"""What `stg_plays` should hold for the fake data, worked out in Python with no SQL.

The fake API's responses and the fake export are built here the way `make fake` builds
them, and put together by the rules of ADR 0032, so the tests of the models have something
to compare a build of the fake data with that the models didn't make.

The match is simpler here than in the model, on purpose. In the fake data a record of a
play the API returned carries the play's end cut to the second, and no other record is
anywhere near a play of its track (tests/test_fake_export.py holds the generator to both).
So a play has a record exactly when the export holds that second and that track. The
edges of the rule itself, a second either way and two candidates, are in
tests/test_staging_union.py.

`expected_first_plays` goes one step on: each user's first counted play of each track, and
its New Zealand day, for tests/test_marts_first_play.py to hold `mart_track_first_play` to.
"""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from ingestion.api import fake_api
from ingestion.export import fake_export

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
NZ = ZoneInfo("Pacific/Auckland")
TRACK_URI_START = "spotify:track:"


def microseconds(moment: datetime) -> int:
    """An instant as microseconds since 1970: what DuckDB's epoch_us gives."""
    return (moment - EPOCH) // timedelta(microseconds=1)


def nz_hour(moment: datetime) -> int:
    """The New Zealand hour of the day of an instant, by Python's time zone data."""
    return moment.astimezone(NZ).hour


def nz_day(played_at: int) -> date:
    """The New Zealand calendar day of an instant given as microseconds since 1970."""
    return (EPOCH + timedelta(microseconds=played_at)).astimezone(NZ).date()


def api_plays(responses) -> dict:
    """Each play the fake API returned, once, with the fetch time of its last response."""
    plays = {}
    # Oldest fetch first, so the copy left standing is the one fetched last.
    for fetched_at, response in responses:
        for item in response["items"]:
            plays[(item["played_at"], item["track"]["id"])] = (fetched_at, item)
    return plays


def export_plays(export) -> dict:
    """Each music play the fake export holds, once: the record pick 2 of ADR 0032 keeps.

    Of the records that share a `ts` and a track, the one that played longest. A tie goes
    to the earlier file name and then the earlier position, which is the order they are
    read in here, so only a longer record replaces the one already kept.
    """
    kept = {}
    for name, records in sorted(export):
        for record in records:
            if record["spotify_track_uri"] is None:
                continue
            key = (record["ts"], record["spotify_track_uri"])
            if key not in kept or record["ms_played"] > kept[key]["ms_played"]:
                kept[key] = {**record, "file": name}
    return kept


def expected_plays(seed: int = 1, days: int = 7) -> list[dict]:
    """The plays of the fake data, one dict each, oldest first.

    `played_at` and `fetched_at` are microseconds since 1970. `fetched_at`, `album_id` and
    the context are None for a play only the export has, and `ms_played`, `skipped` and
    `is_stream` are None for a play only the API has. `hour_nz` is the New Zealand hour of
    the day of the time the play is kept under: the export's for a play the export has.
    """
    responses = fake_api.build_responses(seed, days)
    recorded = export_plays(fake_export.build_export(seed, responses))

    plays = []
    matched = set()
    for (played_at, track_id), (fetched_at, item) in api_plays(responses).items():
        context = item["context"] or {}
        play = {
            "user_id": 1,
            "played_at": microseconds(fake_export.parse_played_at(played_at)),
            "hour_nz": nz_hour(fake_export.parse_played_at(played_at)),
            "track_id": track_id,
            "album_id": item["track"]["album"]["id"],
            "context_type": context.get("type"),
            "context_uri": context.get("uri"),
            "source": "api",
            "ms_played": None,
            "skipped": None,
            "is_stream": None,
            "is_counted": True,
            "fetched_at": microseconds(fetched_at),
        }
        # The record of this play, if the export has one: the play's end, to the second.
        key = (played_at.partition(".")[0] + "Z", item["track"]["uri"])
        if key in recorded:
            matched.add(key)
            play.update(from_the_export(recorded[key]))
        plays.append(play)

    for key, record in recorded.items():
        if key not in matched:
            plays.append(
                {
                    "user_id": 1,
                    "track_id": record["spotify_track_uri"].removeprefix(TRACK_URI_START),
                    "album_id": None,
                    "context_type": None,
                    "context_uri": None,
                    "fetched_at": None,
                    **from_the_export(record),
                }
            )
    return sorted(plays, key=lambda play: (play["played_at"], play["track_id"]))


def expected_first_plays(seed: int = 1, days: int = 7) -> list[tuple]:
    """Each track's first counted play in the fake data: what `mart_track_first_play` should hold.

    One tuple for each user and track with a counted play, sorted: the user, the track, the
    earliest `played_at` among the pair's counted plays, as microseconds since 1970, and the
    New Zealand day of that play. A track whose plays were all skipped or short has none
    (ADR 0035).
    """
    first = {}
    for play in expected_plays(seed, days):
        if not play["is_counted"]:
            continue
        key = (play["user_id"], play["track_id"])
        if key not in first or play["played_at"] < first[key]:
            first[key] = play["played_at"]
    return sorted(
        (user_id, track_id, played_at, nz_day(played_at))
        for (user_id, track_id), played_at in first.items()
    )


def from_the_export(record: dict) -> dict:
    """What a play takes from its record: its time, its listen time and its flags."""
    is_stream = record["ms_played"] >= 30_000
    return {
        "played_at": microseconds(fake_export.parse_ts(record["ts"])),
        "hour_nz": nz_hour(fake_export.parse_ts(record["ts"])),
        "source": "export",
        "ms_played": record["ms_played"],
        "skipped": record["skipped"],
        "is_stream": is_stream,
        # Pick 3 of ADR 0032: 30 seconds or more, and not skipped.
        "is_counted": is_stream and record["skipped"] is not True,
    }
