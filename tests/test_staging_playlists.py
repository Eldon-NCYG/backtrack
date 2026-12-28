"""The staging model `stg_playlists` in transform/models/staging: one row per playlist per
user, from the answer fetched last.

raw.playlists_api holds every answer the sync saved, one an hour for as long as a playlist
stays in the last 50 plays. The model keeps one for each `user_id` and `playlist_id`: the one
with the newest `fetched_at`, and of two fetched at the same instant the one whose
`source_file` sorts last.

Three warehouses are read here, all in temp folders and none with a real playlist in it:

- the fake week (`built`, from conftest.py). It has one user and three playlists: one renamed
  part-way, one that never got an answer, and a private one with no cover and a null
  description.
- a crafted one (`crafted`): a copy of the fake warehouse whose raw.playlists_api is emptied
  and filled with invented answers, built under three session time zones. Each answer is here
  for a case the fake week can't show, and what each playlist's row should be is written out
  by hand.
- one with no answers at all (`no_answers`).

Every instant is read as whole microseconds since 1970, so nothing a test compares depends on
the time zone of the machine running it.
"""

import json
import re
import shutil
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import duckdb
import pytest
from dbt_runs import RAW_TABLES, TRANSFORM, manifest, not_passed, raw_snapshot, run_dbt, statuses

# The check that a model never asks the time or the zone is test_marts_dim_date.py's.
from test_marts_dim_date import CLOCKS, split_sql

# How the sessions' tests run one dbt test on a relation that was changed by hand.
from test_marts_sessions import failed_tests, run_dbt_test

from ingestion.api import fake_api

MODEL = "stg_playlists"
MODEL_ID = f"model.backtrack.{MODEL}"
SOURCE_ID = "source.backtrack.raw.playlists_api"
# The model's columns in order, with DuckDB's types.
TYPES = {
    "user_id": "INTEGER",
    "playlist_id": "VARCHAR",
    "playlist_name": "VARCHAR",
    "description": "VARCHAR",
    "owner_name": "VARCHAR",
    "is_public": "BOOLEAN",
    "is_collaborative": "BOOLEAN",
    "image_url": "VARCHAR",
    "snapshot_id": "VARCHAR",
    "last_fetched_at": "TIMESTAMP WITH TIME ZONE",
    # The same instant as New Zealand text, for the dashboard to show (ADR 0037).
    "last_fetched_at_nz": "VARCHAR",
}
# The one expression the two-column key is tested with.
KEY_EXPRESSION = "cast(user_id as varchar) || '|' || playlist_id"
KEY_TEST = "stg_playlists_key_is_unique"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# The session time zones the crafted warehouse is built under, in this order. dbt gets each
# one in the TZ variable, which DuckDB takes as the session's zone (test_staging.py shows it).
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Auckland"]


def nz_text(moment):
    """An instant as the model writes it out: New Zealand time, such as
    `3 March 2027, 13:00`. Worked out with Python's own time zone data."""
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    shown = moment.astimezone(ZoneInfo("Pacific/Auckland"))
    return f"{shown.day} {shown:%B %Y, %H:%M}"


def micros(moment):
    """An instant as whole microseconds since 1970: what DuckDB's epoch_us gives."""
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    return (moment - EPOCH) // timedelta(microseconds=1)


def query(warehouse, sql, zone="UTC"):
    con = duckdb.connect(str(warehouse), read_only=True)
    con.execute(f"set TimeZone = '{zone}'")
    rows = con.execute(sql).fetchall()
    con.close()
    return rows


def staged(warehouse, zone="UTC"):
    """Every row of staging.stg_playlists as a dict, by (user_id, playlist_id)."""
    rows = query(
        warehouse,
        "select user_id, playlist_id, playlist_name, description, owner_name, is_public, "
        "is_collaborative, image_url, snapshot_id, epoch_us(last_fetched_at), "
        "last_fetched_at_nz from staging.stg_playlists",
        zone,
    )
    found = {}
    for row in rows:
        # A playlist that came back twice for one user must fail, not hide behind a dict key.
        assert (row[0], row[1]) not in found, row[:2]
        found[(row[0], row[1])] = dict(zip(TYPES, row, strict=True))
    return found


# The crafted answers. Every ID, name, URL and file name below is invented.

RENAMED = "playlist_renamed"
TIED_WINNER_FIRST = "playlist_tied_winner_read_first"
TIED_WINNER_LAST = "playlist_tied_winner_read_last"
PRIVATE = "playlist_private"
NULL_IMAGES = "playlist_null_images"
BARE = "playlist_bare"
MANY_IMAGES = "playlist_many_images"
SHARED = "playlist_shared"


def answer(playlist_id, name, **changes):
    """A playlist's details as the API sends them, with the fields the model reads."""
    body = {
        "collaborative": False,
        "description": "",
        "id": playlist_id,
        "images": [
            {"height": None, "url": f"https://images.example/{playlist_id}.jpg", "width": None}
        ],
        "name": name,
        "owner": {"display_name": "Invented owner", "id": "invented_owner", "type": "user"},
        "public": True,
        "snapshot_id": f"snapshot of {name}",
        "uri": f"spotify:playlist:{playlist_id}",
    }
    return {**body, **changes}


# Each answer as (user_id, fetched_at, source_file, playlist_id, the answer), in the order the
# rows are written to the raw table.
CRAFTED_ANSWERS = [
    # Three answers for one playlist. The one fetched last is written neither first nor last,
    # its file name sorts between the other two, and so does its playlist name. So a model
    # that keeps the first answer, the oldest, an arbitrary one, or the one whose file or name
    # sorts first or last, shows another name.
    (
        1,
        "2027-03-01T11:00:00Z",
        "crafted/dt=2027-03-01/aaa_fetched_second.json",
        RENAMED,
        answer(RENAMED, "An invented middle name"),
    ),
    (
        1,
        "2027-03-01T12:00:00Z",
        "crafted/dt=2027-03-01/mmm_fetched_last.json",
        RENAMED,
        answer(RENAMED, "Invented new name", description="Renamed twice."),
    ),
    (
        1,
        "2027-03-01T10:00:00Z",
        "crafted/dt=2027-03-01/zzz_fetched_first.json",
        RENAMED,
        answer(RENAMED, "Zed, the invented old name"),
    ),
    # Two answers fetched at the same instant: the file with the later name is kept. In one
    # pair that answer is written first, in the other it is written last, so a model with no
    # tie-break that kept whichever it read first, or last, gets one pair wrong.
    (
        1,
        "2027-03-02T09:00:00Z",
        "crafted/dt=2027-03-02/090000_b.json",
        TIED_WINNER_FIRST,
        answer(TIED_WINNER_FIRST, "Tied, from the later file name"),
    ),
    (
        1,
        "2027-03-02T09:00:00Z",
        "crafted/dt=2027-03-02/090000_a.json",
        TIED_WINNER_FIRST,
        answer(TIED_WINNER_FIRST, "Tied, from the earlier file name"),
    ),
    (
        1,
        "2027-03-02T09:00:00Z",
        "crafted/dt=2027-03-02/090000_c.json",
        TIED_WINNER_LAST,
        answer(TIED_WINNER_LAST, "Tied, from the earlier file name"),
    ),
    (
        1,
        "2027-03-02T09:00:00Z",
        "crafted/dt=2027-03-02/090000_d.json",
        TIED_WINNER_LAST,
        answer(TIED_WINNER_LAST, "Tied, from the later file name"),
    ),
    # A private playlist with an empty list of images and a null description.
    (
        1,
        "2027-03-03T00:00:00Z",
        "crafted/dt=2027-03-03/private.json",
        PRIVATE,
        answer(PRIVATE, "Invented private playlist", public=False, images=[], description=None),
    ),
    # `images` is null, which Spotify's docs allow, and so is `public`. The description is
    # the empty string most playlists have.
    (
        1,
        "2027-03-03T01:00:00Z",
        "crafted/dt=2027-03-03/null_images.json",
        NULL_IMAGES,
        answer(NULL_IMAGES, "Invented playlist with null images", images=None, public=None),
    ),
    # An answer with nothing in it but the ID: every detail is null, and the build passes.
    (
        1,
        "2027-03-03T02:00:00Z",
        "crafted/dt=2027-03-03/bare.json",
        BARE,
        {"id": BARE},
    ),
    # Three images, widest first as Spotify lists them. The first is neither first nor last
    # by its URL. This one is collaborative, has a description and has another owner.
    (
        1,
        "2027-03-03T03:00:00Z",
        "crafted/dt=2027-03-03/many_images.json",
        MANY_IMAGES,
        answer(
            MANY_IMAGES,
            "Invented playlist with three images",
            collaborative=True,
            description="An invented description.",
            owner={"display_name": "Another invented owner", "id": "another_owner"},
            images=[
                {"height": 640, "url": "https://images.example/m-640.jpg", "width": 640},
                {"height": 300, "url": "https://images.example/a-300.jpg", "width": 300},
                {"height": 60, "url": "https://images.example/z-60.jpg", "width": 60},
            ],
        ),
    ),
    # One playlist two users play from. Each user's answer is that user's row.
    (
        2,
        "2027-03-04T15:00:00Z",
        "crafted/dt=2027-03-04/shared_user_2.json",
        SHARED,
        answer(SHARED, "Shared, as user 2 saw it"),
    ),
    (
        1,
        "2027-03-04T09:00:00Z",
        "crafted/dt=2027-03-04/shared_user_1.json",
        SHARED,
        answer(SHARED, "Shared, as user 1 saw it"),
    ),
    # User 11's own answer for it: `1` and `1playlist...` must not run together with `11`.
    (
        11,
        "2027-03-04T10:00:00Z",
        "crafted/dt=2027-03-04/shared_user_11.json",
        SHARED,
        answer(SHARED, "Shared, as user 11 saw it"),
    ),
]


def row(user_id, playlist_id, name, fetched_at, **changes):
    """What stg_playlists should hold for one of the answers `answer` makes."""
    expected = {
        "user_id": user_id,
        "playlist_id": playlist_id,
        "playlist_name": name,
        "description": "",
        "owner_name": "Invented owner",
        "is_public": True,
        "is_collaborative": False,
        "image_url": f"https://images.example/{playlist_id}.jpg",
        "snapshot_id": f"snapshot of {name}",
        "last_fetched_at": micros(fetched_at),
        "last_fetched_at_nz": nz_text(fetched_at),
    }
    return {**expected, **changes}


# The rows the crafted answers should give, written out by hand: one per user and playlist.
EXPECTED = {
    (1, RENAMED): row(
        1, RENAMED, "Invented new name", "2027-03-01T12:00:00Z", description="Renamed twice."
    ),
    (1, TIED_WINNER_FIRST): row(
        1, TIED_WINNER_FIRST, "Tied, from the later file name", "2027-03-02T09:00:00Z"
    ),
    (1, TIED_WINNER_LAST): row(
        1, TIED_WINNER_LAST, "Tied, from the later file name", "2027-03-02T09:00:00Z"
    ),
    (1, PRIVATE): row(
        1,
        PRIVATE,
        "Invented private playlist",
        "2027-03-03T00:00:00Z",
        is_public=False,
        image_url=None,
        description=None,
    ),
    (1, NULL_IMAGES): row(
        1,
        NULL_IMAGES,
        "Invented playlist with null images",
        "2027-03-03T01:00:00Z",
        is_public=None,
        image_url=None,
    ),
    (1, BARE): {
        "user_id": 1,
        "playlist_id": BARE,
        "playlist_name": None,
        "description": None,
        "owner_name": None,
        "is_public": None,
        "is_collaborative": None,
        "image_url": None,
        "snapshot_id": None,
        "last_fetched_at": micros("2027-03-03T02:00:00Z"),
        "last_fetched_at_nz": "3 March 2027, 15:00",
    },
    (1, MANY_IMAGES): row(
        1,
        MANY_IMAGES,
        "Invented playlist with three images",
        "2027-03-03T03:00:00Z",
        is_collaborative=True,
        description="An invented description.",
        owner_name="Another invented owner",
        image_url="https://images.example/m-640.jpg",
    ),
    (1, SHARED): row(1, SHARED, "Shared, as user 1 saw it", "2027-03-04T09:00:00Z"),
    (2, SHARED): row(2, SHARED, "Shared, as user 2 saw it", "2027-03-04T15:00:00Z"),
    (11, SHARED): row(11, SHARED, "Shared, as user 11 saw it", "2027-03-04T10:00:00Z"),
}


def replace_answers(warehouse, answers):
    """Empty raw.playlists_api and fill it with answers, built the way the loader builds them."""
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.playlists_api")
    for user_id, fetched_at, source_file, playlist_id, body in answers:
        con.execute(
            """
            insert into raw.playlists_api
            select
                cast(? as integer) as user_id,
                cast(? as timestamptz) as fetched_at,
                ? as playlist_id,
                cast(? as json) as answer,
                ? as source_file,
                now() as loaded_at
            """,
            [user_id, fetched_at, playlist_id, json.dumps(body), source_file],
        )
    con.close()


def rows_or_nothing(warehouse):
    """The model's rows, or None if it is missing.

    A broken build must fail the tests that read it, each for its own reason, not stop the
    fixture: test_the_crafted_build_passes_every_test_under_each_time_zone says whether it
    passed.
    """
    try:
        return staged(warehouse)
    except duckdb.Error:
        return None


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built three times over: once under each zone in ZONES."""
    work = tmp_path_factory.mktemp("crafted-playlists")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    replace_answers(warehouse, CRAFTED_ANSWERS)
    raw_before = raw_snapshot(warehouse)

    builds = {}
    for zone in ZONES:
        result, target = run_dbt(work, warehouse, zone.lower().replace("/", "-"), time_zone=zone)
        builds[zone] = {"result": result, "target": target, "rows": rows_or_nothing(warehouse)}
    return {
        "work": work,
        "warehouse": warehouse,
        "raw_before": raw_before,
        "builds": builds,
        # The rows from the first build, under UTC.
        "rows": builds["UTC"]["rows"],
    }


@pytest.fixture(scope="module")
def no_answers(built, tmp_path_factory):
    """The fake week's plays with an empty raw.playlists_api, and one build on it."""
    work = tmp_path_factory.mktemp("no-answers")
    warehouse = work / "no-answers.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    replace_answers(warehouse, [])
    result, target = run_dbt(work, warehouse, "no-answers")
    return {"warehouse": warehouse, "result": result, "target": target}


# What the generator made, for the fake week: the default seed and days, as `make fake` uses.


@pytest.fixture(scope="module")
def fake_week():
    """The three fake playlists, and each answered playlist's last answer and its fetch time."""
    _, playlists = fake_api.build_week(seed=1, days=7)
    last = {}
    for fetched_at, playlist_id, details in fake_api.build_playlist_answers(seed=1, days=7):
        # Oldest fetch first, so the one left for each playlist is its last.
        last[playlist_id] = (fetched_at, details)
    return {"playlists": playlists, "last": last}


# AC1: one row per user_id and playlist_id, from the answer fetched last.


def test_the_fake_week_has_one_row_for_each_answered_playlist(built, fake_week):
    assert built["result"].returncode == 0, built["result"].stdout
    rows = staged(built["warehouse"])
    answered = query(
        built["warehouse"], "select distinct user_id, playlist_id from raw.playlists_api"
    )
    answers = query(built["warehouse"], "select count(*) from raw.playlists_api")[0][0]
    assert sorted(rows) == sorted(answered)
    assert sorted(rows) == sorted((1, playlist_id) for playlist_id in fake_week["last"])
    # Two playlists answered, each many times over: the repeats are what the model removes.
    assert len(rows) == 2
    assert answers > 10 * len(rows)


def test_the_fake_renamed_playlist_shows_its_new_name_and_new_snapshot_id(built, fake_week):
    before = fake_week["playlists"][fake_api.RENAMED]
    after = fake_api.renamed(before)
    assert after["name"] != before["name"]
    assert after["snapshot_id"] != before["snapshot_id"]
    # Both names are in the raw table: the model picks between them.
    names = query(
        built["warehouse"],
        f"select distinct answer ->> 'name' from raw.playlists_api "
        f"where playlist_id = '{before['id']}' order by all",
    )
    assert [name for (name,) in names] == sorted([before["name"], after["name"]])

    found = staged(built["warehouse"])[(1, before["id"])]

    assert found["playlist_name"] == after["name"] == "Fake Playlist 01, renamed"
    assert found["snapshot_id"] == after["snapshot_id"]
    assert found["description"] == "Renamed part-way through the week."


def test_every_fake_row_is_its_playlists_last_answer(built, fake_week):
    rows = staged(built["warehouse"])
    assert rows
    for (_, playlist_id), found in rows.items():
        fetched_at, details = fake_week["last"][playlist_id]
        assert found == {
            "user_id": 1,
            "playlist_id": playlist_id,
            "playlist_name": details["name"],
            "description": details["description"],
            "owner_name": "Fake Listener",
            "is_public": details["public"],
            "is_collaborative": False,
            "image_url": details["images"][0]["url"] if details["images"] else None,
            "snapshot_id": details["snapshot_id"],
            "last_fetched_at": micros(fetched_at),
            "last_fetched_at_nz": nz_text(fetched_at),
        }


def test_each_crafted_playlist_has_the_row_written_out_by_hand(crafted):
    assert crafted["rows"] == EXPECTED
    # One row per user and playlist, from fourteen answers.
    keys = {(user_id, playlist_id) for user_id, _, _, playlist_id, _ in CRAFTED_ANSWERS}
    assert len(CRAFTED_ANSWERS) == 14
    assert len(crafted["rows"]) == len(keys) == 10


def test_the_answer_fetched_last_is_kept_wherever_it_is_read_and_however_it_sorts(crafted):
    answers = [a for a in CRAFTED_ANSWERS if a[3] == RENAMED]
    newest = max(answers, key=lambda a: micros(a[1]))
    # The crafted rows are what the comment says: the newest is in the middle every other way.
    assert answers.index(newest) == 1
    assert sorted(a[2] for a in answers).index(newest[2]) == 1
    assert sorted(a[4]["name"] for a in answers).index(newest[4]["name"]) == 1

    found = crafted["rows"][(1, RENAMED)]

    assert found["playlist_name"] == newest[4]["name"] == "Invented new name"
    assert found["snapshot_id"] == "snapshot of Invented new name"
    assert found["description"] == "Renamed twice."
    assert found["last_fetched_at"] == micros("2027-03-01T12:00:00Z")


@pytest.mark.parametrize("playlist_id", [TIED_WINNER_FIRST, TIED_WINNER_LAST])
def test_answers_fetched_at_the_same_instant_keep_the_file_with_the_later_name(
    crafted, playlist_id
):
    first, second = [a for a in CRAFTED_ANSWERS if a[3] == playlist_id]
    assert first[1] == second[1]
    later_file = max(first, second, key=lambda a: a[2])
    # In one pair the kept answer is written first, in the other last.
    assert (later_file is first) == (playlist_id == TIED_WINNER_FIRST)

    found = crafted["rows"][(1, playlist_id)]

    assert found["playlist_name"] == later_file[4]["name"] == "Tied, from the later file name"
    assert found["snapshot_id"] == later_file[4]["snapshot_id"]


def test_the_same_rows_come_out_of_every_build(crafted):
    # Three builds of the same raw rows, each under another session time zone.
    for zone in ZONES:
        assert crafted["builds"][zone]["rows"] == EXPECTED, zone
    assert staged(crafted["warehouse"]) == EXPECTED


def model_sql():
    return split_sql((TRANSFORM / "models" / "staging" / f"{MODEL}.sql").read_text())


def test_the_model_numbers_the_answers_per_user_and_playlist_newest_first_then_by_file():
    # Two tied answers are kept apart by the crafted rows above. The SQL is read too, because
    # a tie-break left out can still come out right by chance on a small table.
    code, comments = model_sql()
    windows = [window.strip() for window in re.findall(r"over\(([^)]*)\)", code)]
    assert windows == [
        "partition by user_id, playlist_id order by fetched_at desc, source_file desc"
    ]
    assert "qualify row_number() over(" in code
    # It is the rule of keep_newest_copy written out, and the comments say why: this table
    # has no `position` for the macro to sort by.
    assert "keep_newest_copy(" not in code
    for said in ("keep_newest_copy", "position", "assert_raw_playlists_api_key_is_unique"):
        assert said in comments, said


def test_a_second_users_answer_for_the_same_playlist_is_its_own_row(crafted):
    shared = {key: found for key, found in crafted["rows"].items() if key[1] == SHARED}
    assert sorted(shared) == [(1, SHARED), (2, SHARED), (11, SHARED)]
    assert {key: found["playlist_name"] for key, found in shared.items()} == {
        (1, SHARED): "Shared, as user 1 saw it",
        (2, SHARED): "Shared, as user 2 saw it",
        (11, SHARED): "Shared, as user 11 saw it",
    }
    # Each keeps its own fetch time: user 2's is the latest of the three.
    assert shared[(1, SHARED)]["last_fetched_at"] == micros("2027-03-04T09:00:00Z")
    assert shared[(2, SHARED)]["last_fetched_at"] == micros("2027-03-04T15:00:00Z")


# AC2: no answer, no row. A private playlist, a null description and an empty one.


def test_the_fake_playlist_that_never_got_an_answer_has_no_row(built, fake_week):
    unreadable = fake_week["playlists"][fake_api.UNREADABLE]["id"]
    # It was played from, so it is in the plays, and the sync never saved an answer for it.
    played = query(
        built["warehouse"],
        f"select count(*) from staging.stg_plays where playlist_id = '{unreadable}'",
    )
    assert played[0][0] > 0
    assert unreadable not in fake_week["last"]

    rows = staged(built["warehouse"])

    assert (1, unreadable) not in rows
    assert unreadable not in {playlist_id for _, playlist_id in rows}


def test_the_fake_private_playlist_is_not_public_and_has_no_image_and_a_null_description(
    built, fake_week
):
    private = fake_week["playlists"][fake_api.PRIVATE]

    found = staged(built["warehouse"])[(1, private["id"])]

    assert found["is_public"] is False
    assert found["image_url"] is None
    assert found["description"] is None
    assert found["playlist_name"] == "Fake Playlist 03"
    # The other fake playlist is public and has a cover.
    other = staged(built["warehouse"])[(1, fake_week["playlists"][fake_api.RENAMED]["id"])]
    assert other["is_public"] is True
    assert other["image_url"] == "https://images.example/fake-playlist-01.jpg"


def test_an_empty_string_description_stays_an_empty_string_and_a_null_stays_null(crafted):
    rows = crafted["rows"]
    # As delivered: the model doesn't turn one into the other.
    assert rows[(1, NULL_IMAGES)]["description"] == ""
    assert rows[(1, SHARED)]["description"] == ""
    assert rows[(1, PRIVATE)]["description"] is None
    assert rows[(1, BARE)]["description"] is None
    assert rows[(1, MANY_IMAGES)]["description"] == "An invented description."
    # And the two are told apart in the view itself, not only in Python.
    counted = query(
        crafted["warehouse"],
        "select count(*) filter (where description = ''), "
        "count(*) filter (where description is null) from staging.stg_playlists",
    )
    assert counted == [(6, 2)]


def test_a_raw_table_with_no_answers_at_all_still_builds_with_no_rows(no_answers):
    assert query(no_answers["warehouse"], "select count(*) from raw.playlists_api") == [(0,)]
    assert no_answers["result"].returncode == 0, no_answers["result"].stdout
    assert not_passed(no_answers["target"]) == {}
    assert statuses(no_answers["target"])[MODEL_ID] == "success"
    assert "WARNING" not in no_answers["result"].stdout
    assert staged(no_answers["warehouse"]) == {}
    described = query(no_answers["warehouse"], "describe staging.stg_playlists")
    assert {r[0]: r[1] for r in described} == TYPES


def test_an_answer_with_nothing_but_an_id_has_a_row_of_nulls_and_passes(crafted):
    found = crafted["rows"][(1, BARE)]
    assert {name for name, value in found.items() if value is not None} == {
        "user_id",
        "playlist_id",
        "last_fetched_at",
        "last_fetched_at_nz",
    }


# AC3: booleans, an instant, and the first image.


def test_the_view_has_exactly_its_eleven_columns_with_these_types(built, crafted):
    # Ten until the Data health page needed the last fetch as New Zealand text (ADR 0037).
    assert len(TYPES) == 11
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        described = query(warehouse, "describe staging.stg_playlists")
        assert [r[0] for r in described] == list(TYPES)
        assert {r[0]: r[1] for r in described} == TYPES
    assert TYPES["is_public"] == TYPES["is_collaborative"] == "BOOLEAN"
    assert TYPES["last_fetched_at"] == "TIMESTAMP WITH TIME ZONE"


def test_is_public_and_is_collaborative_are_true_false_or_null_as_the_answer_says(crafted):
    rows = crafted["rows"]
    assert rows[(1, RENAMED)]["is_public"] is True
    assert rows[(1, PRIVATE)]["is_public"] is False
    # Spotify's docs let `public` be null. It stays null: no test says it is always filled.
    assert rows[(1, NULL_IMAGES)]["is_public"] is None
    assert rows[(1, MANY_IMAGES)]["is_collaborative"] is True
    assert rows[(1, RENAMED)]["is_collaborative"] is False


def test_last_fetched_at_is_the_same_instant_as_the_kept_answers_fetched_at(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        newest = query(
            warehouse,
            "select user_id, playlist_id, epoch_us(max(fetched_at)) from raw.playlists_api "
            "group by all",
        )
        rows = staged(warehouse)
        assert {(u, p): moment for u, p, moment in newest} == {
            key: found["last_fetched_at"] for key, found in rows.items()
        }
        assert rows


def test_last_fetched_at_nz_is_that_instant_on_a_new_zealand_clock_built_under_any_zone(crafted):
    by_hand = {
        # March is summer time in New Zealand, 13 hours ahead of UTC.
        (1, PRIVATE): "3 March 2027, 13:00",
        (1, RENAMED): "2 March 2027, 01:00",
        # 15:00 UTC on the 4th is 4 am on the 5th.
        (2, SHARED): "5 March 2027, 04:00",
    }
    for zone, build in crafted["builds"].items():
        for key, text in by_hand.items():
            assert build["rows"][key]["last_fetched_at_nz"] == text, (zone, key)
        for found in build["rows"].values():
            moment = EPOCH + timedelta(microseconds=found["last_fetched_at"])
            assert found["last_fetched_at_nz"] == nz_text(moment), zone


def test_every_fake_rows_text_is_its_last_fetch_on_a_new_zealand_clock(built):
    rows = staged(built["warehouse"])
    assert rows
    for found in rows.values():
        moment = EPOCH + timedelta(microseconds=found["last_fetched_at"])
        assert found["last_fetched_at_nz"] == nz_text(moment)


@pytest.mark.parametrize("zone", ZONES)
def test_the_view_reads_the_same_under_any_session_time_zone(crafted, zone):
    assert staged(crafted["warehouse"], zone) == EXPECTED


def test_image_url_is_the_first_images_url(crafted):
    images = next(a[4]["images"] for a in CRAFTED_ANSWERS if a[3] == MANY_IMAGES)
    urls = [image["url"] for image in images]
    # The first is neither first nor last by its text, so min() or max() gives another.
    assert sorted(urls).index(urls[0]) == 1

    found = crafted["rows"][(1, MANY_IMAGES)]

    assert found["image_url"] == urls[0] == "https://images.example/m-640.jpg"


def test_images_as_an_empty_list_and_as_null_both_give_a_null_image_url(crafted):
    raw = dict(
        query(
            crafted["warehouse"],
            "select playlist_id, cast(answer -> 'images' as varchar) from raw.playlists_api "
            f"where playlist_id in ('{PRIVATE}', '{NULL_IMAGES}', '{BARE}')",
        )
    )
    # An empty list, a JSON null, and no `images` at all.
    assert raw == {PRIVATE: "[]", NULL_IMAGES: "null", BARE: None}
    for playlist_id in raw:
        assert crafted["rows"][(1, playlist_id)]["image_url"] is None, playlist_id


# AC4: the tests on the model, as the manifest shows them.


def attached(target):
    """The generic tests written under the model in the .yml, as (kind, column or expression)."""
    return sorted(
        (node["test_metadata"]["name"], node["test_metadata"]["kwargs"]["column_name"])
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == MODEL_ID
    )


def model_tests(target):
    return [
        node
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == MODEL_ID
    ]


def test_the_model_has_these_tests_and_no_others(built, crafted, no_answers):
    assert attached(built["target"]) == [
        ("not_null", "last_fetched_at"),
        ("not_null", "last_fetched_at_nz"),
        ("not_null", "playlist_id"),
        ("not_null", "user_id"),
        ("unique", KEY_EXPRESSION),
    ]
    # Every one of them is dbt's own, fails the build when it fails, and passed everywhere.
    found = [built["target"], no_answers["target"]]
    found += [build["target"] for build in crafted["builds"].values()]
    for node in model_tests(built["target"]):
        assert node["test_metadata"].get("namespace") is None
        assert node["config"]["severity"].lower() == "error"
        assert not node["config"]["store_failures"]
        for target in found:
            assert statuses(target)[node["unique_id"]] == "pass", node["unique_id"]


def test_the_key_has_the_built_in_unique_test_on_one_expression_of_its_two_columns(built):
    (unique,) = [
        node for node in model_tests(built["target"]) if node["test_metadata"]["name"] == "unique"
    ]
    expression = unique["test_metadata"]["kwargs"]["column_name"]
    assert expression == KEY_EXPRESSION
    for column in ("user_id", "playlist_id"):
        assert column in expression, column
    assert unique["name"] == KEY_TEST
    # Attached to the model, not to one column.
    assert unique["column_name"] is None
    assert unique["depends_on"]["nodes"] == [MODEL_ID]


def test_no_detail_column_has_a_not_null_test(built):
    # Only what the API guarantees is tested: a playlist can be private or not, and can have
    # no description, no cover and an owner with no display name.
    not_null = {column for kind, column in attached(built["target"]) if kind == "not_null"}
    assert not_null == {"user_id", "playlist_id", "last_fetched_at", "last_fetched_at_nz"}
    for column in ("is_public", "description", "image_url", "owner_name"):
        assert column not in not_null


@pytest.mark.parametrize("zone", ["UTC", "Pacific/Auckland"])
def test_the_key_expression_gives_one_value_for_each_key_and_no_more(built, crafted, zone):
    # Run on the raw answers, where every key repeats: the expression must give as many
    # values as there are keys, so the unique test fails on a repeat and only on a repeat.
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        rows, values, keys = query(
            warehouse,
            f"select count(*), count(distinct {KEY_EXPRESSION}), "
            "count(distinct (user_id, playlist_id)) from raw.playlists_api",
            zone,
        )[0]
        assert values == keys
        assert rows > keys
    # User 1, 2 and 11 with one playlist are three values, and each crafted row has its own.
    values = query(crafted["warehouse"], f"select {KEY_EXPRESSION} from staging.stg_playlists")
    assert len({value for (value,) in values}) == len(EXPECTED)
    assert (f"1|{SHARED}",) in values and (f"11|{SHARED}",) in values


def test_a_playlist_repeated_for_one_user_fails_the_key_test(crafted, tmp_path):
    # The view itself can't be given a repeat, so a stand-in is: in a copy of the warehouse,
    # staging.stg_playlists becomes a table with the view's own rows. `dbt test` reads
    # whatever has that name and builds nothing.
    warehouse = tmp_path / "repeated.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("create table main.stand_in as select * from staging.stg_playlists")
    con.execute("drop view staging.stg_playlists")
    con.execute("create table staging.stg_playlists as select * from main.stand_in")
    con.close()

    # With the view's rows as they are, the stand-in passes: two users with one playlist
    # are two keys.
    result, target = run_dbt_test(tmp_path, warehouse, "stand-in", KEY_TEST)
    assert result.returncode == 0, result.stdout
    assert failed_tests(target) == []

    # One user's row for one playlist a second time is the same key twice.
    con = duckdb.connect(str(warehouse))
    con.execute(
        "insert into staging.stg_playlists select * from main.stand_in "
        f"where user_id = 1 and playlist_id = '{SHARED}'"
    )
    repeats = con.execute(
        "select user_id, playlist_id, count(*) from staging.stg_playlists "
        "group by all having count(*) > 1"
    ).fetchall()
    con.close()
    assert repeats == [(1, SHARED, 2)]

    result, target = run_dbt_test(tmp_path, warehouse, "repeated", KEY_TEST)

    assert result.returncode != 0
    assert failed_tests(target) == [KEY_TEST]


# AC10: a view in `staging`, read from the raw table alone.


def test_stg_playlists_is_a_view_in_the_staging_schema(built):
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables "
        f"where table_name = '{MODEL}'",
    )
    assert found == [("staging", MODEL, "VIEW")]
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["config"]["materialized"] == "view"
    assert node["schema"] == "staging"
    assert node["original_file_path"] == "models/staging/stg_playlists.sql"
    assert statuses(built["target"])[MODEL_ID] == "success"


def test_the_model_reads_the_one_raw_table_and_no_other_model(built):
    # Staging renames, casts and filters. It doesn't join: a playlist with no answer is
    # added later, from the plays.
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["depends_on"]["nodes"] == [SOURCE_ID]
    assert node["sources"] == [["raw", "playlists_api"]]
    assert node["refs"] == []
    code, _ = model_sql()
    assert " join " not in code


# AC11: the model and every column is described, and the description states the grain.


def description():
    return (TRANSFORM / "models" / "staging" / "_staging.yml").read_text()


def test_the_model_and_every_column_has_a_description(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["description"].strip()
    # Every column the view has is documented, in the view's own order, and no other.
    assert list(node["columns"]) == list(TYPES)
    for name, column in node["columns"].items():
        assert column["description"].strip(), name
    assert node["patch_path"] == "backtrack://models/staging/_staging.yml"


def test_the_models_description_states_its_grain_and_which_answer_is_kept(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    said = " ".join(node["description"].split())
    assert said.startswith("Grain: one row per playlist per user."), said
    for part in ("`user_id`", "`playlist_id`", "`raw.playlists_api`", "fetched last"):
        assert part in said, part
    # A playlist that never got an answer is not here.
    assert "no row" in said


def test_the_description_column_says_it_stays_as_delivered(built):
    columns = manifest(built["target"])["nodes"][MODEL_ID]["columns"]
    said = " ".join(columns["description"]["description"].split())
    assert "as delivered" in said
    assert "an empty string stays empty and a null stays null" in said
    image = " ".join(columns["image_url"]["description"].split())
    assert "first image" in image and "Null" in image


def test_the_staging_yml_names_the_model_where_it_says_what_the_file_holds():
    assert f"  - name: {MODEL}\n" in description()


# AC12: nothing reads the clock or the session's time zone, and the builds pass.


def test_the_model_reads_no_clock_and_the_one_text_it_makes_is_the_shared_macros():
    code, _ = model_sql()
    for clock in CLOCKS:
        assert clock not in code, clock
    # last_fetched_at is fetched_at as it is: an instant, with no zone to name. The model
    # itself converts nothing: the one New Zealand text is made by macros/nz_text.sql,
    # which names the zone (ADR 0037).
    for conversion in ("time zone", "timezone", "strftime", "::", "as date", "as timestamp"):
        assert conversion not in code, conversion
    assert "fetched_at as last_fetched_at," in code
    assert "{{ nz_text('fetched_at') }} as last_fetched_at_nz" in code
    assert code.count("nz_text(") == 1
    macro, _ = split_sql((TRANSFORM / "macros" / "nz_text.sql").read_text())
    assert "at time zone 'pacific/auckland'" in macro
    for clock in CLOCKS:
        assert clock not in macro, clock


def test_the_crafted_build_passes_every_test_under_each_time_zone(crafted):
    for zone, build in crafted["builds"].items():
        assert build["result"].returncode == 0, build["result"].stdout
        assert not_passed(build["target"]) == {}, zone
        assert statuses(build["target"])[MODEL_ID] == "success", zone
        assert "WARN=0" in build["result"].stdout, zone
        assert "WARNING" not in build["result"].stdout, zone


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert set(crafted["raw_before"]) == RAW_TABLES
    assert crafted["raw_before"]["playlists_api"][1] == len(CRAFTED_ANSWERS)
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]
