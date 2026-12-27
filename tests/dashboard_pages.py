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
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "dashboard"
SOURCES = DASHBOARD / "sources" / "backtrack"
PAGES = DASHBOARD / "pages"

# The session time zones a query is tried under. CI is in UTC and the laptop in Auckland,
# and a test that only tried one of them could pass by accident.
ZONES = ["UTC", "Pacific/Auckland", "America/Los_Angeles"]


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


def crafted_warehouse(
    plays: list[Play],
    last_day: str,
    *,
    artists: dict[str, list[str]] | None = None,
    artist_names: dict[str, str] | None = None,
    track_names: dict[str, str | None] | None = None,
    playlists: dict[str, str | None] | None = None,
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
    `track_names`. A session is one day's plays unless a play names its own:
    it belongs to its first play's day, and `tracks_played` is how many of its plays count.
    `mart_track_first_play` is each track's first counted play.
    """
    artists = artists or {}
    artist_names = artist_names or {}
    track_names = track_names or {}
    playlists = playlists or {}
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
    for position, play in enumerate(plays):
        day = date.fromisoformat(play.day)
        played_at = datetime(day.year, day.month, day.day, play.hour, tzinfo=UTC) + timedelta(
            seconds=position
        )
        context = play.context or ("playlist" if play.playlist else None)
        con.execute(
            "insert into marts.fct_plays values (1, ?, ?, ?, ?, null, ?, ?, null, ?, 'export', "
            "?, ?, null, ?)",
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
            ],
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
    known_artists = set()
    for track in sorted({play.track for play in plays}):
        name = track_names.get(track, track.replace("-", " ").title())
        con.execute(
            "insert into marts.dim_track values (?, ?, null, ?, null, null)",
            [track, f"spotify:track:{track}", name],
        )
        for position, artist in enumerate(artists.get(track, [f"{track}-artist"])):
            con.execute(
                "insert into marts.bridge_track_artist values (?, ?, ?)", [track, artist, position]
            )
            if artist not in known_artists:
                known_artists.add(artist)
                con.execute(
                    "insert into marts.dim_artist values (?, ?)",
                    [artist, artist_names.get(artist, artist.replace("-", " ").title())],
                )

    con.execute(
        "create table marts.dim_playlist (playlist_id varchar, playlist_name varchar, "
        "description varchar, owner_name varchar, is_public boolean, is_collaborative boolean, "
        "image_url varchar, last_fetched_at timestamptz)"
    )
    for playlist in sorted({play.playlist for play in plays if play.playlist}):
        con.execute(
            "insert into marts.dim_playlist values (?, ?, null, null, null, null, null, null)",
            [playlist, playlists.get(playlist, playlist.replace("-", " ").title())],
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
    return con


def source_queries() -> dict[str, str]:
    """Every source query, by its file's name: the name a page reads it under."""
    return {path.stem: path.read_text(encoding="utf-8") for path in sorted(SOURCES.glob("*.sql"))}


def load_sources(con: duckdb.DuckDBPyConnection) -> duckdb.DuckDBPyConnection:
    """Run every source query on the warehouse and keep its rows as `backtrack.<name>`.

    This is Evidence's source step. Each query must work on `marts` alone. Evidence saves
    every number as a double, whatever the warehouse called it, so the same is done here:
    a page that glues a whole number into a sentence must make it one again, or the
    browser shows "7.0 days".
    """
    con.execute("create schema if not exists backtrack")
    for name, sql in source_queries().items():
        con.execute(f"create or replace table backtrack.{name} as {sql}")
        columns = con.execute(f"describe backtrack.{name}").fetchall()
        as_saved = ", ".join(
            f'cast("{column}" as double) as "{column}"' if _is_a_number(kind) else f'"{column}"'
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


def compiled(queries: dict[str, str], name: str, inputs: dict[str, object]) -> str:
    """One page query as the browser runs it.

    Evidence puts another query's whole text, in brackets, where `${its_name}` stands, and
    a picker's value where `${inputs...}` stands. An input the test did not give is an
    error here: in the browser a query with an unset input never runs.
    """

    def another_query(match: re.Match) -> str:
        return f"({compiled(queries, match.group(1), inputs)})"

    def a_value(match: re.Match) -> str:
        return str(inputs[match.group(1)])

    sql = re.sub(r"\$\{(\w+)\}", another_query, queries[name])
    return re.sub(r"\$\{inputs\.([\w.]+)\}", a_value, sql)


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
    grain: str = "day",
) -> dict[str, object]:
    """The pickers' values as a page's queries read them: `${inputs.period}` and so on.

    The two ends of a custom range are typed, and Evidence's text box doubles every single
    quote in what was typed before it puts it in a query (`replaceAll("'", "''")` in its
    TextInput component, unless the box is marked `unsafe`, which the page's are not). The
    same is done here. Without it a typed quote would end the text in this harness and
    break the query, which it does not do in the browser.
    """
    return {
        "period": period,
        "month.value": month,
        "custom_from": custom_from.replace("'", "''"),
        "custom_to": custom_to.replace("'", "''"),
        "grain": grain,
    }
