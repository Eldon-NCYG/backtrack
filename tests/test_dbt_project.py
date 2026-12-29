"""The dbt project in transform/: four raw tables declared as sources, with tests on them,
and how make runs dbt. The third, raw.plays_export, was declared when stg_plays began to
read it (ADR 0032), and the fourth, raw.tracks, when the catalogue's staging models began
to read the track lookups' answers (ADR 0033). The union's own edges are in
test_staging_union.py. The models have
their own files: test_staging.py (stg_plays), test_staging_playlists.py (stg_playlists),
test_staging_catalogue.py (tracks, albums and their artist credits),
test_marts_catalogue.py (the track, album and artist dimensions and the two bridges),
test_marts_dim_date.py (the calendar), test_marts_sessions.py (the sessions and the two
facts), test_marts_playlists.py (the playlist dimension), test_marts_monthly_top.py (the
monthly top tracks) and test_marts_first_play.py (each track's first play).

dbt runs here against a small fake warehouse built in a temp folder (fake API responses,
then `make load`'s loader), never against real settings. The project's own folder must
stay clean: dbt's target and logs go under tmp_path.
"""

import json
import re
import shutil
import subprocess

import duckdb
import pytest
from dbt_runs import (
    ROOT,
    TRANSFORM,
    duckdb_files_under,
    not_passed,
    project_copy,
    run_dbt,
    run_make,
    statuses,
    transform_listing,
)

from ingestion.api import fake_api

PLAYS_NOT_NULL = {"user_id", "fetched_at", "position", "source_file", "loaded_at"}
PLAYLISTS_NOT_NULL = {"user_id", "fetched_at", "playlist_id", "answer", "source_file", "loaded_at"}
# `ts` and `track_uri` are left out on purpose: the loader keeps a record whose time it
# can't read, and a podcast or an audiobook has no track URI.
EXPORT_NOT_NULL = {"user_id", "delivery_date", "position", "record", "source_file", "loaded_at"}
# Every column of raw.tracks: the loader fills each one for every answer.
TRACKS_NOT_NULL = {"track_id", "found", "answer", "source_file", "loaded_at"}
# Every column of raw.responses_api: the loader fills each one for every saved response.
RESPONSES_NOT_NULL = {"user_id", "fetched_at", "source_file", "plays", "loaded_at"}


# The models `dbt build` makes. The staging views: stg_plays and stg_playlists, then the
# catalogue's four, then the two the sync's runs are read with (ADR 0037).
VIEWS = [
    "stg_album_artists",
    "stg_albums",
    "stg_playlists",
    "stg_plays",
    "stg_response_plays",
    "stg_sync_runs",
    "stg_track_artists",
    "stg_tracks",
]
# The one view in `intermediate`: each play with its session.
INTERMEDIATE_VIEWS = ["int_sessions"]
# The marts' tables: the catalogue's three dimensions and two bridges, the calendar, the
# playlists played from, the two facts, the monthly top tracks, and each track's first
# play, which phase 4 added (ADR 0035). Then the sync's own three, for the Data health
# page (ADR 0037): the runs, the possible gaps, and the runs of each day.
TABLES = [
    "bridge_album_artist",
    "bridge_track_artist",
    "dim_album",
    "dim_artist",
    "dim_date",
    "dim_playlist",
    "dim_track",
    "fct_plays",
    "fct_possible_gaps",
    "fct_sessions",
    "fct_sync_runs",
    "mart_monthly_top",
    "mart_playlist_answers",
    "mart_sync_days",
    "mart_track_first_play",
]
MODELS = [*TABLES, *INTERMEDIATE_VIEWS, *VIEWS]


# The 17 tests the union added to the 95 there were (ADR 0032), by dbt's own names with
# the hash dbt puts on a long one cut off. No model was added: the union changed models
# that were already there.
UNION_TESTS = {
    # The new source, raw.plays_export: what the loader always fills, and its key.
    "source_not_null_raw_plays_export_user_id",
    "source_not_null_raw_plays_export_delivery_date",
    "source_not_null_raw_plays_export_position",
    "source_not_null_raw_plays_export_record",
    "source_not_null_raw_plays_export_source_file",
    "source_not_null_raw_plays_export_loaded_at",
    "assert_raw_plays_export_key_is_unique",
    # stg_plays: the two flags the export brings.
    "accepted_values_stg_plays_skipped__False__True__False",
    "accepted_values_stg_plays_is_stream__False__True__False",
    # stg_tracks: which source named the track. The second was named
    # accepted_values_stg_tracks_source__api__export until the lookups' answers were read
    # (ADR 0033): dbt names the test for its values, and 'lookup' is one of them now.
    "not_null_stg_tracks_source",
    "accepted_values_stg_tracks_source__api__lookup__export",
    # fct_plays: its source, the two flags, and whether the play counts.
    "not_null_fct_plays_source",
    "accepted_values_fct_plays_source__api__export",
    "accepted_values_fct_plays_skipped__False__True__False",
    "accepted_values_fct_plays_is_stream__False__True__False",
    "not_null_fct_plays_is_counted",
    "accepted_values_fct_plays_is_counted__False__True__False",
}


# The 6 tests the lookups' answers added to the 112 (ADR 0033): the fourth source,
# raw.tracks. Its key is one column, so the built-in unique and not_null on it are its key
# test, and each other column the loader always fills has a not_null. No model was added,
# and no test on one: the catalogue's models read one more table and kept their tests.
LOOKUP_TESTS = {
    "source_unique_raw_tracks_track_id",
    "source_not_null_raw_tracks_track_id",
    "source_not_null_raw_tracks_found",
    "source_not_null_raw_tracks_answer",
    "source_not_null_raw_tracks_source_file",
    "source_not_null_raw_tracks_loaded_at",
}


# The 4 tests `hour_nz` added to the 118 (phase 4): the New Zealand hour of each play, on
# stg_plays, which works it out, and on fct_plays, which carries it. Every play has one,
# and it is one of the 24 hours of a day. No model was added. dbt names an accepted_values
# test for its values, so each of those two names ends in `quote: false` and the 24 hours.
HOURS_IN_A_NAME = (
    "False__0__1__2__3__4__5__6__7__8__9__10__11__12__13__14__15__16__17__18__19__20__21__22__23"
)
HOUR_TESTS = {
    "not_null_stg_plays_hour_nz",
    f"accepted_values_stg_plays_hour_nz__{HOURS_IN_A_NAME}",
    "not_null_fct_plays_hour_nz",
    f"accepted_values_fct_plays_hour_nz__{HOURS_IN_A_NAME}",
}


# The 8 tests `mart_track_first_play` added to the 122 (phase 4, ADR 0035), with the one
# model it is: the eighteenth. Seven are written under the model in the .yml: its key as one
# expression, a not_null on each of its four columns, and a relationships test from its
# track to dim_track and from its day to dim_date. The eighth is a singular test that
# holds each row to its pair's first counted play in fct_plays.
FIRST_PLAY_TESTS = {
    "mart_track_first_play_key_is_unique",
    "not_null_mart_track_first_play_user_id",
    "not_null_mart_track_first_play_track_id",
    "not_null_mart_track_first_play_first_played_at",
    "not_null_mart_track_first_play_first_played_date_nz",
    "relationships_mart_track_first_play_track_id__track_id__ref_dim_track_",
    "relationships_mart_track_first_play_first_played_date_nz__date_day__ref_dim_date_",
    "assert_mart_track_first_play_is_the_first_counted_play",
}


# The 53 tests the sync's runs and the playlist answers added to the 130 (phase 4, ADR
# 0037), with six models: two staging views and four marts tables, the nineteenth to the
# twenty-fourth.
SYNC_TESTS = {
    # The new source, raw.responses_api: its one-column key, and what the loader always fills.
    "source_unique_raw_responses_api_source_file",
    "source_not_null_raw_responses_api_source_file",
    "source_not_null_raw_responses_api_user_id",
    "source_not_null_raw_responses_api_fetched_at",
    "source_not_null_raw_responses_api_plays",
    "source_not_null_raw_responses_api_loaded_at",
    # stg_sync_runs: its key, and every other column.
    "unique_stg_sync_runs_source_file",
    "not_null_stg_sync_runs_source_file",
    "not_null_stg_sync_runs_user_id",
    "not_null_stg_sync_runs_fetched_at",
    "not_null_stg_sync_runs_date_nz",
    "not_null_stg_sync_runs_fetched_at_nz",
    "not_null_stg_sync_runs_plays",
    "not_null_stg_sync_runs_loaded_at",
    "not_null_stg_sync_runs_loaded_at_nz",
    "not_null_stg_sync_runs_loaded_date_nz",
    # stg_response_plays: its two-column key, and what raw.plays_api always fills.
    "stg_response_plays_key_is_unique",
    "not_null_stg_response_plays_source_file",
    "not_null_stg_response_plays_position",
    "not_null_stg_response_plays_user_id",
    "not_null_stg_response_plays_fetched_at",
    # fct_sync_runs: the same tests as the staging model it stores.
    "unique_fct_sync_runs_source_file",
    "not_null_fct_sync_runs_source_file",
    "not_null_fct_sync_runs_user_id",
    "not_null_fct_sync_runs_fetched_at",
    "not_null_fct_sync_runs_date_nz",
    "not_null_fct_sync_runs_fetched_at_nz",
    "not_null_fct_sync_runs_plays",
    "not_null_fct_sync_runs_loaded_at",
    "not_null_fct_sync_runs_loaded_at_nz",
    "not_null_fct_sync_runs_loaded_date_nz",
    # fct_possible_gaps: its key, which is a run in fct_sync_runs, and every other column.
    "unique_fct_possible_gaps_source_file",
    "not_null_fct_possible_gaps_source_file",
    "relationships_fct_possible_gaps_source_file__source_file__ref_fct_sync_runs_",
    "not_null_fct_possible_gaps_user_id",
    "not_null_fct_possible_gaps_previous_fetched_at",
    "not_null_fct_possible_gaps_previous_fetched_at_nz",
    "not_null_fct_possible_gaps_found_at",
    "not_null_fct_possible_gaps_found_at_nz",
    "not_null_fct_possible_gaps_plays",
    "not_null_fct_possible_gaps_is_filled_by_export",
    "accepted_values_fct_possible_gaps_is_filled_by_export__False__True__False",
    # mart_sync_days: its two-column key, its count and its verdict.
    "mart_sync_days_key_is_unique",
    "not_null_mart_sync_days_user_id",
    "not_null_mart_sync_days_date_day",
    "not_null_mart_sync_days_runs",
    "accepted_values_mart_sync_days_is_short__False__True__False",
    # stg_playlists: the New Zealand text of the last answer's fetch.
    "not_null_stg_playlists_last_fetched_at_nz",
    # mart_playlist_answers: its key, its two counts and its verdict.
    "unique_mart_playlist_answers_user_id",
    "not_null_mart_playlist_answers_user_id",
    "not_null_mart_playlist_answers_answered_playlists",
    "not_null_mart_playlist_answers_behind_playlists",
    "accepted_values_mart_playlist_answers_is_behind__False__True__False",
}


def test_clean_build_passes_all_one_hundred_and_eighty_three_tests_and_builds_the_24_models(
    built,
):
    # 95 tests and PASS=112 until the union, which added 17 tests and no model: 112 tests
    # and PASS=129. The lookups' answers added 6 more tests and no model: 118 tests and
    # PASS=135. `hour_nz` added 4 more tests and no model: 122 tests and PASS=139.
    # `mart_track_first_play` added 8 more tests and one model, the eighteenth: 130 tests
    # and PASS=148. The sync's runs and the playlist answers added 53 more tests and six
    # models: 183 tests and PASS=207 now. The five lots are named above, and the five tests
    # after this one find them.
    assert built["result"].returncode == 0, built["result"].stdout
    found = statuses(built["target"])
    assert len(found) == 207
    assert len(MODELS) == 24
    # dbt reports a test that passes as `pass` and a model it built as `success`.
    models = {uid: status for uid, status in found.items() if uid.startswith("model.")}
    assert models == {f"model.backtrack.{name}": "success" for name in MODELS}
    tests = [status for uid, status in found.items() if uid.startswith("test.")]
    assert tests == ["pass"] * 183
    # What dbt prints last says the same: 183 tests and 24 models, and nothing else.
    finished = "Finished running 15 table models, 183 data tests, 9 view models"
    assert finished in built["result"].stdout
    assert "PASS=207 WARN=0 ERROR=0 SKIP=0" in built["result"].stdout


def test_the_union_added_exactly_these_seventeen_tests_and_each_one_passes(built):
    found = statuses(built["target"])
    # dbt names a test test.backtrack.<name>, with .<hash> after a generic test's name.
    names = {uid.split(".")[2]: status for uid, status in found.items() if uid.startswith("test.")}
    assert len(UNION_TESTS) == 17
    assert set(names) >= UNION_TESTS, sorted(UNION_TESTS - set(names))
    for name in UNION_TESTS:
        assert names[name] == "pass", name
    later = len(LOOKUP_TESTS) + len(HOUR_TESTS) + len(FIRST_PLAY_TESTS) + len(SYNC_TESTS)
    assert len(names) - len(UNION_TESTS) - later == 95


def test_the_lookups_added_exactly_these_six_tests_and_each_one_passes(built):
    found = statuses(built["target"])
    names = {uid.split(".")[2]: status for uid, status in found.items() if uid.startswith("test.")}
    assert len(LOOKUP_TESTS) == 6
    assert set(names) >= LOOKUP_TESTS, sorted(LOOKUP_TESTS - set(names))
    for name in LOOKUP_TESTS:
        assert names[name] == "pass", name
    assert not LOOKUP_TESTS & UNION_TESTS
    # Every test that reads raw.tracks alone is one of the six.
    on_the_source = {
        node["name"]
        for node in json.loads((built["target"] / "manifest.json").read_text())["nodes"].values()
        if node["resource_type"] == "test"
        and node["depends_on"]["nodes"] == ["source.backtrack.raw.tracks"]
    }
    assert on_the_source == LOOKUP_TESTS
    later = len(HOUR_TESTS) + len(FIRST_PLAY_TESTS) + len(SYNC_TESTS)
    assert len(names) - len(LOOKUP_TESTS) - later == 112


def test_hour_nz_added_exactly_these_four_tests_and_each_one_passes(built):
    found = statuses(built["target"])
    names = {uid.split(".")[2]: status for uid, status in found.items() if uid.startswith("test.")}
    assert len(HOUR_TESTS) == 4
    assert set(names) >= HOUR_TESTS, sorted(HOUR_TESTS - set(names))
    for name in HOUR_TESTS:
        assert names[name] == "pass", name
    assert not HOUR_TESTS & (UNION_TESTS | LOOKUP_TESTS)
    # Every test on a column called hour_nz is one of the four: a not_null and an
    # accepted_values on each of the two models that have the column.
    nodes = json.loads((built["target"] / "manifest.json").read_text())["nodes"].values()
    on_the_hour = {
        node["name"]: (
            node["test_metadata"]["name"],
            node["attached_node"],
            node["test_metadata"]["kwargs"].get("values"),
            node["test_metadata"]["kwargs"].get("quote"),
        )
        for node in nodes
        if node["resource_type"] == "test" and node.get("column_name") == "hour_nz"
    }
    assert set(on_the_hour) == HOUR_TESTS
    hours = list(range(24))
    assert sorted(on_the_hour.values(), key=lambda test: (test[1], test[0])) == [
        ("accepted_values", "model.backtrack.fct_plays", hours, False),
        ("not_null", "model.backtrack.fct_plays", None, None),
        ("accepted_values", "model.backtrack.stg_plays", hours, False),
        ("not_null", "model.backtrack.stg_plays", None, None),
    ]
    assert len(names) - len(HOUR_TESTS) - len(FIRST_PLAY_TESTS) - len(SYNC_TESTS) == 118


def test_mart_track_first_play_added_exactly_these_eight_tests_and_each_one_passes(built):
    found = statuses(built["target"])
    names = {uid.split(".")[2]: status for uid, status in found.items() if uid.startswith("test.")}
    assert len(FIRST_PLAY_TESTS) == 8
    assert set(names) >= FIRST_PLAY_TESTS, sorted(FIRST_PLAY_TESTS - set(names))
    for name in FIRST_PLAY_TESTS:
        assert names[name] == "pass", name
    assert not FIRST_PLAY_TESTS & (UNION_TESTS | LOOKUP_TESTS | HOUR_TESTS)
    # Every test that reads the mart is one of the eight, and each of the eight reads it:
    # dropping one from the .yml, or the singular test's file, fails here.
    nodes = json.loads((built["target"] / "manifest.json").read_text())["nodes"].values()
    on_the_mart = {
        node["name"]
        for node in nodes
        if node["resource_type"] == "test"
        and "model.backtrack.mart_track_first_play" in node["depends_on"]["nodes"]
    }
    assert on_the_mart == FIRST_PLAY_TESTS
    assert len(names) - len(FIRST_PLAY_TESTS) - len(SYNC_TESTS) == 122


def test_the_syncs_runs_added_exactly_these_fifty_three_tests_and_each_one_passes(built):
    found = statuses(built["target"])
    names = {uid.split(".")[2]: status for uid, status in found.items() if uid.startswith("test.")}
    assert len(SYNC_TESTS) == 53
    assert set(names) >= SYNC_TESTS, sorted(SYNC_TESTS - set(names))
    for name in SYNC_TESTS:
        assert names[name] == "pass", name
    assert not SYNC_TESTS & (UNION_TESTS | LOOKUP_TESTS | HOUR_TESTS | FIRST_PLAY_TESTS)
    # Every test that reads the new source or one of the six new models is one of the
    # 53, and so is the one test on stg_playlists' new column: dropping one from a .yml
    # fails here.
    new = {
        "source.backtrack.raw.responses_api",
        "model.backtrack.stg_sync_runs",
        "model.backtrack.stg_response_plays",
        "model.backtrack.fct_sync_runs",
        "model.backtrack.fct_possible_gaps",
        "model.backtrack.mart_sync_days",
        "model.backtrack.mart_playlist_answers",
    }
    nodes = json.loads((built["target"] / "manifest.json").read_text())["nodes"].values()
    on_the_new = {
        node["name"]
        for node in nodes
        if node["resource_type"] == "test"
        and (
            new & set(node["depends_on"]["nodes"])
            or node.get("column_name") == "last_fetched_at_nz"
        )
    }
    assert on_the_new == SYNC_TESTS
    assert len(names) - len(SYNC_TESTS) == 130


def test_clean_build_prints_no_warning(built):
    assert "WARN=0" in built["result"].stdout
    assert "WARNING" not in built["result"].stdout


def test_sources_list_the_columns_the_warehouse_has(built):
    manifest = json.loads((built["target"] / "manifest.json").read_text())
    con = duckdb.connect(str(built["warehouse"]), read_only=True)
    for table in ("plays_api", "playlists_api", "plays_export", "responses_api", "tracks"):
        source = manifest["sources"][f"source.backtrack.raw.{table}"]
        actual = [row[0] for row in con.execute(f"describe raw.{table}").fetchall()]
        assert list(source["columns"]) == actual
    con.close()


def test_every_source_table_and_column_has_a_description(built):
    manifest = json.loads((built["target"] / "manifest.json").read_text())
    # Two until stg_plays began to read the export (ADR 0032), and three until the
    # catalogue's staging models began to read raw.tracks, the lookups' table (ADR 0033).
    # Four until stg_sync_runs began to read raw.responses_api (ADR 0037).
    assert sorted(source["name"] for source in manifest["sources"].values()) == [
        "playlists_api",
        "plays_api",
        "plays_export",
        "responses_api",
        "tracks",
    ]
    for source in manifest["sources"].values():
        assert source["description"].strip()
        for name, column in source["columns"].items():
            assert column["description"].strip(), f"{source['name']}.{name}"


def test_not_null_tests_are_on_the_columns_the_loader_always_fills(built):
    manifest = json.loads((built["target"] / "manifest.json").read_text())
    tables = ("plays_api", "playlists_api", "plays_export", "responses_api", "tracks")
    columns = {table: set() for table in tables}
    for node in manifest["nodes"].values():
        metadata = node.get("test_metadata")
        # A test on a source names it in `sources`. A test on a model has none there:
        # test_staging.py checks those.
        if metadata and metadata["name"] == "not_null" and node["sources"]:
            columns[node["sources"][0][1]].add(metadata["kwargs"]["column_name"])
    assert columns == {
        "plays_api": PLAYS_NOT_NULL,
        "playlists_api": PLAYLISTS_NOT_NULL,
        "plays_export": EXPORT_NOT_NULL,
        "responses_api": RESPONSES_NOT_NULL,
        "tracks": TRACKS_NOT_NULL,
    }


@pytest.mark.parametrize(
    ("change", "failing_test"),
    [
        (
            "insert into raw.plays_api "
            "select * replace (loaded_at + interval 1 second as loaded_at) "
            "from raw.plays_api limit 1",
            "assert_raw_plays_api_key_is_unique",
        ),
        (
            "insert into raw.playlists_api "
            "select * replace (loaded_at + interval 1 second as loaded_at) "
            "from raw.playlists_api limit 1",
            "assert_raw_playlists_api_key_is_unique",
        ),
        (
            "update raw.plays_api set fetched_at = null where position = 0 "
            "and source_file = (select min(source_file) from raw.plays_api)",
            "source_not_null_raw_plays_api_fetched_at",
        ),
        # The export's raw table (ADR 0032). The repeated record is equal in every field
        # of the record, so stg_plays keeps one and only the raw table's key test fails.
        (
            "insert into raw.plays_export "
            "select * replace (loaded_at + interval 1 second as loaded_at) "
            "from raw.plays_export limit 1",
            "assert_raw_plays_export_key_is_unique",
        ),
        (
            "update raw.plays_export set delivery_date = null where position = 0 "
            "and source_file = (select min(source_file) from raw.plays_export)",
            "source_not_null_raw_plays_export_delivery_date",
        ),
        # The lookups' raw table (ADR 0033): one track, two answers. The staging models
        # keep one copy of a track whatever raw holds, so only the raw table's key test
        # fails.
        (
            "insert into raw.tracks "
            "select * replace (loaded_at + interval 1 second as loaded_at) "
            "from raw.tracks where found order by track_id limit 1",
            "source_unique_raw_tracks_track_id",
        ),
    ],
    ids=[
        "repeated-play",
        "repeated-playlist",
        "null-fetched-at",
        "repeated-export-record",
        "null-delivery-date",
        "repeated-track-answer",
    ],
)
def test_the_tests_fail_on_a_damaged_warehouse(built, tmp_path, change, failing_test):
    # The repeated rows differ in loaded_at, so only a key test that looks at the key
    # columns alone can catch them.
    damaged = tmp_path / "damaged.duckdb"
    shutil.copy(built["warehouse"], damaged)
    con = duckdb.connect(str(damaged))
    con.execute(change)
    con.close()

    result, target = run_dbt(tmp_path, damaged, "damaged")

    assert result.returncode != 0
    failed = [uid for uid, status in statuses(target).items() if status == "fail"]
    assert len(failed) == 1
    assert failed[0].split(".")[2] == failing_test


def test_with_no_variable_dbt_stops_and_makes_no_database_file(built, tmp_path):
    before = duckdb_files_under(tmp_path) | duckdb_files_under(TRANSFORM)

    result, _ = run_dbt(tmp_path, tmp_path / "nowhere.duckdb", "unset", with_variable=False)

    assert result.returncode != 0
    assert "DBT_DUCKDB_PATH" in result.stdout + result.stderr
    assert duckdb_files_under(tmp_path) | duckdb_files_under(TRANSFORM) == before


def test_the_runs_leave_transform_clean(built):
    # Compared with what was there before the runs: someone who has run `make build` here
    # has a git-ignored transform/target and logs, and that must not fail the test.
    assert duckdb_files_under(TRANSFORM) == built["duckdb_files_before"]
    assert transform_listing() == built["transform_before"]


def test_profile_reads_the_path_from_the_variable_and_holds_nothing_else():
    text = (TRANSFORM / "profiles.yml").read_text()
    assert text.count("env_var(") == 1
    assert "env_var('DBT_DUCKDB_PATH')" in text
    assert "env_var('DBT_DUCKDB_PATH'," not in text
    for line in text.splitlines():
        code = line.split("#")[0]
        assert not re.search(r"(^|[\s\"'])(/|~)", code), line
        assert not re.search(r"md:|token|s3|aws|\b\d{12}\b", code, re.IGNORECASE), line


def test_project_names_the_profile_and_turns_usage_stats_off(built):
    manifest = json.loads((built["target"] / "manifest.json").read_text())
    assert manifest["metadata"]["send_anonymous_usage_stats"] is False
    text = (TRANSFORM / "dbt_project.yml").read_text()
    assert re.search(r"^profile: backtrack$", text, re.MULTILINE)
    assert re.search(
        r"^flags:\n(\s+#.*\n)*\s+send_anonymous_usage_stats: false$", text, re.MULTILINE
    )


def test_store_failures_is_not_used_anywhere_in_transform():
    # Only the files git tracks: dbt's target/ and logs/ (git-ignored) name every option.
    listed = subprocess.run(
        ["git", "ls-files", "transform"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    files = listed.stdout.splitlines()
    assert "transform/dbt_project.yml" in files
    for name in files:
        assert "store_failures" not in (ROOT / name).read_text(), name


@pytest.mark.parametrize(
    "path",
    ["transform/target/x", "transform/logs/x", "transform/dbt_packages/x", "transform/.user.yml"],
)
def test_git_ignores_what_dbt_writes(path):
    result = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT)
    assert result.returncode == 0


@pytest.mark.parametrize(
    "path",
    [
        "transform/profiles.yml",
        "transform/dbt_project.yml",
        "transform/models/staging/_sources.yml",
        "transform/models/staging/_staging.yml",
        "transform/models/staging/stg_plays.sql",
        "transform/models/staging/stg_playlists.sql",
        "transform/models/staging/stg_tracks.sql",
        "transform/models/staging/stg_albums.sql",
        "transform/models/staging/stg_track_artists.sql",
        "transform/models/staging/stg_album_artists.sql",
        "transform/models/marts/_marts.yml",
        "transform/models/marts/dim_track.sql",
        "transform/models/marts/dim_album.sql",
        "transform/models/marts/dim_artist.sql",
        "transform/models/marts/bridge_track_artist.sql",
        "transform/models/marts/bridge_album_artist.sql",
        "transform/models/marts/dim_date.sql",
        "transform/models/marts/dim_playlist.sql",
        "transform/models/marts/mart_monthly_top.sql",
        "transform/models/marts/mart_track_first_play.sql",
        "transform/macros/generate_schema_name.sql",
        "transform/macros/keep_newest_copy.sql",
        "transform/tests/assert_raw_plays_api_key_is_unique.sql",
        "transform/tests/assert_stg_plays_playlist_id_matches_context.sql",
        "transform/tests/assert_dim_track_has_exactly_one_position_0_artist.sql",
        "transform/tests/assert_dim_album_has_exactly_one_position_0_artist.sql",
        "transform/tests/assert_mart_monthly_top_plays_add_up_to_fct_plays.sql",
        "transform/tests/assert_mart_track_first_play_is_the_first_counted_play.sql",
    ],
)
def test_git_does_not_ignore_the_projects_own_files(path):
    # Exit 1 means "not ignored"; a .gitignore that took in all of transform/ would give 0.
    result = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT)
    assert result.returncode == 1


# `make build` and `make all` against real make, real loader and real dbt, in a copy of the
# project under tmp_path. Each dbt run takes a few seconds, so there are only four.


def test_make_fake_then_make_all_with_no_env_file_builds_and_tests_the_fake_warehouse(tmp_path):
    project_copy(tmp_path)

    for target in ("fake", "all"):
        result = run_make(tmp_path, target)
        assert result.returncode == 0, result.stdout + result.stderr

    found = statuses(tmp_path / "transform" / "target")
    for name in MODELS:
        assert found[f"model.backtrack.{name}"] == "success", name
    assert not_passed(tmp_path / "transform" / "target") == {}
    assert duckdb_files_under(tmp_path) == {tmp_path / "data" / "fake" / "listening.duckdb"}
    # The eight staging views, the one intermediate view and the fifteen marts tables are
    # in the fake warehouse, and each has rows to read but fct_possible_gaps: the fake
    # sync kept up, so the fake week has no possible gap.
    no_rows = {"fct_possible_gaps"}
    con = duckdb.connect(str(tmp_path / "data" / "fake" / "listening.duckdb"), read_only=True)
    for schema, kind, names in (
        ("staging", "VIEW", VIEWS),
        ("intermediate", "VIEW", INTERMEDIATE_VIEWS),
        ("marts", "BASE TABLE", TABLES),
    ):
        made = con.execute(
            "select table_name from information_schema.tables "
            "where table_schema = ? and table_type = ? order by table_name",
            [schema, kind],
        ).fetchall()
        assert [row[0] for row in made] == names
        for name in names:
            (rows,) = con.execute(f"select count(*) from {schema}.{name}").fetchone()
            assert (rows == 0) == (name in no_rows), name
    # Nothing else was built: no fifth schema, and no main_marts or main_intermediate.
    schemas = con.execute(
        "select distinct table_schema from information_schema.tables order by all"
    ).fetchall()
    assert [row[0] for row in schemas] == ["intermediate", "marts", "raw", "staging"]
    con.close()


def real_project(folder):
    """A project copy with real settings in .env and a real warehouse `make load` has filled."""
    project_copy(folder)
    (folder / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/listening.duckdb\n")
    fake_api.write_responses(folder / "data" / "raw", fake_api.build_responses(seed=1, days=7))
    # No RAW_BUCKET in .env, so this real load reads only the raw files above: no AWS.
    result = run_make(folder, "load")
    assert result.returncode == 0, result.stdout + result.stderr
    return folder / "data" / "listening.duckdb"


def test_make_build_with_real_settings_in_env_builds_the_real_warehouse_in_a_folder_with_a_space(
    tmp_path,
):
    folder = tmp_path / "back track"
    folder.mkdir()
    real = real_project(folder)

    result = run_make(folder, "build")

    assert result.returncode == 0, result.stdout + result.stderr
    found = statuses(folder / "transform" / "target")
    assert found["model.backtrack.stg_plays"] == "success"
    assert not_passed(folder / "transform" / "target") == {}
    # The fake warehouse was never made, so dbt read the one file `make load` filled.
    assert duckdb_files_under(folder) == {real}


def test_make_all_fake_1_leaves_a_real_warehouse_untouched(tmp_path):
    real = real_project(tmp_path)
    real_bytes = real.read_bytes()

    for command in (["fake"], ["all", "FAKE=1"]):
        result = run_make(tmp_path, *command)
        assert result.returncode == 0, result.stdout + result.stderr

    assert statuses(tmp_path / "transform" / "target")["model.backtrack.stg_plays"] == "success"
    assert not_passed(tmp_path / "transform" / "target") == {}
    assert real.read_bytes() == real_bytes


def test_make_build_stops_with_the_loaders_message_when_warehouse_is_in_the_fake_folder(tmp_path):
    project_copy(tmp_path)
    (tmp_path / ".env").write_text("RAW_ROOT=data/raw\nWAREHOUSE=data/fake/listening.duckdb\n")

    result = run_make(tmp_path, "build")

    assert result.returncode != 0
    assert (
        "Build stopped: WAREHOUSE points into data/fake. "
        "Real plays can't go in the fake warehouse." in result.stderr
    )
    assert not (tmp_path / "transform" / "target").exists()
