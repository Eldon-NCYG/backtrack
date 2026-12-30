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
"""

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest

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
        "image_url varchar, last_fetched_at timestamptz)"
    )
    for playlist in sorted({play.playlist for play in plays if play.playlist}):
        con.execute(
            "insert into marts.dim_playlist values (?, ?, null, ?, null, null, ?, null)",
            [
                playlist,
                playlists.get(playlist, playlist.replace("-", " ").title()),
                playlist_owners.get(playlist),
                covers.get(playlist),
            ],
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


def compiled(queries: dict[str, str], name: str, inputs: dict[str, object]) -> str:
    """One page query as the browser runs it.

    Evidence puts another query's whole text, in brackets, where `${its_name}` stands, and
    a picker's value where `${inputs...}` stands. An input the test did not give is an
    error here: in the browser a query with an unset input never runs. A detail page's
    `ADDRESS` is filled in the same way, from `asked` or `not_read`.
    """

    def another_query(match: re.Match) -> str:
        return f"({compiled(queries, match.group(1), inputs)})"

    def a_value(match: re.Match) -> str:
        return str(inputs[match.group(1)])

    sql = queries[name]
    if ADDRESS in sql:
        sql = sql.replace(ADDRESS, str(inputs["address"]))
    sql = re.sub(r"\$\{(\w+)\}", another_query, sql)
    return re.sub(r"\$\{inputs\.([\w.]+)\}", a_value, sql)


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
    grain: str = "day",
    tab: str = "songs",
) -> dict[str, object]:
    """The pickers' values as a page's queries read them: `${inputs.period}` and so on.

    The two ends of a custom range are typed, and Evidence's text box doubles every single
    quote in what was typed before it puts it in a query (`replaceAll("'", "''")` in its
    TextInput component, unless the box is marked `unsafe`, which the page's are not). The
    same is done here. Without it a typed quote would end the text in this harness and
    break the query, which it does not do in the browser.

    `tab` is the Charts page's own picker: which kind its three cards rank.
    """
    return {
        "period": period,
        "month.value": month,
        "custom_from": custom_from.replace("'", "''"),
        "custom_to": custom_to.replace("'", "''"),
        "grain": grain,
        "tab": tab,
    }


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


# The real builds, with Evidence itself, on crafted warehouses. They need Node and the
# installed packages (`make dashboard-build` installs them), so they run on the laptop and
# are skipped in CI's `test` job, which has neither. CI's `dashboard` job builds the site
# from the default fake data.
EVIDENCE = DASHBOARD / "node_modules" / ".bin" / "evidence"
needs_node = pytest.mark.skipif(
    not EVIDENCE.exists() or shutil.which("node") is None,
    reason="needs Node and dashboard/node_modules: run `make dashboard-build` once",
)
# What Evidence prints when a page's query fails, as the Makefile has it: the text
# `make dashboard-build` looks for in the build's output.
(QUERY_FAILED,) = re.findall(
    r"^QUERY_FAILED := (.+)$", (ROOT / "Makefile").read_text(encoding="utf-8"), re.MULTILINE
)


def strict_build(folder, plays, last_day, *, change_page=None, page="index.md", **more):
    """`evidence sources --strict` then `evidence build:strict`, as the Makefile runs them.

    The dashboard's own files are copied to `folder`, with the installed packages linked
    in, and the warehouse is a crafted one in a file beside them. `change_page` is handed
    the text of `page` and gives the text to build in its place.
    """
    warehouse = folder / "listening.duckdb"
    crafted_warehouse(plays, last_day, path=warehouse, **more).close()
    return build_site(folder, warehouse, change_page=change_page, page=page)


def build_site(folder, warehouse, *, change_page=None, page="index.md"):
    """The two steps of `strict_build`, on a warehouse that is already a file."""
    site = folder / "dashboard"
    site.mkdir()
    for name in ("pages", "sources"):
        shutil.copytree(DASHBOARD / name, site / name)
    for name in ("evidence.config.yaml", "package.json", "package-lock.json", ".npmrc"):
        shutil.copy(DASHBOARD / name, site / name)
    (site / "node_modules").symlink_to(DASHBOARD / "node_modules")
    if change_page:
        file = site / "pages" / page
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


def built_text(build, page=""):
    """What a built page says, with its tags taken out."""
    html = (build / page / "index.html").read_text(encoding="utf-8")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
