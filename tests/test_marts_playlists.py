"""The playlist dimension: `dim_playlist`, a table in schema `marts` with one row per playlist
played from.

Its rows come from the plays and its details from the answers (ADR 0010): every playlist ID in
`stg_plays`, left joined to `stg_playlists`. A playlist that never got an answer has a row
with a null name. A playlist with an answer and no play has no row. It has no `user_id`, so
when two users each have an answer for one playlist it takes the one fetched last, and the
lower `user_id` when both were fetched at the same instant.

Three warehouses are read here, all in temp folders and none with a real play or playlist:

- the fake week (`built`, from conftest.py): one user, three playlists played from, two of
  them answered.
- a crafted one (`crafted`): a copy of the fake warehouse whose two raw tables are emptied and
  filled with invented plays and answers, built under three session time zones. What each
  playlist's row should be is written out by hand.
- the fake week's plays with no answers at all (`no_answers`).
"""

import re
import shutil
from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from dbt_runs import RAW_TABLES, TRANSFORM, manifest, not_passed, raw_snapshot, run_dbt, statuses

# The check that a model never asks the time or the zone is test_marts_dim_date.py's.
from test_marts_dim_date import CLOCKS, split_sql

# How the sessions' tests write crafted plays and run one dbt test on a changed table.
from test_marts_sessions import add_plays, failed_tests, micros, query, run_dbt_test, track_body

# How the staging tests write crafted answers and read the staging view.
from test_staging_playlists import answer, nz_text, replace_answers, staged

from ingestion.api import fake_api

MODEL = "dim_playlist"
MODEL_ID = f"model.backtrack.{MODEL}"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
FACT_ID = "model.backtrack.fct_plays"
# The model's columns in order, with DuckDB's types: the ones the star schema draws.
TYPES = {
    "playlist_id": "VARCHAR",
    "playlist_name": "VARCHAR",
    "description": "VARCHAR",
    "owner_name": "VARCHAR",
    "is_public": "BOOLEAN",
    "is_collaborative": "BOOLEAN",
    "image_url": "VARCHAR",
    "last_fetched_at": "TIMESTAMP WITH TIME ZONE",
    # The same instant as New Zealand text, carried from stg_playlists (ADR 0037).
    "last_fetched_at_nz": "VARCHAR",
}
# The test that stands in for the foreign key from the fact, as dbt names it.
FOREIGN_KEY_TEST = "relationships_fct_plays_playlist_id__playlist_id__ref_dim_playlist_"
ROW_TEST = "assert_fct_plays_has_the_rows_of_stg_plays"
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Auckland"]


def playlists(warehouse, zone="UTC"):
    """Every row of marts.dim_playlist as a dict, by playlist_id."""
    rows = query(
        warehouse,
        "select playlist_id, playlist_name, description, owner_name, is_public, "
        "is_collaborative, image_url, epoch_us(last_fetched_at), last_fetched_at_nz "
        "from marts.dim_playlist",
        zone,
    )
    found = {}
    for row in rows:
        # A playlist that came back twice must fail, not hide behind a dict key.
        assert row[0] not in found, row[0]
        found[row[0]] = dict(zip(TYPES, row, strict=True))
    return found


# The crafted rows. Every ID, name, URL and file name below is invented.

ANSWERED = "playlist_answered"
NEVER_ANSWERED = "playlist_never_answered"
NOT_PLAYED = "playlist_not_played"
TWO_USERS = "playlist_two_users"
TWO_USERS_TIED = "playlist_two_users_tied"
TWO_USERS_TIED_OTHER_WAY = "playlist_two_users_tied_the_other_way"
ANOTHER_USERS = "playlist_answered_for_another_user"

# Each play as (user_id, played_at, track_id, the playlist it was started from or None).
CRAFTED_PLAYS = [
    # Three plays from one playlist: one row in the dimension, not three.
    (1, "2027-03-01T00:00:00.000Z", "track_a", ANSWERED),
    (1, "2027-03-01T00:05:00.000Z", "track_b", ANSWERED),
    (1, "2027-03-01T00:10:00.000Z", "track_c", ANSWERED),
    # A playlist the sync could never read: plays, and no answer.
    (1, "2027-03-01T00:15:00.000Z", "track_d", NEVER_ANSWERED),
    # Two plays that weren't started from a playlist: the first from nothing, the second
    # from an album (see context_of).
    (1, "2027-03-01T00:20:00.000Z", "track_e", None),
    (1, "2027-03-01T00:25:00.000Z", "track_f", None),
    # One playlist both users play from, and both have an answer for.
    (1, "2027-03-01T00:30:00.000Z", "track_g", TWO_USERS),
    (2, "2027-03-01T00:30:00.000Z", "track_g", TWO_USERS),
    # Only user 2 plays this one. Both users have an answer for it.
    (2, "2027-03-01T00:35:00.000Z", "track_h", TWO_USERS_TIED),
    # User 1 plays it, and the only answer was saved for user 2.
    (1, "2027-03-01T00:40:00.000Z", "track_a", ANOTHER_USERS),
    # Only user 1 plays this one. Both users have an answer for it.
    (1, "2027-03-01T00:45:00.000Z", "track_b", TWO_USERS_TIED_OTHER_WAY),
]
ALBUM_PLAY = (1, "2027-03-01T00:25:00.000Z", "track_f")
# One response file per user, fetched after all of that user's plays.
SYNC_OF = {
    1: "crafted/dt=2027-03-01/010000_user_1.json",
    2: "crafted/dt=2027-03-01/010000_user_2.json",
}
SYNC_FETCHED_AT = "2027-03-01T01:00:00Z"

# Each answer as (user_id, fetched_at, source_file, playlist_id, the answer), in the order
# the rows are written to the raw table.
CRAFTED_ANSWERS = [
    # Two answers: the older one is written last, and its file and its name sort last.
    (
        1,
        "2027-03-01T12:00:00Z",
        "crafted/dt=2027-03-01/aaa_fetched_last.json",
        ANSWERED,
        answer(ANSWERED, "Invented new name", description="Renamed once."),
    ),
    (
        1,
        "2027-03-01T10:00:00Z",
        "crafted/dt=2027-03-01/zzz_fetched_first.json",
        ANSWERED,
        answer(ANSWERED, "Zed, the invented old name"),
    ),
    # An answer for a playlist no play was started from.
    (
        1,
        "2027-03-01T11:00:00Z",
        "crafted/dt=2027-03-01/not_played.json",
        NOT_PLAYED,
        answer(NOT_PLAYED, "Invented playlist nobody played"),
    ),
    # Two users' answers for one playlist. User 2's was fetched last, so it is the one kept:
    # a model that took the lower user_id first, or the first answer, shows user 1's.
    (
        1,
        "2027-03-02T09:00:00Z",
        "crafted/dt=2027-03-02/two_users_user_1.json",
        TWO_USERS,
        answer(TWO_USERS, "Two users, as user 1 saw it"),
    ),
    (
        2,
        "2027-03-02T15:00:00Z",
        "crafted/dt=2027-03-02/two_users_user_2.json",
        TWO_USERS,
        answer(
            TWO_USERS,
            "Two users, as user 2 saw it",
            public=False,
            collaborative=True,
            images=[],
            description=None,
            owner={"display_name": "Another invented owner", "id": "another_owner"},
        ),
    ),
    # Two users' answers fetched at the same instant: the lower user_id is kept. User 2's is
    # written first and its file sorts last, so a model that took the higher user_id, the
    # first row or the later file shows user 2's. A model that took the last row or the
    # earlier file shows user 1's here, by luck: the next tied playlist catches those.
    (
        2,
        "2027-03-03T09:00:00Z",
        "crafted/dt=2027-03-03/zzz_tied_user_2.json",
        TWO_USERS_TIED,
        answer(TWO_USERS_TIED, "Tied, as user 2 saw it"),
    ),
    (
        1,
        "2027-03-03T09:00:00Z",
        "crafted/dt=2027-03-03/aaa_tied_user_1.json",
        TWO_USERS_TIED,
        answer(TWO_USERS_TIED, "Tied, as user 1 saw it"),
    ),
    # The same tie written the other way round: user 1's answer is written first and its
    # file sorts last. The lower user_id is still kept, so a model that took the last row or
    # the earlier file shows user 2's. Between the two tied playlists, no rule but "the
    # lower user_id" gets both right (see SHORTCUTS).
    (
        1,
        "2027-03-05T09:00:00Z",
        "crafted/dt=2027-03-05/zzz_tied_other_way_user_1.json",
        TWO_USERS_TIED_OTHER_WAY,
        answer(TWO_USERS_TIED_OTHER_WAY, "Tied the other way, as user 1 saw it"),
    ),
    (
        2,
        "2027-03-05T09:00:00Z",
        "crafted/dt=2027-03-05/aaa_tied_other_way_user_2.json",
        TWO_USERS_TIED_OTHER_WAY,
        answer(TWO_USERS_TIED_OTHER_WAY, "Tied the other way, as user 2 saw it"),
    ),
    (
        2,
        "2027-03-04T09:00:00Z",
        "crafted/dt=2027-03-04/another_users.json",
        ANOTHER_USERS,
        answer(ANOTHER_USERS, "Played by user 1, answered for user 2"),
    ),
]


def row(playlist_id, name, fetched_at, **changes):
    """What dim_playlist should hold for one of the answers `answer` makes."""
    expected = {
        "playlist_id": playlist_id,
        "playlist_name": name,
        "description": "",
        "owner_name": "Invented owner",
        "is_public": True,
        "is_collaborative": False,
        "image_url": f"https://images.example/{playlist_id}.jpg",
        "last_fetched_at": micros(fetched_at),
        "last_fetched_at_nz": nz_text(fetched_at),
    }
    return {**expected, **changes}


def nameless(playlist_id):
    """The row of a playlist that was played from and never answered."""
    return {name: (playlist_id if name == "playlist_id" else None) for name in TYPES}


# The rows the crafted plays and answers should give, written out by hand.
EXPECTED = {
    ANSWERED: row(
        ANSWERED, "Invented new name", "2027-03-01T12:00:00Z", description="Renamed once."
    ),
    NEVER_ANSWERED: nameless(NEVER_ANSWERED),
    TWO_USERS: row(
        TWO_USERS,
        "Two users, as user 2 saw it",
        "2027-03-02T15:00:00Z",
        is_public=False,
        is_collaborative=True,
        image_url=None,
        description=None,
        owner_name="Another invented owner",
    ),
    TWO_USERS_TIED: row(TWO_USERS_TIED, "Tied, as user 1 saw it", "2027-03-03T09:00:00Z"),
    TWO_USERS_TIED_OTHER_WAY: row(
        TWO_USERS_TIED_OTHER_WAY, "Tied the other way, as user 1 saw it", "2027-03-05T09:00:00Z"
    ),
    ANOTHER_USERS: row(
        ANOTHER_USERS, "Played by user 1, answered for user 2", "2027-03-04T09:00:00Z"
    ),
}


def context_of(user_id, played_at, track_id, playlist_id):
    if playlist_id:
        return {"type": "playlist", "uri": f"spotify:playlist:{playlist_id}"}
    if (user_id, played_at, track_id) == ALBUM_PLAY:
        return {"type": "album", "uri": "spotify:album:album_two"}
    return None


def crafted_rows():
    """The plays as (user_id, source_file, fetched_at, position, item), a response per user."""
    rows = []
    for user_id, source_file in SYNC_OF.items():
        plays = [play for play in CRAFTED_PLAYS if play[0] == user_id]
        # A response lists the newest play first.
        for position, play in enumerate(reversed(plays)):
            _, played_at, track_id, _ = play
            item = {
                "track": track_body(track_id),
                "played_at": played_at,
                "context": context_of(*play),
            }
            rows.append((user_id, source_file, SYNC_FETCHED_AT, position, item))
    return rows


def rows_or_nothing(warehouse):
    """The model's rows, or None if it is missing.

    A broken build must fail the tests that read it, each for its own reason, not stop the
    fixture: test_the_crafted_build_passes_every_test_under_each_time_zone says whether it
    passed.
    """
    try:
        return playlists(warehouse)
    except (duckdb.Error, AssertionError):
        return None


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built three times over: once under each zone in ZONES."""
    work = tmp_path_factory.mktemp("crafted-dim-playlist")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    # The crafted rows are the API's alone. The fake export the copy came with is emptied
    # too, so stg_plays holds these plays and no others: tests/test_staging_union.py has
    # the two sources together.
    con.execute("delete from raw.plays_export")
    add_plays(con, crafted_rows())
    # The copy came with the fake week's playlists. Without them, a build that fails to make
    # the table leaves none, not the fake week's.
    con.execute("drop table if exists marts.dim_playlist")
    con.close()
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
    work = tmp_path_factory.mktemp("dim-playlist-no-answers")
    warehouse = work / "no-answers.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    replace_answers(warehouse, [])
    result, target = run_dbt(work, warehouse, "no-answers")
    return {"warehouse": warehouse, "result": result, "target": target}


@pytest.fixture(scope="module")
def fake_playlists():
    """The three fake playlists, as `make fake` makes them: the default seed and days."""
    _, made = fake_api.build_week(seed=1, days=7)
    return {
        "renamed": made[fake_api.RENAMED],
        "unreadable": made[fake_api.UNREADABLE],
        "private": made[fake_api.PRIVATE],
    }


def by_name(results):
    """dbt's results by the node's own name: a generic test's ID ends in a hash."""
    return {uid.split(".")[2]: status for uid, status in results.items()}


def played_from(warehouse):
    """The playlist IDs in stg_plays, each once."""
    rows = query(
        warehouse,
        "select distinct playlist_id from staging.stg_plays where playlist_id is not null",
    )
    return sorted(playlist_id for (playlist_id,) in rows)


# AC5: one row for each playlist ID in stg_plays, with the details of its last answer.


def test_the_fake_week_has_one_row_for_each_playlist_played_from(built, fake_playlists):
    assert built["result"].returncode == 0, built["result"].stdout
    rows = playlists(built["warehouse"])
    assert sorted(rows) == played_from(built["warehouse"])
    assert sorted(rows) == sorted(playlist["id"] for playlist in fake_playlists.values())
    # Three playlists played from, and two of them answered.
    assert len(rows) == 3
    assert len(staged(built["warehouse"])) == 2


def test_the_fake_playlist_that_never_got_an_answer_has_a_row_with_no_name(built, fake_playlists):
    unreadable = fake_playlists["unreadable"]["id"]

    found = playlists(built["warehouse"])[unreadable]

    assert found == nameless(unreadable)
    assert found["playlist_name"] is None
    assert found["last_fetched_at"] is None
    # stg_playlists has no row for it: the dimension's row came from the plays.
    assert (1, unreadable) not in staged(built["warehouse"])


def test_the_fake_renamed_playlist_shows_its_new_name(built, fake_playlists):
    before = fake_playlists["renamed"]

    found = playlists(built["warehouse"])[before["id"]]

    assert found["playlist_name"] == fake_api.renamed(before)["name"] == "Fake Playlist 01, renamed"
    assert found["playlist_name"] != before["name"]
    assert found["description"] == "Renamed part-way through the week."


def test_every_answered_fake_playlist_has_the_details_stg_playlists_holds(built, fake_playlists):
    rows = playlists(built["warehouse"])
    answers = staged(built["warehouse"])
    assert len(answers) == 2
    for (user_id, playlist_id), kept in answers.items():
        assert user_id == 1
        # The same values, without the two columns the dimension leaves out.
        assert rows[playlist_id] == {name: kept[name] for name in TYPES}
    private = rows[fake_playlists["private"]["id"]]
    assert private["is_public"] is False
    assert private["image_url"] is None
    assert private["description"] is None


def test_each_crafted_playlist_has_the_row_written_out_by_hand(crafted):
    assert crafted["rows"] == EXPECTED
    assert sorted(crafted["rows"]) == played_from(crafted["warehouse"])
    # Six playlists in eleven plays, two of which had no playlist.
    assert len(CRAFTED_PLAYS) == 11
    assert len(crafted["rows"]) == 6


def test_a_playlist_played_three_times_has_one_row(crafted):
    plays = query(
        crafted["warehouse"],
        f"select count(*) from staging.stg_plays where playlist_id = '{ANSWERED}'",
    )
    assert plays == [(3,)]
    count = query(
        crafted["warehouse"],
        f"select count(*) from marts.dim_playlist where playlist_id = '{ANSWERED}'",
    )
    assert count == [(1,)]
    assert crafted["rows"][ANSWERED]["playlist_name"] == "Invented new name"


def test_a_crafted_playlist_with_plays_and_no_answer_has_a_row_of_nulls(crafted):
    assert NEVER_ANSWERED not in {a[3] for a in CRAFTED_ANSWERS}
    assert crafted["rows"][NEVER_ANSWERED] == nameless(NEVER_ANSWERED)


def test_a_playlist_with_an_answer_and_no_play_has_no_row(crafted):
    # The answer is there, in the raw table and in staging: the dimension leaves it out,
    # because nothing was played from it.
    assert (1, NOT_PLAYED) in staged(crafted["warehouse"])
    assert NOT_PLAYED not in played_from(crafted["warehouse"])

    assert NOT_PLAYED not in crafted["rows"]


def test_two_users_answers_for_one_playlist_give_one_row_from_the_answer_fetched_last(crafted):
    answers = staged(crafted["warehouse"])
    # Two rows in staging, one per user, and user 2's is the newer.
    assert answers[(1, TWO_USERS)]["last_fetched_at"] < answers[(2, TWO_USERS)]["last_fetched_at"]

    found = crafted["rows"][TWO_USERS]

    assert found["playlist_name"] == "Two users, as user 2 saw it"
    assert found["last_fetched_at"] == micros("2027-03-02T15:00:00Z")
    assert found == {name: answers[(2, TWO_USERS)][name] for name in TYPES}
    count = query(
        crafted["warehouse"],
        f"select count(*) from marts.dim_playlist where playlist_id = '{TWO_USERS}'",
    )
    assert count == [(1,)]


# Other rules a model could break a tie by, each as a function of a tied playlist's two
# answers in the order they were written. Each gives the user whose answer it would keep.
SHORTCUTS = {
    "the first row written": lambda written: written[0][0],
    "the last row written": lambda written: written[-1][0],
    "the later source_file": lambda written: max(written, key=lambda a: a[2])[0],
    "the earlier source_file": lambda written: min(written, key=lambda a: a[2])[0],
    "the higher user_id": lambda written: max(a[0] for a in written),
}
TIED_NAMES = {
    TWO_USERS_TIED: "Tied, as user 1 saw it",
    TWO_USERS_TIED_OTHER_WAY: "Tied the other way, as user 1 saw it",
}


def test_the_two_tied_playlists_are_written_so_that_no_other_rule_gets_both_right():
    written = {
        playlist_id: [a for a in CRAFTED_ANSWERS if a[3] == playlist_id]
        for playlist_id in TIED_NAMES
    }
    for playlist_id, answers in written.items():
        # One answer per user, fetched at the same instant, each with a name of its own.
        assert sorted(a[0] for a in answers) == [1, 2], playlist_id
        assert len({a[1] for a in answers}) == 1, playlist_id
        assert len({a[4]["name"] for a in answers}) == 2, playlist_id
    # One is written with user 2 first and the other with user 1 first.
    assert [a[0] for a in written[TWO_USERS_TIED]] == [2, 1]
    assert [a[0] for a in written[TWO_USERS_TIED_OTHER_WAY]] == [1, 2]

    # The rule is the lower user_id, which is user 1 for both. Every other rule keeps user
    # 2's answer for at least one of them, so it can't pass by luck.
    for rule, pick in SHORTCUTS.items():
        picked = [pick(answers) for answers in written.values()]
        assert 2 in picked, rule


def test_two_users_answers_fetched_at_the_same_instant_give_the_lower_user_ids(crafted):
    answers = staged(crafted["warehouse"])

    for playlist_id, name in TIED_NAMES.items():
        assert (
            answers[(1, playlist_id)]["last_fetched_at"]
            == answers[(2, playlist_id)]["last_fetched_at"]
        )
        # The two answers differ, so the row says whose it is.
        assert answers[(1, playlist_id)]["playlist_name"] == name
        assert answers[(2, playlist_id)]["playlist_name"] == name.replace("user 1", "user 2")

        # In every build, not only the first: with nothing to break the tie, the answer
        # DuckDB keeps can change from one build to the next.
        for zone, build in crafted["builds"].items():
            found = build["rows"][playlist_id]

            assert found["playlist_name"] == name, (playlist_id, zone)
            assert found == {column: answers[(1, playlist_id)][column] for column in TYPES}


def test_a_playlist_one_user_plays_shows_the_answer_saved_for_another(crafted):
    # The table has no user_id: a playlist's details are the same whoever plays from it.
    players = query(
        crafted["warehouse"],
        f"select distinct user_id from staging.stg_plays where playlist_id = '{ANOTHER_USERS}'",
    )
    assert players == [(1,)]
    assert [key for key in staged(crafted["warehouse"]) if key[1] == ANOTHER_USERS] == [
        (2, ANOTHER_USERS)
    ]

    assert crafted["rows"][ANOTHER_USERS]["playlist_name"] == (
        "Played by user 1, answered for user 2"
    )


def test_with_no_answers_at_all_every_playlist_played_from_has_a_row_of_nulls(
    no_answers, fake_playlists
):
    assert no_answers["result"].returncode == 0, no_answers["result"].stdout
    assert not_passed(no_answers["target"]) == {}
    assert staged(no_answers["warehouse"]) == {}
    rows = playlists(no_answers["warehouse"])
    assert rows == {
        playlist["id"]: nameless(playlist["id"]) for playlist in fake_playlists.values()
    }
    assert len(rows) == 3


def test_with_no_plays_from_a_playlist_the_table_is_empty_and_the_build_passes(built, tmp_path):
    warehouse = tmp_path / "no-playlist-plays.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api where item -> 'context' ->> 'type' = 'playlist'")
    con.close()

    result, target = run_dbt(tmp_path, warehouse, "no-playlist-plays")

    assert result.returncode == 0, result.stdout
    assert not_passed(target) == {}
    assert query(warehouse, "select count(*) from staging.stg_plays")[0][0] > 10
    # The answers are still there, and none of them is a playlist a play points at.
    assert len(staged(warehouse)) == 2
    assert playlists(warehouse) == {}
    described = query(warehouse, "describe marts.dim_playlist")
    assert {r[0]: r[1] for r in described} == TYPES


def test_the_same_rows_come_out_of_every_build(crafted):
    # Three builds of the same raw rows, each under another session time zone.
    for zone in ZONES:
        assert crafted["builds"][zone]["rows"] == EXPECTED, zone


@pytest.mark.parametrize("zone", ZONES)
def test_the_table_reads_the_same_under_any_session_time_zone(crafted, zone):
    assert playlists(crafted["warehouse"], zone) == EXPECTED


def test_the_table_has_exactly_its_nine_columns_and_no_user_id_or_snapshot_id(built, crafted):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        described = query(warehouse, "describe marts.dim_playlist")
        assert [r[0] for r in described] == list(TYPES)
        assert {r[0]: r[1] for r in described} == TYPES
    # Eight until the Data health page needed the last fetch as New Zealand text (ADR
    # 0037). The rows and the key are as they were: one more column on each row.
    assert list(TYPES) == [
        "playlist_id",
        "playlist_name",
        "description",
        "owner_name",
        "is_public",
        "is_collaborative",
        "image_url",
        "last_fetched_at",
        "last_fetched_at_nz",
    ]
    # A playlist is the same playlist whoever plays from it (ADR 0025), and the latest answer
    # overwrites the details, so there is no version to keep (ADR 0010).
    for left_out in ("user_id", "snapshot_id", "valid_from", "valid_to"):
        assert left_out not in TYPES


def model_sql():
    return split_sql((TRANSFORM / "models" / "marts" / f"{MODEL}.sql").read_text())


def test_the_model_takes_its_rows_from_the_plays_and_left_joins_the_answers():
    code, comments = model_sql()
    assert "select distinct playlist_id from plays where playlist_id is not null" in code
    assert code.count(" join ") == code.count(" left join ") == 1
    # One answer per playlist before the join: the newest, then the lower user_id. The
    # crafted tie shows it, and the SQL is read too, since a tie can come out right by chance.
    windows = [window.strip() for window in re.findall(r"over\(([^)]*)\)", code)]
    assert windows == ["partition by playlist_id order by last_fetched_at desc, user_id"]
    # The comments say what the owner is new to.
    for said in ("type 1", "ADR 0010", "ADR 0025", "left join"):
        assert said in comments, said


# AC6: the tests on the model and the foreign key from the fact, as the manifest shows them.


def attached_tests(target, model_id):
    return [
        node
        for node in manifest(target)["nodes"].values()
        if node["resource_type"] == "test" and node.get("attached_node") == model_id
    ]


def test_playlist_id_has_unique_and_not_null_and_the_model_has_no_other_test(built, crafted):
    attached = attached_tests(built["target"], MODEL_ID)
    assert sorted(
        (node["test_metadata"]["name"], node["test_metadata"]["kwargs"]["column_name"])
        for node in attached
    ) == [("not_null", "playlist_id"), ("unique", "playlist_id")]
    for node in attached:
        assert node["column_name"] == "playlist_id"
        assert node["test_metadata"].get("namespace") is None
        assert node["config"]["severity"].lower() == "error"
        assert not node["config"]["store_failures"]
        for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
            assert statuses(target)[node["unique_id"]] == "pass", node["unique_id"]


def foreign_key_test(target):
    (test,) = [
        node
        for node in attached_tests(target, FACT_ID)
        if node["test_metadata"]["name"] == "relationships" and node["column_name"] == "playlist_id"
    ]
    return test


def test_a_relationships_test_runs_from_fct_plays_playlist_id_to_dim_playlist(
    built, crafted, no_answers
):
    test = foreign_key_test(built["target"])
    assert test["name"] == FOREIGN_KEY_TEST
    assert test["test_metadata"]["kwargs"]["to"] == "ref('dim_playlist')"
    assert test["test_metadata"]["kwargs"]["field"] == "playlist_id"
    assert test["test_metadata"].get("namespace") is None
    assert sorted(test["depends_on"]["nodes"]) == [MODEL_ID, FACT_ID]
    assert test["config"]["severity"].lower() == "error"
    targets = [built["target"], no_answers["target"]]
    targets += [build["target"] for build in crafted["builds"].values()]
    for target in targets:
        assert statuses(target)[test["unique_id"]] == "pass"


def test_a_play_with_no_playlist_passes_the_relationships_test(built, crafted):
    # `relationships` skips nulls, and most plays have one here: the test passed on both
    # warehouses with those plays in the fact.
    for warehouse, target in (
        (built["warehouse"], built["target"]),
        (crafted["warehouse"], crafted["builds"]["UTC"]["target"]),
    ):
        without, with_one = query(
            warehouse,
            "select count(*) filter (where playlist_id is null), "
            "count(*) filter (where playlist_id is not null) from marts.fct_plays",
        )[0]
        assert without > 0 and with_one > 0
        assert by_name(statuses(target))[FOREIGN_KEY_TEST] == "pass"
    # The crafted warehouse has one play with no context and one from an album.
    contexts = query(
        crafted["warehouse"],
        "select context_type from marts.fct_plays where playlist_id is null order by all",
    )
    assert contexts == [("album",), (None,)]
    # And no row of the dimension stands for "no playlist".
    assert query(
        crafted["warehouse"], "select count(*) from marts.dim_playlist where playlist_id is null"
    ) == [(0,)]


def damaged_dimension(crafted, folder, name, statement):
    """A copy of the built crafted warehouse with one statement run on it, and the one test."""
    warehouse = folder / f"{name}.duckdb"
    shutil.copy(crafted["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute(statement)
    con.close()
    return run_dbt_test(folder, warehouse, name, FOREIGN_KEY_TEST)


def test_the_relationships_test_passes_when_run_alone_on_the_untouched_warehouse(crafted, tmp_path):
    # The same run as the one below, with nothing changed: so what fails that is the change.
    result, target = damaged_dimension(crafted, tmp_path, "untouched", "select 1")

    assert result.returncode == 0, result.stdout
    assert by_name(statuses(target)) == {FOREIGN_KEY_TEST: "pass"}


def test_a_playlist_id_on_the_fact_that_the_dimension_lacks_fails_the_relationships_test(
    crafted, tmp_path
):
    # A build can't make this: the dimension's rows come from the same plays as the fact's.
    # So the row is taken out by hand, which is what a dimension built from the answers
    # would do to a playlist that never got one.
    result, target = damaged_dimension(
        crafted,
        tmp_path,
        "orphan",
        f"delete from marts.dim_playlist where playlist_id = '{NEVER_ANSWERED}'",
    )

    assert result.returncode != 0
    assert failed_tests(target) == [FOREIGN_KEY_TEST]
    # One play points at the missing row.
    assert f"FAIL 1 {FOREIGN_KEY_TEST}" in result.stdout


def test_fct_plays_still_has_exactly_the_rows_of_stg_plays(built, crafted):
    # Nothing joins the dimension into the fact: fct_plays doesn't read dim_playlist, and it
    # has one row for each play, with the play's own playlist_id. It reads stg_tracks since
    # the lookups were read, for the album of a play only the export has (ADR 0033), and
    # still no playlist.
    fact = manifest(built["target"])["nodes"][FACT_ID]
    assert sorted(fact["depends_on"]["nodes"]) == [
        "model.backtrack.int_sessions",
        "model.backtrack.stg_plays",
        "model.backtrack.stg_tracks",
    ]
    columns = "user_id, epoch_us(played_at), track_id, playlist_id"
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        in_fact = query(warehouse, f"select {columns} from marts.fct_plays order by all")
        in_staging = query(warehouse, f"select {columns} from staging.stg_plays order by all")
        assert in_fact == in_staging
        assert len(in_fact) >= len(CRAFTED_PLAYS)
    assert len(query(crafted["warehouse"], "select 1 from marts.fct_plays")) == len(CRAFTED_PLAYS)
    for target in (built["target"], *(b["target"] for b in crafted["builds"].values())):
        assert by_name(statuses(target))[ROW_TEST] == "pass"


# AC10: a table in `marts`, read from the two staging models.


def test_dim_playlist_is_a_table_in_the_marts_schema(built):
    found = query(
        built["warehouse"],
        "select table_schema, table_name, table_type from information_schema.tables "
        f"where table_name = '{MODEL}'",
    )
    assert found == [("marts", MODEL, "BASE TABLE")]
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["config"]["materialized"] == "table"
    assert node["schema"] == "marts"
    assert node["original_file_path"] == "models/marts/dim_playlist.sql"
    assert statuses(built["target"])[MODEL_ID] == "success"


def test_the_model_reads_stg_plays_and_stg_playlists_with_ref_and_no_raw_table(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert sorted(node["depends_on"]["nodes"]) == [
        "model.backtrack.stg_playlists",
        "model.backtrack.stg_plays",
    ]
    assert node["sources"] == []


# AC11: the model and every column is described, and the description states the grain.


def test_the_model_and_every_column_has_a_description(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    assert node["description"].strip()
    # Every column the table has is documented, in the table's own order, and no other.
    assert list(node["columns"]) == list(TYPES)
    for name, column in node["columns"].items():
        assert column["description"].strip(), name
    assert node["patch_path"] == "backtrack://models/marts/_marts.yml"


def test_the_models_description_states_its_grain_and_where_rows_and_details_come_from(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]
    said = " ".join(node["description"].split())
    assert said.startswith("Grain: one row per playlist played from."), said
    for part in (
        "`playlist_id`",
        "`stg_plays`",
        "`stg_playlists`",
        "never got an answer",
        "overwrites",
        "no `user_id`",
    ):
        assert part in said, part
    columns = node["columns"]
    description = " ".join(columns["description"]["description"].split())
    assert "an empty string stays empty and a null stays null" in description
    name = " ".join(columns["playlist_name"]["description"].split())
    assert "Null" in name
    fact = manifest(built["target"])["nodes"][FACT_ID]["columns"]["playlist_id"]
    assert "`dim_playlist`" in " ".join(fact["description"].split())


def test_the_marts_yml_says_what_it_holds():
    marts = (TRANSFORM / "models" / "marts" / "_marts.yml").read_text()
    header = marts.partition("version: 2")[0]
    assert MODEL in header
    assert "So far these are eight" not in header


# AC12: nothing reads the clock or the session's time zone, and the builds pass.


def test_the_model_reads_no_clock_and_turns_no_instant_into_a_day_or_text():
    code, _ = model_sql()
    for clock in CLOCKS:
        assert clock not in code, clock
    # The New Zealand text of the last fetch is carried from stg_playlists as it is: this
    # model calls no macro and names no zone.
    for conversion in ("time zone", "timezone", "strftime", "::", "cast(", "nz_text"):
        assert conversion not in code, conversion
    assert "latest_answers.last_fetched_at_nz from played_from" in code


def test_last_fetched_at_nz_is_the_text_stg_playlists_holds_and_null_with_no_answer(
    built, crafted
):
    for warehouse in (built["warehouse"], crafted["warehouse"]):
        rows = playlists(warehouse)
        texts = {found["last_fetched_at_nz"] for found in staged(warehouse).values()}
        answered = [found for found in rows.values() if found["last_fetched_at"] is not None]
        assert answered
        for found in rows.values():
            if found["last_fetched_at"] is None:
                assert found["last_fetched_at_nz"] is None
            else:
                assert found["last_fetched_at_nz"] in texts
                moment = EPOCH + timedelta(microseconds=found["last_fetched_at"])
                assert found["last_fetched_at_nz"] == nz_text(moment)


def test_the_crafted_build_passes_every_test_under_each_time_zone(crafted):
    for zone, build in crafted["builds"].items():
        assert build["result"].returncode == 0, build["result"].stdout
        assert not_passed(build["target"]) == {}, zone
        assert statuses(build["target"])[MODEL_ID] == "success", zone
        assert "WARN=0" in build["result"].stdout, zone
        assert "WARNING" not in build["result"].stdout, zone


def test_the_build_leaves_the_raw_tables_rows_unchanged(crafted):
    assert set(crafted["raw_before"]) == RAW_TABLES
    assert crafted["raw_before"]["plays_api"][1] == len(CRAFTED_PLAYS)
    assert crafted["raw_before"]["playlists_api"][1] == len(CRAFTED_ANSWERS)
    assert raw_snapshot(crafted["warehouse"]) == crafted["raw_before"]
