"""How the tests run the dashboard's queries with no Node and no browser.

Evidence builds the site in two steps. The source step runs each query in
dashboard/sources/backtrack/ on the warehouse and saves its rows. The browser then runs each
page's own queries on those rows, with the pickers' values filled in. The helpers here do
both with Python's DuckDB, on a small warehouse made up for the test:

- `crafted_warehouse` makes a `marts` schema out of a short list of plays;
- `load_sources` runs every source query on it and keeps each one's rows as `backtrack.<name>`;
- `run_page_query` fills a page query's inputs in and runs it on those rows.

Python's DuckDB keeps a DATE a DATE and the browser does not, so this never replaces a look
at the built page in a real browser. It holds the logic: what a query counts, on plays whose
answer is worked out by hand.

`strict_build` is the one helper that does need Node: it builds the site with Evidence
itself, on a crafted warehouse, for the few things only a real build shows.

One source query reads a file and not the marts: build_results.sql reads dbt's results
file (ADR 0037). `write_results` makes one up, in the shape dbt writes, and `load_sources`
and `build_site` put one where the query looks unless a test hands them its own.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "dashboard"
SOURCES = DASHBOARD / "sources" / "backtrack"
PAGES = DASHBOARD / "pages"

# The session time zones a query is tried under. CI is in UTC and the laptop in Auckland,
# and a test that only tried one of them could pass by accident.
ZONES = ["UTC", "Pacific/Auckland", "America/Los_Angeles"]
NZ = ZoneInfo("Pacific/Auckland")
# The runs a whole day has under the sync's schedule and the first day it applies to, as
# transform/dbt_project.yml has them (tests/test_sync_runs.py holds the two equal).
EXPECTED_RUNS = 36
EXPECTED_FROM = "2026-12-16"
# Where build_results.sql looks for dbt's results file, from dashboard/, as it writes it.
RESULTS_PATH = "../transform/target/run_results.json"


def instant(text: str) -> datetime:
    """A crafted time, written as UTC: "2026-12-27T01:17:00"."""
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def nz_text(moment: datetime | str) -> str:
    """An instant as dbt staging writes it for a page: "5 December 2026, 08:17"."""
    local = (instant(moment) if isinstance(moment, str) else moment).astimezone(NZ)
    return f"{local.day} {local:%B %Y}, {local:%H:%M}"


@dataclass(frozen=True)
class Gap:
    """One row of `fct_possible_gaps`: the run before, the run that found it, both as UTC."""

    before: str
    found: str
    plays: int = 50
    filled: bool = False


@dataclass(frozen=True)
class Play:
    """One row of `fct_plays`, as far as the dashboard reads it."""

    day: str
    track: str = "song-a"
    hour: int = 12
    counted: bool = True
    skipped: bool | None = None
    ms_played: int | None = None
    playlist: str | None = None
    context: str | None = None
    session: str | None = None
    # The play's exact time of day, such as "09:15:00", for a session whose length matters.
    # Without it the time is the play's hour, plus one second for each play before it in
    # the list. It does not set `hour`: no page reads a play's own instant.
    at: str | None = None


def crafted_warehouse(
    plays: list[Play],
    last_day: str,
    *,
    artists: dict[str, list[str]] | None = None,
    artist_names: dict[str, str] | None = None,
    track_names: dict[str, str | None] | None = None,
    albums: dict[str, str | None] | None = None,
    album_names: dict[str, str | None] | None = None,
    album_artists: dict[str, list[str]] | None = None,
    covers: dict[str, str | None] | None = None,
    playlists: dict[str, str | None] | None = None,
    playlist_owners: dict[str, str | None] | None = None,
    playlist_answers: dict[str, str] | None = None,
    runs: list[str] | None = None,
    loaded_at: str | None = None,
    gaps: list[Gap] | None = None,
    first_day: str | None = None,
    time_zone: str = "UTC",
    path: Path | None = None,
) -> duckdb.DuckDBPyConnection:
    """A warehouse whose `marts` schema holds these plays and nothing else.

    It is in memory, or a file at `path` when a real build has to read it. `dim_date` runs
    from the first play's day (or `first_day`) to `last_day`, with no gaps, as the real one
    does. A track's artists are `artists[track]`, in credit order, and one artist named
    after the track when it is not listed. An empty list is a track with no artist, as a
    track only the export has. An artist's name is its ID in title case unless
    `artist_names` gives another, so two IDs can share a name, as two tracks can through
    `track_names`.

    A track's album is `albums[track]`, and an album of its own, named after it, when it is
    not listed. `None` is a track with no album yet, again as a track only the export has.
    Only `dim_track` says which album a track is on: `fct_plays.album_id` is left empty, so
    a query that read the play's own album would find none. An album's name is its ID in
    title case unless `album_names` gives another. Its artists are `album_artists[album]`,
    in credit order, and the artists of the first of its tracks when it is not listed. Its
    cover is `covers[album]`, and a made-up address when it is not listed; `None` is an
    album with no image.

    A playlist's name is its ID in title case unless `playlists` gives another; `None` is a
    playlist Spotify made, which the sync can't read. Its owner is
    `playlist_owners[playlist]` and its cover `covers[playlist]`, and it has neither when
    it is not listed.

    A session is one day's plays unless a play names its own: it belongs to its first
    play's day, and `tracks_played` is how many of its plays count. It runs from its
    earliest play's time to its latest, counted or not, as `fct_sessions` has it, so a
    play's `at` sets how long its session is.
    `mart_track_first_play` is each track's first counted play, and `mart_monthly_top`
    ranks each month's tracks by their counted plays as the dbt model does: the month is
    the day's own in `dim_date`, and tracks that tie share a rank.

    A playlist's latest answer was fetched at `playlist_answers[playlist]`, a UTC time, and
    it has had no answer when it is not listed. `mart_playlist_answers` holds whether those
    answers have kept up with the plays, compared as the dbt model compares them: the
    answer's instant with the instant of the playlist's last play.

    The sync's runs are `runs`, each the UTC time of one saved response, and one run at
    01:00 UTC on `last_day` when none is given: early afternoon of that day in New
    Zealand. The warehouse was loaded at `loaded_at`, and an hour after the latest run
    when that is not given. `fct_sync_runs` has each run's New Zealand day and text, worked
    out here in Python and not by DuckDB. `mart_sync_days` counts them for every day
    from `dim_date`'s first to the New Zealand day of the load, the way the dbt model does:
    EXPECTED_RUNS from EXPECTED_FROM on, and no verdict on the last day.
    `gaps` are the rows of `fct_possible_gaps`, and there is none when it is not given.
    """
    artists = artists or {}
    artist_names = artist_names or {}
    track_names = track_names or {}
    albums = albums or {}
    album_names = album_names or {}
    album_artists = album_artists or {}
    covers = covers or {}
    playlists = playlists or {}
    playlist_owners = playlist_owners or {}
    con = duckdb.connect(str(path)) if path else duckdb.connect()
    # A table that isn't there is an error, never a Python variable of the same name.
    con.execute("set python_enable_replacements = false")
    con.execute(f"set TimeZone = '{time_zone}'")
    con.execute("create schema marts")
    con.execute(
        """
        create table marts.fct_plays (
            user_id integer,
            played_at timestamptz,
            date_nz date,
            hour_nz integer,
            track_id varchar,
            album_id varchar,
            session_id varchar,
            context_type varchar,
            context_uri varchar,
            playlist_id varchar,
            source varchar,
            ms_played integer,
            skipped boolean,
            is_stream boolean,
            is_counted boolean
        )
        """
    )
    rows = []
    for position, play in enumerate(plays):
        day = date.fromisoformat(play.day)
        if play.at:
            played_at = datetime.fromisoformat(f"{play.day}T{play.at}+00:00")
        else:
            played_at = datetime(day.year, day.month, day.day, play.hour, tzinfo=UTC) + timedelta(
                seconds=position
            )
        context = play.context or ("playlist" if play.playlist else None)
        rows.append(
            [
                played_at,
                day,
                play.hour,
                play.track,
                play.session or f"session-{play.day}",
                context,
                play.playlist,
                play.ms_played,
                play.skipped,
                play.counted,
            ]
        )
    if rows:
        con.executemany(
            "insert into marts.fct_plays values (1, ?, ?, ?, ?, null, ?, ?, null, ?, 'export', "
            "?, ?, null, ?)",
            rows,
        )

    start = first_day or min((play.day for play in plays), default=last_day)
    con.execute(
        """
        create table marts.dim_date as
        select
            cast(day as date) as date_day,
            cast(date_trunc('week', day) as date) as week_start,
            strftime(day, '%Y-%m') as year_month,
            cast(year(day) as integer) as year,
            cast(month(day) as integer) as month,
            cast(isodow(day) as integer) as day_of_week,
            dayname(day) as day_name,
            isodow(day) in (6, 7) as is_weekend
        from generate_series(cast(? as timestamp), cast(? as timestamp), interval 1 day)
            as spine (day)
        """,
        [start, last_day],
    )

    con.execute(
        "create table marts.dim_track (track_id varchar, track_uri varchar, isrc varchar, "
        "track_name varchar, album_id varchar, duration_ms integer)"
    )
    con.execute("create table marts.dim_artist (artist_id varchar, artist_name varchar)")
    con.execute(
        "create table marts.bridge_track_artist (track_id varchar, artist_id varchar, "
        "artist_position integer)"
    )
    con.execute(
        "create table marts.dim_album (album_id varchar, album_name varchar, "
        "album_type varchar, release_year integer, total_tracks integer, "
        "album_image_url varchar)"
    )
    con.execute(
        "create table marts.bridge_album_artist (album_id varchar, artist_id varchar, "
        "artist_position integer)"
    )
    known_artists = set()

    def know(artist: str) -> None:
        if artist not in known_artists:
            known_artists.add(artist)
            con.execute(
                "insert into marts.dim_artist values (?, ?)",
                [artist, artist_names.get(artist, artist.replace("-", " ").title())],
            )

    known_albums = set()
    for track in sorted({play.track for play in plays}):
        name = track_names.get(track, track.replace("-", " ").title())
        album = albums.get(track, f"{track}-album")
        con.execute(
            "insert into marts.dim_track values (?, ?, null, ?, ?, null)",
            [track, f"spotify:track:{track}", name, album],
        )
        credited = artists.get(track, [f"{track}-artist"])
        for position, artist in enumerate(credited):
            con.execute(
                "insert into marts.bridge_track_artist values (?, ?, ?)", [track, artist, position]
            )
            know(artist)
        if album is None or album in known_albums:
            continue
        known_albums.add(album)
        con.execute(
            "insert into marts.dim_album values (?, ?, 'album', null, null, ?)",
            [
                album,
                album_names.get(album, album.replace("-", " ").title()),
                covers.get(album, f"https://covers.example/{album}.jpg"),
            ],
        )
        for position, artist in enumerate(album_artists.get(album, credited)):
            con.execute(
                "insert into marts.bridge_album_artist values (?, ?, ?)", [album, artist, position]
            )
            know(artist)

    con.execute(
        "create table marts.dim_playlist (playlist_id varchar, playlist_name varchar, "
        "description varchar, owner_name varchar, is_public boolean, is_collaborative boolean, "
        "image_url varchar, last_fetched_at timestamptz, last_fetched_at_nz varchar)"
    )
    playlist_answers = playlist_answers or {}
    for playlist in sorted({play.playlist for play in plays if play.playlist}):
        answered = playlist_answers.get(playlist)
        con.execute(
            "insert into marts.dim_playlist values (?, ?, null, ?, null, null, ?, ?, ?)",
            [
                playlist,
                playlists.get(playlist, playlist.replace("-", " ").title()),
                playlist_owners.get(playlist),
                covers.get(playlist),
                instant(answered) if answered else None,
                nz_text(answered) if answered else None,
            ],
        )

    # Whether the answers have kept up, worked out as the dbt model does. The crafted
    # warehouse has one user, so the dimension's answers are that user's.
    con.execute(
        """
        create table marts.mart_playlist_answers as
        with last_plays as (
            select
                user_id,
                playlist_id,
                played_at as last_play_at,
                date_nz as last_play_date_nz,
                hour_nz as last_play_hour_nz
            from marts.fct_plays
            where playlist_id is not null
            qualify row_number() over (
                partition by user_id, playlist_id
                order by played_at desc
            ) = 1
        ),

        judged as (
            select
                last_plays.*,
                answers.last_fetched_at,
                answers.last_fetched_at_nz,
                answers.last_fetched_at < last_plays.last_play_at as is_behind
            from last_plays
            inner join marts.dim_playlist as answers
                on last_plays.playlist_id = answers.playlist_id
            where answers.last_fetched_at is not null
        ),

        summed as (
            select
                user_id,
                count(*) as answered_playlists,
                count(*) filter (where is_behind) as behind_playlists,
                max(last_fetched_at) as last_answer_at,
                arg_max(last_fetched_at_nz, last_fetched_at) as last_answer_at_nz,
                max(last_play_at) as last_play_at,
                arg_max(last_play_date_nz, last_play_at) as last_play_date_nz,
                arg_max(last_play_hour_nz, last_play_at) as last_play_hour_nz
            from judged
            group by user_id
        ),

        users as (
            select distinct user_id
            from marts.fct_plays
        )

        select
            users.user_id,
            cast(coalesce(summed.answered_playlists, 0) as integer) as answered_playlists,
            cast(coalesce(summed.behind_playlists, 0) as integer) as behind_playlists,
            summed.behind_playlists > 0 as is_behind,
            summed.last_answer_at,
            summed.last_answer_at_nz,
            summed.last_play_at,
            summed.last_play_date_nz,
            summed.last_play_hour_nz
        from users
        left join summed
            on users.user_id = summed.user_id
        """
    )

    run_times = sorted(instant(run) for run in (runs if runs is not None else []))
    if runs is None:
        run_times = [instant(f"{last_day}T01:00:00")]
    loaded = None
    if loaded_at:
        loaded = instant(loaded_at)
    elif run_times:
        loaded = max(run_times) + timedelta(hours=1)
    con.execute(
        "create table marts.fct_sync_runs (user_id integer, source_file varchar, "
        "fetched_at timestamptz, date_nz date, fetched_at_nz varchar, plays integer, "
        "loaded_at timestamptz, loaded_at_nz varchar, loaded_date_nz date)"
    )
    for position, fetched in enumerate(run_times):
        con.execute(
            "insert into marts.fct_sync_runs values (1, ?, ?, ?, ?, 0, ?, ?, ?)",
            [
                f"run-{position:05d}.json",
                fetched,
                fetched.astimezone(NZ).date(),
                nz_text(fetched),
                loaded,
                nz_text(loaded),
                loaded.astimezone(NZ).date(),
            ],
        )
    con.execute(
        "create table marts.fct_possible_gaps (user_id integer, source_file varchar, "
        "previous_fetched_at timestamptz, previous_fetched_at_nz varchar, "
        "found_at timestamptz, found_at_nz varchar, plays integer, "
        "is_filled_by_export boolean)"
    )
    for position, gap in enumerate(gaps or []):
        con.execute(
            "insert into marts.fct_possible_gaps values (1, ?, ?, ?, ?, ?, ?, ?)",
            [
                f"gap-{position:05d}.json",
                instant(gap.before),
                nz_text(gap.before),
                instant(gap.found),
                nz_text(gap.found),
                gap.plays,
                gap.filled,
            ],
        )
    con.execute(
        """
        create table marts.mart_sync_days as
        with last_day as (
            select greatest(
                (select max(date_day) from marts.dim_date),
                (select max(loaded_date_nz) from marts.fct_sync_runs)
            ) as date_day
        ),

        days as (
            select cast(unnest(range(
                (select min(date_day) from marts.dim_date),
                date_day + 1,
                interval 1 day
            )) as date) as date_day
            from last_day
        ),

        runs_per_day as (
            select
                date_nz,
                count(*) as runs
            from marts.fct_sync_runs
            group by date_nz
        )

        select
            1 as user_id,
            days.date_day,
            cast(coalesce(runs_per_day.runs, 0) as integer) as runs,
            case when days.date_day >= cast(? as date) then cast(? as integer) end
                as expected_runs,
            case
                when days.date_day >= cast(? as date) and days.date_day <> last_day.date_day
                    then coalesce(runs_per_day.runs, 0) < ?
            end as is_short
        from days
        cross join last_day
        left join runs_per_day
            on days.date_day = runs_per_day.date_nz
        where exists (select 1 from marts.fct_sync_runs)
        """,
        [EXPECTED_FROM, EXPECTED_RUNS, EXPECTED_FROM, EXPECTED_RUNS],
    )

    con.execute(
        """
        create table marts.fct_sessions as
        select
            session_id,
            1 as user_id,
            min(played_at) as started_at,
            max(played_at) as ended_at,
            min(date_nz) as date_nz,
            cast(count(*) filter (where is_counted) as integer) as tracks_played,
            cast(null as integer) as skips
        from marts.fct_plays
        group by session_id
        """
    )
    con.execute(
        """
        create table marts.mart_track_first_play as
        select
            1 as user_id,
            track_id,
            min(played_at) as first_played_at,
            arg_min(date_nz, played_at) as first_played_date_nz
        from marts.fct_plays
        where is_counted
        group by track_id
        """
    )
    con.execute(
        """
        create table marts.mart_monthly_top as
        with counted as (
            select
                plays.user_id,
                days.year_month,
                plays.track_id,
                cast(count(*) as integer) as plays
            from marts.fct_plays as plays
            inner join marts.dim_date as days
                on plays.date_nz = days.date_day
            where plays.is_counted
            group by
                plays.user_id,
                days.year_month,
                plays.track_id
        )

        select
            user_id,
            year_month,
            track_id,
            plays,
            cast(rank() over (
                partition by user_id, year_month
                order by plays desc
            ) as integer) as rank
        from counted
        """
    )
    return con


def source_queries() -> dict[str, str]:
    """Every source query, by its file's name: the name a page reads it under."""
    return {path.stem: path.read_text(encoding="utf-8") for path in sorted(SOURCES.glob("*.sql"))}


def write_results(
    path: Path,
    outcomes: dict[str, str] | None = None,
    *,
    finished_at: str = "2030-01-01T00:00:00",
    command: str = "build",
    select: list[str] | None = None,
) -> Path:
    """A results file in the shape dbt writes: transform/target/run_results.json.

    `outcomes` is each result's ID and status, and one model and one test that passed when
    it is not given. `finished_at` is a UTC time, and by default one long after any
    crafted load. Every result also carries what the site must never show: a message, the
    SQL dbt ran, and a path. So does the file's own `args`.
    """
    outcomes = outcomes if outcomes is not None else {
        "model.backtrack.fct_plays": "success",
        "test.backtrack.not_null_fct_plays_track_id.1a2b3c4d5e": "pass",
    }
    stamp = instant(finished_at).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    content = {
        "metadata": {
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/run-results/v6.json",
            "dbt_version": "1.12.7",
            "generated_at": stamp,
            "invocation_id": "00000000-0000-0000-0000-000000000000",
            "env": {},
        },
        "results": [
            {
                "status": status,
                "timing": [],
                "thread_id": "Thread-1",
                "execution_time": 0.01,
                "adapter_response": {},
                "message": f"SECRET-MESSAGE about {unique_id}: got 3 results",
                "failures": 3 if status in ("fail", "warn") else 0,
                "unique_id": unique_id,
                "compiled": True,
                "compiled_code": "select 'SECRET-SQL' from secret_schema.secret_table",
                "relation_name": '"secret_catalog"."secret_schema"."secret_relation"',
            }
            for unique_id, status in outcomes.items()
        ],
        "elapsed_time": 1.0,
        "args": {
            "which": command,
            "select": select or [],
            "exclude": [],
            "invocation_command": "dbt build --project-dir /SECRET-PATH/transform",
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def source_sql(name: str, sql: str, results: Path) -> str:
    """A source query as a test runs it: build_results.sql with its file's path swapped.

    build_results.sql reads dbt's results file by a path written from dashboard/, where
    Evidence runs. A test runs from somewhere else, so that path, and nothing else in the
    query, is swapped for `results`. Every other query is returned as it is.
    """
    if name != "build_results":
        return sql
    assert sql.count(f"'{RESULTS_PATH}'") == 1
    return sql.replace(f"'{RESULTS_PATH}'", "'" + str(results).replace("'", "''") + "'")


def load_sources(
    con: duckdb.DuckDBPyConnection, results: Path | None = None
) -> duckdb.DuckDBPyConnection:
    """Run every source query on the warehouse and keep its rows as `backtrack.<name>`.

    This is Evidence's source step. Each query must work on `marts` alone. Evidence saves
    every number as a double, whatever the warehouse called it, so the same is done here:
    a page that glues a whole number into a sentence must make it one again, or the
    browser shows "7.0 days".

    build_results.sql reads `results` (see `source_sql`): a file the test made with
    `write_results`, or one of a build that passed when the test gives none.
    """
    con.execute("create schema if not exists backtrack")
    with tempfile.TemporaryDirectory() as scratch:
        file = results or write_results(Path(scratch) / "run_results.json")
        for name, sql in source_queries().items():
            con.execute(
                f"create or replace table backtrack.{name} as {source_sql(name, sql, file)}"
            )
    for name in source_queries():
        columns = con.execute(f"describe backtrack.{name}").fetchall()
        # Evidence also saves a true-or-false column that holds only nulls as a double
        # ("contains only null values so it has been cast to Float64"), so that is done too.
        only_nulls = {
            column
            for column, kind, *_ in columns
            if kind == "BOOLEAN"
            and not con.execute(f'select count("{column}") from backtrack.{name}').fetchone()[0]
        }
        as_saved = ", ".join(
            f'cast("{column}" as double) as "{column}"'
            if _is_a_number(kind) or column in only_nulls
            else f'"{column}"'
            for column, kind, *_ in columns
        )
        con.execute(
            f"create or replace table backtrack.{name} as select {as_saved} from backtrack.{name}"
        )
    return con


def _is_a_number(kind: str) -> bool:
    return kind.startswith("DECIMAL") or kind in (
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "FLOAT",
        "DOUBLE",
    )


QUERY_BLOCK = re.compile(r"^```sql[ \t]+(\w+)[ \t]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)


def page_queries(page: str) -> dict[str, str]:
    """A page's queries by name. `page` is a file's name in dashboard/pages/."""
    text = (PAGES / page).read_text(encoding="utf-8")
    return {name: sql.strip() for name, sql in QUERY_BLOCK.findall(text)}


# How a detail page reads which artist, song or playlist its address asks for: the one
# piece of JavaScript in a page's queries, in the page's `asked` query and nowhere else. It
# is empty until the page has read its address, which is while the site is built and until
# the page is up in the browser. After that it is `id=` and the ID in the address, with
# every single quote doubled so it cannot end the text it is put in. A NUL, the one
# character the browser's DuckDB can't take inside a query, is read as a space: no ID has
# either, so the page says "not found" where its queries would fail.
ADDRESS = (
    "${_mounted ? 'id=' + ($page.url.searchParams.get('id') ?? '')"
    """.replaceAll("'", "''").replaceAll(String.fromCharCode(0), ' ') : ''}"""
)

# How the Overview, the Charts and the Habits pages read the period their address asks for,
# in their `asked` query. components/period.js gives one of its exact forms or nothing, and
# nothing before the page has read its address.
PERIOD_ADDRESS = "${_mounted ? stampAt($page) : ''}"


def compiled(queries: dict[str, str], name: str, inputs: dict[str, object]) -> str:
    """One page query as the browser runs it.

    Evidence puts another query's whole text, in brackets, where `${its_name}` stands, and
    a picker's value where `${inputs...}` stands. An input the test did not give is an
    error here: in the browser a query with an unset input never runs. A detail page's
    `ADDRESS` is filled in the same way, from `asked` or `not_read`, and the period's
    `PERIOD_ADDRESS` from `picked`.
    """

    def another_query(match: re.Match) -> str:
        return f"({compiled(queries, match.group(1), inputs)})"

    def a_value(match: re.Match) -> str:
        return str(inputs[match.group(1)])

    sql = queries[name]
    if ADDRESS in sql:
        sql = sql.replace(ADDRESS, str(inputs["address"]))
    sql = re.sub(r"\$\{(\w+)\}", another_query, sql)
    sql = re.sub(r"\$\{inputs\.([\w.]+)\}", a_value, sql)
    # Last, so that no text an address holds is read as markup.
    return sql.replace(PERIOD_ADDRESS, str(inputs["stamp"])) if PERIOD_ADDRESS in sql else sql


def asked(item_id: str = "", find: str = "") -> dict[str, object]:
    """A detail page's address once the page has read it, asking for this ID or for none.

    The page doubles every single quote in the ID before it puts it in a query and reads
    a NUL as a space, and the same is done here. `find` is what the text box over the
    page's list holds: Evidence doubles its single quotes too.
    """
    address = "id=" + item_id.replace("'", "''").replace("\0", " ")
    return {"address": address, "find": find.replace("'", "''")}


def not_read() -> dict[str, object]:
    """A detail page's address before the page has read it, as while the site is built."""
    return {"address": "", "find": ""}


def run_page_query(
    con: duckdb.DuckDBPyConnection, page: str, name: str, inputs: dict[str, object] | None = None
) -> list[dict]:
    """The rows of one query of a page, each as a dict, in the order the query gives them."""
    sql = compiled(page_queries(page), name, inputs or {})
    result = con.execute(sql)
    columns = [column[0] for column in result.description]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def picked(
    period: str = "all",
    *,
    month: str = "",
    custom_from: str = "",
    custom_to: str = "",
    tab: str = "songs",
) -> dict[str, object]:
    """What a page's queries read when this period is picked: the address's text, and the tab.

    `period` is "7d", "30d", "12m" or "all", a year ("2025"), a month ("2025-06"), a range of
    months ("2025-01_2025-06"), "month" with `month`, or "custom" with its two ends. "" is an
    address with no period.

    components/period.js lets only its exact forms through. Here any text goes into the
    query, with its quotes doubled so it stays one text: the SQL has to hold on its own.
    `tab` is the Charts page's own picker: which kind its three cards rank.
    """
    if period == "custom":
        period = f"custom&from={custom_from}&to={custom_to}"
    elif period == "month":
        period = month
    stamp = f"period={period}" if period else ""
    return {"stamp": stamp.replace("'", "''"), "tab": tab}


# A history whose figures reach the thousands, for the rule that a count is shown as a whole
# number with separators. A custom period of 1,201 days ends on the last day, with 1,201 days
# before it in the warehouse. 1,100 songs have one play in each. Two more sort after them
# by name, which is what orders a tie: one goes from 1 play to 3 (from place 1,102 to 2, up
# 1,100), the other from 2 plays to 1 (from the top to place 1,103, down 1,102). A new song
# has 1,500 plays on its first day and is the period's number one. No ID or name holds a
# digit, so a run of four digits in a sentence is a figure or a year.
THOUSANDS_LAST_DAY = "2026-11-08"
THOUSANDS_FIRST_DAY = "2019-01-01"
THOUSANDS_FROM = "2023-07-27"
THOUSANDS_NEW_DAY = "2026-10-10"


def thousands_of_plays() -> list[Play]:
    letters = "abcdefghijk"
    steady = [f"song-{a}{b}{c}" for a in letters for b in letters for c in letters][:1100]
    before, now = "2023-07-01", "2026-11-01"
    plays = [Play(day, song) for day in (before, now) for song in steady]
    plays += [Play(before, "zz-riser")] + [Play(now, "zz-riser")] * 3
    plays += [Play(before, "zz-faller")] * 2 + [Play(now, "zz-faller")]
    plays += [Play(THOUSANDS_NEW_DAY, "fresh")] * 1500
    return plays


def thousands_picked(**more) -> dict[str, object]:
    """The custom period of 1,201 days that ends on the last day."""
    return picked("custom", custom_from=THOUSANDS_FROM, custom_to=THOUSANDS_LAST_DAY, **more)


def bare_figures(
    con: duckdb.DuckDBPyConnection, page: str, inputs: dict[str, object]
) -> list[str]:
    """Every text a page's queries give with four digits in a row that are not a year.

    A number a query glues into a sentence is text by the time a component has it, so no
    format on the component reaches it: the query writes the separators itself. Markup and
    addresses are not sentences and are passed over.
    """
    found = set()
    for name in page_queries(page):
        for row in run_page_query(con, page, name, inputs):
            for column, value in row.items():
                if not isinstance(value, str) or value.startswith(("<", "http")):
                    continue
                runs = re.findall(r"\d{4,}", value)
                if any(not re.fullmatch(r"(19|20)\d\d", run) for run in runs):
                    found.add(f"{name}.{column}: {value}")
    return sorted(found)


# The warning every page shows when the last dbt build had a failure: one query and one
# block, the same on every page. The query counts the failures in the build's results. The
# block is the first thing a page draws, straight after its queries, so it is inside no
# other block of the page. tests/test_dashboard_pages.py holds the seven copies equal, runs
# the query on every page, and builds the site with and without a failure.
WARNING = "build_warning"
WARNING_BLOCK = "\n".join(
    [
        "{#if build_warning[0]?.failed > 0}",
        "",
        "<Alert status=warning>",
        "",
        "⚠ The last dbt build failed: <Value data={build_warning} column=what_failed /> What "
        "this page shows may be wrong or out of date. [Data health](/data-health/) names what "
        "failed.",
        "",
        "</Alert>",
        "",
        "{/if}",
        "",
    ]
)


# The real builds, with Evidence itself, on crafted warehouses. They need Node and the
# installed packages (`make dashboard-build` installs them), so they run on the laptop and
# are skipped in CI's unit tests, which have neither. CI's `dashboard` job builds the site
# from the default fake data.
EVIDENCE = DASHBOARD / "node_modules" / ".bin" / "evidence"
needs_node = pytest.mark.skipif(
    not EVIDENCE.exists() or shutil.which("node") is None,
    reason="needs Node and dashboard/node_modules: run `make dashboard-build` once",
)
# components/period.js needs node and no package, so its own tests run in CI too, whose
# machines come with a node.
needs_only_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="needs Node: install Node 24"
)
# What Evidence prints when a page's query fails, as the Makefile has it: the text
# `make dashboard-build` looks for in the build's output.
(QUERY_FAILED,) = re.findall(
    r"^QUERY_FAILED := (.+)$", (ROOT / "Makefile").read_text(encoding="utf-8"), re.MULTILINE
)


def strict_build(
    folder, plays, last_day, *, change_page=None, page="index.md", results=None, **more
):
    """`evidence sources --strict` then `evidence build:strict`, as the Makefile runs them.

    The dashboard's own files are copied to `folder`, with the installed packages linked
    in, and the warehouse is a crafted one in a file beside them. `change_page` is handed
    the text of `page` and gives the text to build in its place; `page` may be several
    pages' names, and each is changed. `results` is handed the path dbt's results file
    belongs at and writes one there (see `build_site`).
    """
    warehouse = folder / "listening.duckdb"
    crafted_warehouse(plays, last_day, path=warehouse, **more).close()
    return build_site(folder, warehouse, change_page=change_page, page=page, results=results)


def build_site(folder, warehouse, *, change_page=None, page="index.md", results=None):
    """The two steps of `strict_build`, on a warehouse that is already a file.

    dbt's results file goes where build_results.sql looks for it: transform/target/ beside
    the copied dashboard/. `results` is handed that path and writes the file, with
    `write_results` or by hand. With none, the file is one of a build that passed.
    """
    site = folder / "dashboard"
    site.mkdir()
    (results or write_results)(folder / "transform" / "target" / "run_results.json")
    # Every folder of ours Evidence reads. `static` is there only when a file is served as it
    # is, such as a logo.
    for name in ("pages", "sources", "components", "static"):
        if name != "static" or (DASHBOARD / name).is_dir():
            shutil.copytree(DASHBOARD / name, site / name)
    for name in ("evidence.config.yaml", "package.json", "package-lock.json", ".npmrc"):
        shutil.copy(DASHBOARD / name, site / name)
    (site / "node_modules").symlink_to(DASHBOARD / "node_modules")
    if change_page:
        for name in [page] if isinstance(page, str) else page:
            file = site / "pages" / name
            file.write_text(change_page(file.read_text(encoding="utf-8")), encoding="utf-8")
    home = folder / "home"
    home.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "SEND_ANONYMOUS_USAGE_STATS": "no",
        "npm_config_offline": "true",
        "EVIDENCE_SOURCE__backtrack__filename": os.path.relpath(
            warehouse, site / "sources" / "backtrack"
        ),
    }
    for step in (["sources", "--strict"], ["build:strict"]):
        result = subprocess.run(
            [str(site / "node_modules" / ".bin" / "evidence"), *step],
            cwd=site,
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            break
    return result, site / "build"


# The four pages the header links to, in order, and the one that is marked on each page: a
# detail page has no link of its own and is marked under Charts.
HEADER_LINKS = [
    ("/", "Overview"),
    ("/charts/", "Charts"),
    ("/habits/", "Habits"),
    ("/data-health/", "Data health"),
]
MARKED = {
    "": "Overview",
    "charts": "Charts",
    "habits": "Habits",
    "data-health": "Data health",
    "artist": "Charts",
    "song": "Charts",
    "playlist": "Charts",
}


def frame_problems(html, route, last_day):
    """What is wrong with the frame round a built page. Empty when it is ours and whole.

    Evidence's template has a layout of its own. If dashboard/pages/+layout.svelte or the
    components did not reach a build, the build would still pass, in Evidence's look.
    `last_day` is the day as the header writes it: "8 November 2026".
    """
    problems = []
    head, body = html.split("</head>", 1)
    headers = re.findall(r'<header class="site-header[^"]*">(.*?)</header>', body, re.DOTALL)
    if len(headers) != 1:
        problems.append(f"{len(headers)} headers of ours, not one")
    for header in headers:
        links = [
            (href, re.sub(r"<[^>]+>|\s+", " ", text).strip(), 'aria-current="page"' in rest)
            for href, rest, text in re.findall(
                r'<a [^>]*?href="([^"]*)"([^>]*)>(.*?)</a>', header, re.DOTALL
            )
        ]
        wanted = [(href, label, label == MARKED[route]) for href, label in HEADER_LINKS]
        if links != [("/", "Backtrack", False), *wanted]:
            problems.append(f"the header's links are {links}")
        if f">Data to {last_day}</p>" not in header:
            problems.append("the header does not say the last day")
    if head.count('<meta name="referrer" content="no-referrer"') != 1 or 'name="referrer"' in body:
        problems.append("the no-referrer tag is not in the head once")
    if body.count('src="/spotify-logo.svg"') != 1:
        problems.append("Spotify's logo is not under the page once")
    for theirs in ("Built with Evidence", "On this page", "<aside", "evidence.dev"):
        if theirs in body:
            problems.append(f"Evidence's own frame is there: {theirs}")
    return problems


def built_text(build, page=""):
    """What a built page says, with its tags taken out."""
    html = (build / page / "index.html").read_text(encoding="utf-8")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
