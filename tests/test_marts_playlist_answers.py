"""Whether playlist answers have kept up: `mart_playlist_answers`, a table in schema `marts`
with one row per user.

The sync asks for the details of every playlist a run's plays were started from. So a
playlist a user has an answer for should have one at least as new as that user's last play
from it. The model compares the two instants and hands the dashboard's Data health page the
verdict, the answer's time as New Zealand text and the play's New Zealand day and hour.

Two warehouses are read here, both in temp folders and neither with a real play or playlist:

- the fake week (`built`, from conftest.py): one user, whose answered playlists have kept up.
- a crafted one (`crafted`): a copy of the fake warehouse whose plays and answers are
  replaced with invented ones, one case per user, built under three session time zones.
  What each user's row should be is written out by hand.
"""

import shutil
from datetime import date

import duckdb
import pytest
from dbt_runs import TRANSFORM, manifest, not_passed, run_dbt, statuses
from test_marts_sessions import add_plays, micros, query, track_body
from test_staging_playlists import answer, nz_text, replace_answers

MODEL = "mart_playlist_answers"
MODEL_ID = f"model.backtrack.{MODEL}"
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Auckland"]
COLUMNS = [
    "user_id",
    "answered_playlists",
    "behind_playlists",
    "is_behind",
    "last_answer_at",
    "last_answer_at_nz",
    "last_play_at",
    "last_play_date_nz",
    "last_play_hour_nz",
]
SELECT = (
    "select user_id, answered_playlists, behind_playlists, is_behind, "
    "epoch_us(last_answer_at), last_answer_at_nz, epoch_us(last_play_at), "
    f"last_play_date_nz, last_play_hour_nz from marts.{MODEL} order by user_id"
)


def answers_rows(warehouse, zone="UTC"):
    """Every row of the mart as a dict, by user_id, with each instant as microseconds."""
    found = {}
    for row in query(warehouse, SELECT, zone):
        assert row[0] not in found, row[0]
        found[row[0]] = dict(zip(COLUMNS, row, strict=True))
    return found


# The crafted rows. Every ID and name below is invented. Each user is one case.
#
# The last play of users 1, 2 and 3 is at the same instant, 11:30:00 UTC on 1 March 2027,
# which is 00:30 on 2 March in New Zealand: the day after, in the day's first hour.
LAST_PLAY = "2027-03-01T11:30:00.000Z"
AFTER, BEFORE, SAME, UNANSWERED, MIXED, NO_PLAYLIST, ANSWER_ONLY = 1, 2, 3, 4, 5, 6, 7
# Two plays from one playlist ten minutes apart, in one clock hour of an ordinary evening,
# and the answer between them: behind.
ONE_HOUR = 8
# Each of the next four has the change of a clock between two of its moments. New Zealand's
# clocks go back at 14:00 UTC on 3 April 2027, from 03:00 to 02:00, and forward at 14:00
# UTC on 25 September, from 02:00 to 03:00. So when they go back, 13:50 UTC reads 02:50 and
# 14:10 UTC, twenty minutes later, reads 02:10: by the clock on the wall the later moment is
# the earlier one.
BACK_BEHIND, BACK_KEPT_UP, BACK_TWO_PLAYS, FORWARD_BEHIND, FORWARD_KEPT_UP = 9, 10, 11, 12, 13
# Two judged playlists. The older answer's New Zealand text sorts after the newer one's.
TEXT_ORDER = 14

# Each play as (user_id, played_at, track_id, the playlist it was started from or None).
CRAFTED_PLAYS = [
    # An answer one second after the last play: kept up. An earlier play is older than it.
    (AFTER, "2027-03-01T09:00:00.000Z", "track_a", "after"),
    (AFTER, LAST_PLAY, "track_b", "after"),
    # An answer one second before the last play: behind, though it is newer than the play
    # before that one.
    (BEFORE, "2027-03-01T09:00:00.000Z", "track_a", "before"),
    (BEFORE, LAST_PLAY, "track_b", "before"),
    # An answer at the very instant of the last play: kept up.
    (SAME, LAST_PLAY, "track_c", "same"),
    # Plays from a playlist that never got an answer, and one from no playlist: none judged.
    (UNANSWERED, "2027-03-01T10:00:00.000Z", "track_d", "never_answered"),
    (UNANSWERED, "2027-03-01T10:05:00.000Z", "track_e", None),
    # Three playlists with an answer of this user's own. One is behind, two have kept up.
    # A fourth is answered only for another user, so it is not this user's to judge, and
    # the newest play of all is from it.
    (MIXED, "2027-03-02T20:00:00.000Z", "track_a", "mixed_behind"),
    (MIXED, "2027-03-03T22:15:00.000Z", "track_b", "mixed_behind"),
    (MIXED, "2027-03-02T21:00:00.000Z", "track_c", "mixed_kept_up"),
    (MIXED, "2027-03-01T00:00:00.000Z", "track_d", "mixed_old"),
    (MIXED, "2027-03-04T01:00:00.000Z", "track_e", "after"),
    (MIXED, "2027-03-04T02:00:00.000Z", "track_f", "never_answered"),
    (ONE_HOUR, "2027-03-02T07:20:00.000Z", "track_a", "one_hour"),
    (ONE_HOUR, "2027-03-02T07:30:00.000Z", "track_b", "one_hour"),
    # The clocks go back between the answer and the play, either way round.
    (BACK_BEHIND, "2027-04-03T14:10:00.000Z", "track_a", "back_behind"),
    (BACK_KEPT_UP, "2027-04-03T13:50:00.000Z", "track_a", "back_kept_up"),
    # And between two plays, with the answer after the first: by the clock on the wall the
    # first is the later one.
    (BACK_TWO_PLAYS, "2027-04-03T13:50:00.000Z", "track_a", "back_two_plays"),
    (BACK_TWO_PLAYS, "2027-04-03T14:10:00.000Z", "track_b", "back_two_plays"),
    # The clocks go forward between the answer and the play, either way round.
    (FORWARD_BEHIND, "2027-09-25T14:10:00.000Z", "track_a", "forward_behind"),
    (FORWARD_KEPT_UP, "2027-09-25T13:50:00.000Z", "track_a", "forward_kept_up"),
    (TEXT_ORDER, "2027-02-08T11:00:00.000Z", "track_a", "text_older"),
    (TEXT_ORDER, "2027-03-03T11:00:00.000Z", "track_b", "text_newer"),
    # A user who never played from a playlist at all.
    (NO_PLAYLIST, "2027-03-01T10:00:00.000Z", "track_g", None),
]
# One response file per user, fetched after all of the plays.
SYNC_FETCHED_AT = "2027-09-27T00:00:00Z"


def _answer(user_id, fetched_at, playlist_id):
    name = f"crafted/dt=2027-03-01/{user_id}_{playlist_id}_{micros(fetched_at)}.json"
    return (user_id, fetched_at, name, playlist_id, answer(playlist_id, f"Invented {playlist_id}"))


# Each answer as (user_id, fetched_at, source_file, playlist_id, the answer).
CRAFTED_ANSWERS = [
    _answer(AFTER, "2027-03-01T11:30:01Z", "after"),
    _answer(BEFORE, "2027-03-01T11:29:59Z", "before"),
    _answer(SAME, "2027-03-01T11:30:00Z", "same"),
    # Behind: saved after the first play from it and before the last.
    _answer(MIXED, "2027-03-02T20:30:00Z", "mixed_behind"),
    # Kept up, with two answers: the one fetched last counts, and it is the newest of all.
    _answer(MIXED, "2027-03-02T20:59:00Z", "mixed_kept_up"),
    _answer(MIXED, "2027-03-03T23:00:00Z", "mixed_kept_up"),
    _answer(MIXED, "2027-03-01T00:00:30Z", "mixed_old"),
    _answer(ONE_HOUR, "2027-03-02T07:25:00Z", "one_hour"),
    _answer(BACK_BEHIND, "2027-04-03T13:50:00Z", "back_behind"),
    _answer(BACK_KEPT_UP, "2027-04-03T14:10:00Z", "back_kept_up"),
    _answer(BACK_TWO_PLAYS, "2027-04-03T13:55:00Z", "back_two_plays"),
    _answer(FORWARD_BEHIND, "2027-09-25T13:50:00Z", "forward_behind"),
    _answer(FORWARD_KEPT_UP, "2027-09-25T14:10:00Z", "forward_kept_up"),
    _answer(TEXT_ORDER, "2027-02-08T12:00:00Z", "text_older"),
    _answer(TEXT_ORDER, "2027-03-03T12:00:00Z", "text_newer"),
    # An answer and no play: this user has no row at all.
    _answer(ANSWER_ONLY, "2027-03-01T12:00:00Z", "after"),
]


def row(user_id, answered, behind, answer_at=None, play_at=None, day=None, hour=None):
    return {
        "user_id": user_id,
        "answered_playlists": answered,
        "behind_playlists": behind,
        "is_behind": None if answered == 0 else behind > 0,
        "last_answer_at": micros(answer_at) if answer_at else None,
        "last_answer_at_nz": nz_text(answer_at) if answer_at else None,
        "last_play_at": micros(play_at) if play_at else None,
        "last_play_date_nz": day,
        "last_play_hour_nz": hour,
    }


# What each user's row should be, written out by hand. New Zealand is 13 hours ahead of
# UTC on these days.
EXPECTED = {
    AFTER: row(AFTER, 1, 0, "2027-03-01T11:30:01Z", LAST_PLAY, date(2027, 3, 2), 0),
    BEFORE: row(BEFORE, 1, 1, "2027-03-01T11:29:59Z", LAST_PLAY, date(2027, 3, 2), 0),
    SAME: row(SAME, 1, 0, "2027-03-01T11:30:00Z", LAST_PLAY, date(2027, 3, 2), 0),
    UNANSWERED: row(UNANSWERED, 0, 0),
    # The newest answer is mixed_kept_up's second one. The newest play from a judged
    # playlist is mixed_behind's, at 22:15 UTC on the 3rd: 11:15 on the 4th in New Zealand.
    MIXED: row(
        MIXED,
        3,
        1,
        "2027-03-03T23:00:00Z",
        "2027-03-03T22:15:00.000Z",
        date(2027, 3, 4),
        11,
    ),
    NO_PLAYLIST: row(NO_PLAYLIST, 0, 0),
    # The later of the two plays is the last, 20:30 on 2 March in New Zealand.
    ONE_HOUR: row(
        ONE_HOUR,
        1,
        1,
        "2027-03-02T07:25:00Z",
        "2027-03-02T07:30:00.000Z",
        date(2027, 3, 2),
        20,
    ),
    # 02:50 on 4 April, before the clocks go back, and 02:10 after it.
    BACK_BEHIND: row(
        BACK_BEHIND,
        1,
        1,
        "2027-04-03T13:50:00Z",
        "2027-04-03T14:10:00.000Z",
        date(2027, 4, 4),
        2,
    ),
    BACK_KEPT_UP: row(
        BACK_KEPT_UP,
        1,
        0,
        "2027-04-03T14:10:00Z",
        "2027-04-03T13:50:00.000Z",
        date(2027, 4, 4),
        2,
    ),
    BACK_TWO_PLAYS: row(
        BACK_TWO_PLAYS,
        1,
        1,
        "2027-04-03T13:55:00Z",
        "2027-04-03T14:10:00.000Z",
        date(2027, 4, 4),
        2,
    ),
    # 01:50 on 26 September, before the clocks go forward, and 03:10 after it.
    FORWARD_BEHIND: row(
        FORWARD_BEHIND,
        1,
        1,
        "2027-09-25T13:50:00Z",
        "2027-09-25T14:10:00.000Z",
        date(2027, 9, 26),
        3,
    ),
    FORWARD_KEPT_UP: row(
        FORWARD_KEPT_UP,
        1,
        0,
        "2027-09-25T14:10:00Z",
        "2027-09-25T13:50:00.000Z",
        date(2027, 9, 26),
        1,
    ),
    TEXT_ORDER: row(
        TEXT_ORDER,
        2,
        0,
        "2027-03-03T12:00:00Z",
        "2027-03-03T11:00:00.000Z",
        date(2027, 3, 4),
        0,
    ),
}


def crafted_rows():
    """The plays as (user_id, source_file, fetched_at, position, item), a response per user."""
    rows = []
    for user_id in sorted({play[0] for play in CRAFTED_PLAYS}):
        plays = [play for play in CRAFTED_PLAYS if play[0] == user_id]
        source_file = f"crafted/dt=2027-03-05/000000_user_{user_id}.json"
        # A response lists the newest play first.
        newest_first = sorted(plays, key=lambda play: play[1], reverse=True)
        for position, (_, played_at, track_id, playlist_id) in enumerate(newest_first):
            context = None
            if playlist_id:
                context = {"type": "playlist", "uri": f"spotify:playlist:{playlist_id}"}
            item = {"track": track_body(track_id), "played_at": played_at, "context": context}
            rows.append((user_id, source_file, SYNC_FETCHED_AT, position, item))
    return rows


def rows_or_nothing(warehouse, zone):
    """The model's rows, or None if it is missing: a broken build must fail the tests that
    read it, not stop the fixture."""
    try:
        return answers_rows(warehouse, zone)
    except (duckdb.Error, AssertionError):
        return None


@pytest.fixture(scope="module")
def crafted(built, tmp_path_factory):
    """The crafted warehouse, built three times over: once under each zone in ZONES."""
    work = tmp_path_factory.mktemp("crafted-playlist-answers")
    warehouse = work / "crafted.duckdb"
    shutil.copy(built["warehouse"], warehouse)
    con = duckdb.connect(str(warehouse))
    con.execute("delete from raw.plays_api")
    # The crafted plays are the API's alone: the export's plays carry no playlist.
    con.execute("delete from raw.plays_export")
    add_plays(con, crafted_rows())
    # Without the fake week's table, a build that fails to make it leaves none.
    con.execute(f"drop table if exists marts.{MODEL}")
    con.close()
    replace_answers(warehouse, CRAFTED_ANSWERS)

    builds = {}
    for zone in ZONES:
        result, target = run_dbt(work, warehouse, zone.lower().replace("/", "-"), time_zone=zone)
        builds[zone] = {
            "result": result,
            "target": target,
            # Read back under the zone it was built in.
            "rows": rows_or_nothing(warehouse, zone),
        }
    return {"warehouse": warehouse, "builds": builds, "rows": builds["UTC"]["rows"]}


def test_the_crafted_build_passes_every_test_under_each_time_zone(crafted):
    for zone, build in crafted["builds"].items():
        assert build["result"].returncode == 0, build["result"].stdout
        assert not_passed(build["target"]) == {}, zone
        assert statuses(build["target"])[MODEL_ID] == "success", zone
        assert "WARN=0" in build["result"].stdout, zone


def test_each_crafted_user_has_the_row_written_out_by_hand(crafted):
    assert crafted["rows"] == EXPECTED


@pytest.mark.parametrize("zone", ZONES)
def test_the_rows_are_the_same_whatever_zone_the_build_ran_under(crafted, zone):
    # The instants are compared as instants, and the day, the hour and the text were made
    # in staging with the zone named. So the session's zone changes nothing.
    assert crafted["builds"][zone]["rows"] == EXPECTED


@pytest.mark.parametrize("zone", ZONES)
def test_an_answer_one_second_before_the_last_play_is_behind_and_one_after_is_not(crafted, zone):
    rows = crafted["builds"][zone]["rows"]

    # The same play, at the same instant, and three answers a second apart.
    assert {rows[user]["last_play_at"] for user in (BEFORE, SAME, AFTER)} == {micros(LAST_PLAY)}
    assert rows[BEFORE]["last_answer_at"] == micros(LAST_PLAY) - 1_000_000
    assert rows[SAME]["last_answer_at"] == micros(LAST_PLAY)
    assert rows[AFTER]["last_answer_at"] == micros(LAST_PLAY) + 1_000_000

    assert (rows[BEFORE]["behind_playlists"], rows[BEFORE]["is_behind"]) == (1, True)
    # An answer fetched at the very instant of the play has kept up.
    assert (rows[SAME]["behind_playlists"], rows[SAME]["is_behind"]) == (0, False)
    assert (rows[AFTER]["behind_playlists"], rows[AFTER]["is_behind"]) == (0, False)
    # All three are in the same New Zealand clock hour, 00:00 to 01:00 on 2 March: a rule
    # that compared by the hour would call none of them behind.
    for user in (BEFORE, SAME, AFTER):
        assert rows[user]["last_answer_at_nz"].startswith("2 March 2027, 00:")
        assert (rows[user]["last_play_date_nz"], rows[user]["last_play_hour_nz"]) == (
            date(2027, 3, 2),
            0,
        )


@pytest.mark.parametrize("zone", ZONES)
def test_two_plays_in_one_clock_hour_are_told_apart_by_the_instant(crafted, zone):
    # The answer is between them. A last play picked by its day and hour could be the
    # first of the two, and the answer would then look new enough.
    found = crafted["builds"][zone]["rows"][ONE_HOUR]

    assert found["last_play_at"] == micros("2027-03-02T07:30:00.000Z")
    assert found["is_behind"] is True


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize(
    ("user", "is_behind"),
    [
        (BACK_BEHIND, True),
        (BACK_KEPT_UP, False),
        (BACK_TWO_PLAYS, True),
        (FORWARD_BEHIND, True),
        (FORWARD_KEPT_UP, False),
    ],
)
def test_an_answer_and_a_play_either_side_of_a_clock_change_are_compared_as_instants(
    crafted, zone, user, is_behind
):
    found = crafted["builds"][zone]["rows"][user]

    assert found["is_behind"] is is_behind
    assert (found["last_answer_at"] < found["last_play_at"]) is is_behind


def test_the_clock_on_the_wall_reads_the_other_way_round_when_the_clocks_go_back(crafted):
    # What makes those cases worth having: the later moment shows the earlier time.
    assert nz_text("2027-04-03T13:50:00Z") == "4 April 2027, 02:50"
    assert nz_text("2027-04-03T14:10:00Z") == "4 April 2027, 02:10"
    assert nz_text("2027-09-25T13:50:00Z") == "26 September 2027, 01:50"
    assert nz_text("2027-09-25T14:10:00Z") == "26 September 2027, 03:10"


def test_the_newest_answers_text_is_picked_by_the_instant_and_not_by_the_text(crafted):
    # "9 February" sorts after "4 March" as text, and is the older answer.
    older, newer = nz_text("2027-02-08T12:00:00Z"), nz_text("2027-03-03T12:00:00Z")
    assert older == "9 February 2027, 01:00" and newer == "4 March 2027, 01:00"
    assert older > newer

    assert crafted["rows"][TEXT_ORDER]["last_answer_at_nz"] == newer


def test_the_last_play_from_a_playlist_is_what_the_answer_is_held_to(crafted):
    # User 2's answer is newer than their first play from the playlist, and still behind.
    first_play = micros("2027-03-01T09:00:00.000Z")
    assert first_play < crafted["rows"][BEFORE]["last_answer_at"] < micros(LAST_PLAY)
    assert crafted["rows"][BEFORE]["is_behind"] is True


def test_only_a_playlist_the_user_has_an_answer_for_is_judged(crafted):
    rows = crafted["rows"]

    # A playlist that never got an answer, and a play from no playlist: nothing is judged,
    # and the verdict and the times are null, not false.
    for user in (UNANSWERED, NO_PLAYLIST):
        assert rows[user] == row(user, 0, 0)
        assert rows[user]["is_behind"] is None
    # User 5 plays from "after", which only user 1 has an answer for, and from a playlist
    # with no answer. Neither is counted, and neither is the last play.
    assert rows[MIXED]["answered_playlists"] == 3
    newest_play = max(micros(play[1]) for play in CRAFTED_PLAYS if play[0] == MIXED)
    assert rows[MIXED]["last_play_at"] < newest_play


def test_the_newest_answer_and_the_newest_play_are_of_the_judged_playlists(crafted):
    mixed = crafted["rows"][MIXED]

    assert (mixed["answered_playlists"], mixed["behind_playlists"], mixed["is_behind"]) == (
        3,
        1,
        True,
    )
    # The text is the newest answer's own, and the day and hour are the newest play's own:
    # they belong to different playlists here.
    assert mixed["last_answer_at_nz"] == "4 March 2027, 12:00"
    assert (mixed["last_play_date_nz"], mixed["last_play_hour_nz"]) == (date(2027, 3, 4), 11)


def test_every_user_with_a_play_has_one_row_and_a_user_with_only_an_answer_has_none(crafted):
    users = query(crafted["warehouse"], "select distinct user_id from marts.fct_plays order by 1")
    assert [user for (user,) in users] == sorted(EXPECTED)
    assert sorted(crafted["rows"]) == sorted(EXPECTED)
    assert ANSWER_ONLY not in crafted["rows"]
    # That user does have an answer in staging.
    staged = query(
        crafted["warehouse"],
        f"select count(*) from staging.stg_playlists where user_id = {ANSWER_ONLY}",
    )
    assert staged == [(1,)]


def test_the_fake_weeks_answered_playlists_have_kept_up(built):
    (found,) = answers_rows(built["warehouse"]).values()

    # The fake week has one user and three playlists played from, two of them answered.
    answered = query(
        built["warehouse"],
        "select count(*) from marts.dim_playlist where last_fetched_at is not null",
    )
    assert found["user_id"] == 1
    assert [(found["answered_playlists"],)] == answered
    assert found["answered_playlists"] > 0
    assert (found["behind_playlists"], found["is_behind"]) == (0, False)
    # Its newest answer is the newest in the dimension, with the dimension's own text.
    newest = query(
        built["warehouse"],
        "select epoch_us(max(last_fetched_at)), arg_max(last_fetched_at_nz, last_fetched_at) "
        "from marts.dim_playlist",
    )
    assert [(found["last_answer_at"], found["last_answer_at_nz"])] == newest


def test_the_model_reads_the_play_fact_and_the_staged_answers_and_names_no_time_zone(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]

    assert sorted(node["depends_on"]["nodes"]) == [
        "model.backtrack.fct_plays",
        "model.backtrack.stg_playlists",
    ]
    assert node["config"]["materialized"] == "table"
    assert node["schema"] == "marts"
    sql = (TRANSFORM / "models" / "marts" / f"{MODEL}.sql").read_text(encoding="utf-8")
    code = "\n".join(line.split("--")[0] for line in sql.splitlines()).lower()
    # The comparison is of the two instants, strictly older.
    assert "answers.last_fetched_at < last_plays.last_play_at as is_behind" in code
    # Staging made the day, the hour and the text: nothing here converts a time or reads
    # the clock.
    for forbidden in ("time zone", "timezone", "strftime", "now()", "current_", "nz_text"):
        assert forbidden not in code, forbidden


def test_the_grain_is_documented_and_the_key_is_tested(built):
    node = manifest(built["target"])["nodes"][MODEL_ID]

    assert node["description"].startswith("Grain: one row per user.")
    assert list(node["columns"]) == COLUMNS
    assert all(column["description"] for column in node["columns"].values())
    results = statuses(built["target"])
    tests = {
        uid.split(".")[2]: status
        for uid, status in results.items()
        if uid.startswith("test.") and MODEL in uid
    }
    assert tests == {
        f"unique_{MODEL}_user_id": "pass",
        f"not_null_{MODEL}_user_id": "pass",
        f"not_null_{MODEL}_answered_playlists": "pass",
        f"not_null_{MODEL}_behind_playlists": "pass",
        f"accepted_values_{MODEL}_is_behind__False__True__False": "pass",
    }
