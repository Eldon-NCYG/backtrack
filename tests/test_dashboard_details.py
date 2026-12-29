"""What the dashboard's detail pages count: an artist's page, a song's and a playlist's.

As in tests/test_dashboard_pages.py, each test makes a small warehouse of plays whose
answer is worked out by hand, runs the source queries on it, then runs the page's own
queries with the page's address filled in: the ID it asks for, or none. Every test that
involves a day runs under three session time zones.

None of this needs Node. The real builds at the end do, and are skipped without it.
"""

import json
import os
import re
import shutil
import subprocess
import time
from html import escape
from urllib.parse import parse_qs, quote, unquote, urlsplit

import duckdb
import pytest
from dashboard_pages import (
    ADDRESS,
    PAGES,
    QUERY_BLOCK,
    QUERY_FAILED,
    ROOT,
    WARNING_BLOCK,
    ZONES,
    Play,
    asked,
    bare_figures,
    build_site,
    built_text,
    compiled,
    crafted_warehouse,
    load_sources,
    needs_node,
    not_read,
    page_queries,
    picked,
    run_page_query,
    strict_build,
)
from test_dashboard import COVER_LINK, Table, _reads
from test_dashboard_charts import LONG_PLAYS, PERIODS, long_history

ARTIST = "artist.md"
SONG = "song.md"
PLAYLIST = "playlist.md"
DETAILS = [ARTIST, SONG, PLAYLIST]
CHARTS = "charts.md"
# What each page is about, and the picker's query: the list of everything that has a page.
KIND = {ARTIST: "artist", SONG: "song", PLAYLIST: "playlist"}
PICKER = {ARTIST: "artists", SONG: "songs", PLAYLIST: "playlists"}
ID_COLUMN = {ARTIST: "artist_id", SONG: "track_id", PLAYLIST: "playlist_id"}


@pytest.fixture(params=ZONES)
def zone(request):
    return request.param


def _page_text(page):
    return (PAGES / page).read_text(encoding="utf-8")


def _q(con, page, name, item_id=""):
    return run_page_query(con, page, name, asked(item_id))


def _one(con, page, name, item_id=""):
    (row,) = _q(con, page, name, item_id)
    return row


# One small history, worked out by hand below.
#
# The songs: Alpha, Beta and Gamma are Ada's, and Gamma features Bob. Zed (b1) is Bob's and
# features Ada. The other Zed (c1) is by `cy`, whose name is "Bob" too, and features Fay.
# Old is Dee's. `n1` has no name, no artist and no album. `e1` is Eve's and never counts.
#
# The first sync day is 2 March: the first play that says where it was started from, which
# is a play that does not count.
#
# Three items end on a play that does not count, a skip: Old on 20 March (its one counted
# play is in January, before the first sync day), the first Zed (b1) on 25 March from the
# playlist `mine`, which never had a counted play of it, and so Dee, the first Bob and
# `mine` too. A skip is not a play: no figure on any page moves for one.
LAST_DAY = "2026-03-31"
PLAYS = [
    Play("2026-01-05", "a1", counted=False),
    Play("2026-01-10", "old1"),
    Play("2026-01-31", "a1"),
    Play("2026-02-01", "a1"),
    Play("2026-02-01", "a2"),
    Play("2026-02-28", "a2"),
    Play("2026-03-01", "a3"),
    Play("2026-03-02", "e1", counted=False, context="album"),
    Play("2026-03-03", "a1", playlist="mine"),
    Play("2026-03-03", "a2", playlist="made"),
    Play("2026-03-03", "b1", context="album"),
    Play("2026-03-04", "a1", playlist="mine"),
    Play("2026-03-04", "a1", context="artist"),
    Play("2026-03-04", "a3"),
    Play("2026-03-04", "a1", context="album"),
    Play("2026-03-04", "a1", counted=False, playlist="mine"),
    Play("2026-03-04", "e1", counted=False, playlist="unplayed"),
    Play("2026-03-20", "old1", counted=False, context="album"),
    Play("2026-03-25", "b1", counted=False, playlist="mine"),
    Play("2026-03-31", "c1", context="album"),
    Play("2026-03-31", "n1"),
]
CATALOGUE = {
    "artists": {
        "a1": ["ada"],
        "a2": ["ada"],
        "a3": ["ada", "bob"],
        "b1": ["bob", "ada"],
        "c1": ["cy", "fay"],
        "n1": [],
        "old1": ["dee"],
        "e1": ["eve"],
    },
    "artist_names": {"cy": "Bob"},
    "track_names": {
        "a1": "Alpha",
        "a2": "Beta",
        "a3": "Gamma",
        "b1": "Zed",
        "c1": "Zed",
        "n1": None,
        "old1": "Old",
    },
    "albums": {
        "a1": "night",
        "a2": "night",
        "a3": "comp",
        "b1": "comp",
        "c1": "cy-album",
        "n1": None,
        "old1": "old-album",
        "e1": "e-album",
    },
    "album_artists": {"night": ["ada"], "comp": ["various"]},
    "covers": {
        "night": "https://img.example/night",
        "comp": "https://img.example/comp",
        "cy-album": None,
        "mine": "https://img.example/mine",
    },
    "playlists": {"made": None},
    "playlist_owners": {"mine": "Me"},
}
# The counted plays: Alpha 6, Beta 3, Gamma 2, and one each of the two Zeds, Old and `n1`.
COUNTED = 15
# Of those, the ones from 2 March on: 3 on the 3rd, 4 on the 4th and 2 on the 31st.
COUNTED_SINCE_THE_SYNC = 9


def _site(zone, plays=PLAYS, last_day=LAST_DAY, **more):
    """The source queries' rows for a crafted warehouse, ready for a page query."""
    return load_sources(
        crafted_warehouse(plays, last_day, time_zone=zone, **{**CATALOGUE, **more})
    )


# The address: read in one place, and nothing drawn until every part is for it.


def test_each_page_reads_its_address_in_one_place():
    for page in DETAILS:
        text = _page_text(page)
        queries = page_queries(page)
        # The one piece of JavaScript, once, in the `asked` query: the page's whole text
        # holds nothing else of the browser's.
        assert text.count(ADDRESS) == 1, page
        assert queries["asked"].count(ADDRESS) == 1, page
        without = text.replace(ADDRESS, "")
        for word in ("$page", "_mounted", "searchParams", "browser &&", "window", "location"):
            assert word not in without, f"{page}: {word}"
        assert "<script" not in text, page
        # Any other `${...}` on the page is another query's name, or what the text box
        # over the list holds.
        assert set(re.findall(r"\$\{[^}]*\}", without)) <= {
            f"${{{name}}}" for name in queries
        } | {"${inputs.find}"}, page
        # Only `chosen` reads `asked`, and whatever shows the item reads `chosen`: how the
        # ID arrives can change in that one query and nowhere else.
        readers = {name for name, sql in queries.items() if "${asked}" in sql}
        assert readers == {"chosen"}, page


# What each address means: the query string as the browser has it, and the ID it asks for
# once the page has read it. The percent codes are the browser's to undo; a NUL is read as
# a space; an address with no `id`, or an empty one, asks for nothing.
ADDRESSES = [
    ("?id=ada", "ada"),
    ("?id=it%27s", "it's"),
    ("?id=x'%20or%20''='", "x' or ''='"),
    ("?id=%3Cb%20onclick%3Dalert(1)%3E%22%26", '<b onclick=alert(1)>"&'),
    ("?id=100%25", "100%"),
    ("?id=%2525", "%25"),
    ("?id=t%00b", "t b"),
    ("?id=%00", " "),
    ("?id=", ""),
    ("", ""),
    ("?other=ada", ""),
]
RUN_ADDRESS = """
const {query, searches} = JSON.parse(require('fs').readFileSync(0, 'utf8'));
// Evidence puts a page's query in a template literal: its ${...} are JavaScript.
const fill = new Function('_mounted', '$page', 'return `' + query + '`;');
const page = (search) => ({url: new URL('http://site.test/song/' + search)});
const out = {
    unread: fill(false, page('?id=ada')),
    read: searches.map((search) => fill(true, page(search))),
};
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node to run the page's own JS")
def test_the_pages_own_expression_turns_each_address_into_the_query_the_tests_run(zone):
    # The other tests fill the address in with `asked`, a copy in Python of what the page's
    # one piece of JavaScript does. Here that JavaScript itself is run, in Node, as the
    # browser runs it: the `asked` query's text as a template literal, with a page whose
    # address is each of the ones above. The text it gives is the text `asked` gives, and
    # the query it makes gives the stamp for the ID the address means.
    con = _site(zone)
    for page in DETAILS:
        query = page_queries(page)["asked"]
        assert "`" not in query and "\\" not in query, page
        # The query's text on each side of its one `${...}`, whatever that holds: what the
        # expression gives is checked by running it, not by its wording.
        before, after = re.fullmatch(r"(.*')\$\{.*\}(' as stamp\n?)", query, re.DOTALL).groups()
        ran = subprocess.run(
            ["node", "-e", RUN_ADDRESS],
            input=json.dumps({"query": query, "searches": [search for search, _ in ADDRESSES]}),
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(ran.stdout)
        # Until the page is up the stamp is empty, whatever the address.
        assert out["unread"] == before + not_read()["address"] + after, page
        assert con.execute(out["unread"]).fetchall() == [("",)], page
        for (search, item), sql in zip(ADDRESSES, out["read"], strict=True):
            assert sql == before + asked(item)["address"] + after, (page, search)
            assert "\0" not in sql, (page, search)
            assert con.execute(sql).fetchall() == [("id=" + item,)], (page, search)


def test_the_stamp_is_empty_until_the_address_is_read_and_a_quote_cannot_end_it(zone):
    con = _site(zone)
    for page in DETAILS:
        assert run_page_query(con, page, "asked", not_read()) == [{"stamp": ""}]
        assert _q(con, page, "asked") == [{"stamp": "id="}]
        assert _q(con, page, "asked", "ada") == [{"stamp": "id=ada"}]
        # A quote in the address is doubled before it reaches the query, as the page does
        # it: it stays inside the text, and the ID is one nothing has.
        assert _q(con, page, "asked", "it's") == [{"stamp": "id=it's"}]
        assert _one(con, page, "chosen", "x' or ''='")["state"] == "missing"
    # The page's own expression doubles the quote, in the address's text and nowhere else.
    assert """.replaceAll("'", "''")""" in ADDRESS
    assert asked("it's")["address"] == "id=it''s"
    # The browser's DuckDB cannot take a NUL inside a query: every query of the page would
    # fail and the page would have nothing to say. The expression reads a NUL as a space,
    # which no ID has either, so such an address is "not found" like any unknown ID.
    assert ADDRESS.endswith(
        """.replaceAll("'", "''").replaceAll(String.fromCharCode(0), ' ') : ''}"""
    )
    assert asked("a\0b'\0")["address"] == "id=a b'' "
    for page in DETAILS:
        for odd in ("\0", "ada\0", "\0'\0"):
            assert "\0" not in compiled(page_queries(page), "chosen", asked(odd)), page
            row = _one(con, page, "chosen", odd)
            assert row["state"] == "missing" and row["note"].startswith("Not found: no "), page


# The wrapper that keeps a page's figures out of sight until they are for its address. The
# built page holds the most played item's rows, and a link can ask for another: nothing
# is drawn until `chosen` has read the address and every query drawn inside has the same
# stamp.
#
# A query that failed in the browser has no rows and so no stamp: waiting for one would
# leave the page blank for good, with Evidence's own error out of sight inside. So a query
# that has failed counts as settled, and `chosen` failing opens the wrapper by itself:
# the error then shows where the query is drawn.
def _wrapper(*queries):
    settled = " && ".join(
        f"({query}.error || {query}[0]?.stamp === chosen[0].stamp)" for query in queries
    )
    return (
        "<div style=\"display: {chosen.error || (chosen[0]?.stamp && "
        f"(chosen[0].state !== 'found' || ({settled}))) ? 'contents' : 'none'}}\">"
    )


WRAPPERS = {
    ARTIST: _wrapper("figures", "months", "songs", "place_state", "places"),
    SONG: _wrapper("figures", "months", "place_state", "places"),
    PLAYLIST: _wrapper("figures", "months", "songs"),
}
STAMPED = {
    ARTIST: ["chosen", "figures", "months", "songs", "place_state", "places"],
    SONG: ["chosen", "figures", "months", "place_state", "places"],
    PLAYLIST: ["chosen", "figures", "months", "songs"],
}
MOST_PLAYED = {ARTIST: "ada", SONG: "a1", PLAYLIST: "mine"}
ANOTHER = {ARTIST: "dee", SONG: "old1", PLAYLIST: "made"}


def test_a_failed_query_opens_the_wrapper_and_no_other_word_of_script_is_on_the_page():
    for page in DETAILS:
        wrapper = WRAPPERS[page]
        # `chosen` and each query the wrapper waits for is asked whether it failed, once.
        assert re.findall(r"(\w+)\.error", wrapper) == ["chosen", *STAMPED[page][1:]], page
        # Nowhere else does the page ask: a failed query is drawn by the stock component
        # that reads it, which shows Evidence's own error.
        assert ".error" not in _page_text(page).replace(wrapper, ""), page
        # What the page's own braces hold, wrapper aside: a state, a cover, a link.
        rest = _drawn(page).replace(wrapper, "")
        braces = set(re.findall(r"\{[#@:/]?[^{}\n]*\[0\][^{}\n]*\}", rest))
        assert braces <= {
            # The warning every page holds, above the freshness line.
            "{#if build_warning[0]?.failed > 0}",
            "{#if chosen[0]?.state === 'found'}",
            "{@html figures[0]?.cover ?? ''}",
            "{figures[0]?.artist_link}",
            "{#if place_state[0]?.state === 'never' || place_state[0]?.state === 'before'}",
            "{#if place_state[0]?.state === 'partly'}",
        }, page


def test_nothing_of_an_item_is_drawn_outside_the_wrapper(zone):
    for page in DETAILS:
        text = _page_text(page)
        assert text.count(WRAPPERS[page]) == 1, page
        before, rest = text.split(WRAPPERS[page] + "\n", 1)
        inside, after = rest.split("\n</div>\n", 1)
        drawn = r"(?:data=\{|\{#if |\{@html )(\w+)"
        # Inside, every query that is drawn is `chosen` or one the wrapper waits for.
        assert set(re.findall(drawn, inside)) == set(STAMPED[page]), page
        # Outside it only the warning, the day the data ends and the list are drawn: none
        # depends on the address, so the rows saved at build time are theirs for any
        # address. The warning is above the wrapper, so it shows with an item and without.
        assert set(re.findall(drawn, before.split("```")[-1] + after)) == {
            "build_warning",
            "freshness",
            "matches",
        }, page
        assert before.split("```")[-1] == (
            f"\n\n{WARNING_BLOCK}\nData as of <Value data={{freshness}} column=last_day_long />"
            "\n\n"
        ), page
        for name in ("build_warning", "freshness", PICKER[page], "matches"):
            sql = compiled(page_queries(page), name, {"find": ""})
            assert "stamp" not in sql, f"{page}: {name}"

    # Every row of every query drawn inside carries the stamp it was run with: empty while
    # the site is built, and the address's own after. Each has a row to carry it whenever
    # there is an item to show, so the wrapper never waits for a query with no rows.
    con = _site(zone)
    for page in DETAILS:
        for name in STAMPED[page]:
            built = run_page_query(con, page, name, not_read())
            assert built and {row["stamp"] for row in built} == {""}, f"{page}: {name}"
            for item in ("", MOST_PLAYED[page], ANOTHER[page]):
                rows = _q(con, page, name, item)
                assert rows and {row["stamp"] for row in rows} == {f"id={item}"}, (page, name)
    # The rows the site is built with are the most played item's: what the address with
    # no ID shows, so a page opened with none needs no other rows.
    for page in DETAILS:
        built = run_page_query(con, page, "chosen", not_read())[0]
        assert built[ID_COLUMN[page]] == MOST_PLAYED[page]
        assert {**built, "stamp": "id="} == _one(con, page, "chosen")


FIND_BOX = {
    ARTIST: '<TextInput name=find title="Find an artist" placeholder="Part of a name" '
    'defaultValue="" />',
    SONG: '<TextInput name=find title="Find a song" placeholder="Part of a name" '
    'defaultValue="" />',
    PLAYLIST: '<TextInput name=find title="Find a playlist" placeholder="Part of a name" '
    'defaultValue="" />',
}


def test_the_pages_are_not_in_the_nav_and_have_no_picker_of_a_period():
    titles = {ARTIST: "Artist", SONG: "Song", PLAYLIST: "Playlist"}
    for page in DETAILS:
        _, front, body = _page_text(page).split("---\n", 2)
        assert dict(line.split(": ", 1) for line in front.splitlines()) == {
            "title": titles[page],
            "sidebar_link": "false",
        }
        # Everything on the page is all time: no period and no grain to pick. The one
        # input is the text box over the list, and only the list's query reads it.
        for word in ("ButtonGroup", "Dropdown", "${period}"):
            assert word not in body, f"{page}: {word}"
        assert re.findall(r"<TextInput [^>]*>", body) == [FIND_BOX[page]], page
        assert re.findall(r"inputs\.[\w.]*", body) == ["inputs.find"], page
        queries = page_queries(page)
        assert [name for name, sql in queries.items() if "inputs." in sql] == ["matches"]
        assert queries["matches"].count("'${inputs.find}'") == 1, page


# The list under each page: a stock table whose name column is a link.
LISTS = {
    ARTIST: (
        '<DataTable data={matches} rows=10 downloadable=false sortable=false '
        'emptySet=pass emptyMessage="No artist to list.">\n'
        '    <Column id=place title="#" align=left fmt=num0 />\n'
        '    <Column id=link title="Artist" contentType=link linkLabel=artist_name '
        'wrap=true />\n'
        '    <Column id=plays title="Plays" fmt=num0 />\n'
        '</DataTable>'
    ),
    SONG: (
        '<DataTable data={matches} rows=10 downloadable=false sortable=false '
        'emptySet=pass emptyMessage="No song to list.">\n'
        '    <Column id=place title="#" align=left fmt=num0 />\n'
        '    <Column id=link title="Song" contentType=link linkLabel=name wrap=true />\n'
        '    <Column id=artist title="By" wrap=true />\n'
        '    <Column id=plays title="Plays" fmt=num0 />\n'
        '</DataTable>'
    ),
    PLAYLIST: (
        '<DataTable data={matches} rows=10 downloadable=false sortable=false '
        'emptySet=pass emptyMessage="No playlist to list.">\n'
        '    <Column id=place title="#" align=left fmt=num0 />\n'
        '    <Column id=link title="Playlist" contentType=link linkLabel=name '
        'wrap=true />\n'
        '    <Column id=owner title="By" wrap=true />\n'
        '    <Column id=plays title="Plays" fmt=num0 />\n'
        '</DataTable>'
    ),
}


# What each page draws for an item, between its wrapper's two tags, line by line.
PLACES_DRAWN = [
    "## Where the plays start",
    "",
    "{#if place_state[0]?.state === 'never' || place_state[0]?.state === 'before'}",
    "",
    "<Value data={place_state} column=note />",
    "",
    "{:else}",
    "",
    (
        '<DataTable data={places} rows=all downloadable=false sortable=false emptySet=pass '
        'emptyMessage="No plays to count.">'
    ),
    '    <Column id=started_from title="Started from" wrap=true />',
    '    <Column id=kind title="Kind" />',
    '    <Column id=plays title="Plays" fmt=num0 />',
    '    <Column id=share title="Share" fmt=pct1 />',
    "</DataTable>",
    "",
    "{#if place_state[0]?.state === 'partly'}",
    "",
    "<Value data={place_state} column=note />",
    "",
    "{/if}",
    "",
    (
        'Spotify gives no starting place for Liked Songs, radio, search or the queue, so those '
        'plays are under "Not recorded".'
    ),
    "",
    "{/if}",
    "",
]
GONE_DRAWN = [
    "{:else}",
    "",
    "<Value data={chosen} column=note />",
    "",
    "[Back to Charts](/charts/)",
    "",
    "{/if}",
]
DRAWN = {
    ARTIST: [
        "{#if chosen[0]?.state === 'found'}",
        "",
        "## <Value data={chosen} column=artist_name />",
        "",
        "{@html figures[0]?.cover ?? ''}",
        "",
        (
            "First played on <Value data={figures} column=first_day_label /> and last played on "
            "<Value data={figures} column=last_day_label />. Every figure is for all time and "
            "counts plays in New Zealand days: a skipped or a short play is not one, and a play is "
            "the artist's when they are the primary artist of its song."
        ),
        "",
        (
            '<BigValue data={figures} value=plays title="Plays, all time" fmt=num0 '
            'comparison=share_note comparisonDelta=false comparisonTitle="" />'
        ),
        (
            '<BigValue data={figures} value=rank title="Rank, all time" comparison=rank_note '
            'comparisonDelta=false comparisonTitle="" />'
        ),
        '<BigValue data={figures} value=songs title="Different songs played" fmt=num0 />',
        (
            '<BigValue data={figures} value=top_month title="Most played month" '
            'comparison=top_month_note comparisonDelta=false comparisonTitle="" />'
        ),
        "",
        "## Plays per month",
        "",
        (
            '<BarChart data={months} x=month_label y=plays sort=false showAllXAxisLabels=false '
            'title="Plays per month, all time" yAxisTitle="Plays" yFmt=num0 '
            'echartsOptions={{yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to '
            'show." />'
        ),
        "",
        "## Most played songs",
        "",
        "The 7 most played. A tie goes to the name that sorts first.",
        "",
        (
            '<DataTable data={songs} rows=7 downloadable=false sortable=false emptySet=pass '
            'emptyMessage="No songs to show.">'
        ),
        '    <Column id=place title="#" align=left fmt=num0 />',
        '    <Column id=cover title="Cover" contentType=html />',
        '    <Column id=link title="Song" contentType=link linkLabel=name wrap=true />',
        '    <Column id=album title="Album" wrap=true />',
        '    <Column id=first_day_label title="First played" />',
        '    <Column id=plays title="Plays" fmt=num0 />',
        "</DataTable>",
        "",
        *PLACES_DRAWN,
        *GONE_DRAWN,
    ],
    SONG: [
        "{#if chosen[0]?.state === 'found'}",
        "",
        "## <Value data={chosen} column=name />",
        "",
        "{@html figures[0]?.cover ?? ''}",
        "",
        (
            "On the album <Value data={figures} column=album />. First played on <Value "
            "data={figures} column=first_day_label /> and last played on <Value data={figures} "
            "column=last_day_label />. Every figure is for all time and counts plays in New "
            "Zealand days: a skipped or a short play is not one."
        ),
        "",
        '<BigValue data={figures} value=artist title="Artist" link={figures[0]?.artist_link} />',
        (
            '<BigValue data={figures} value=plays title="Plays, all time" fmt=num0 '
            'comparison=share_note comparisonDelta=false comparisonTitle="" />'
        ),
        (
            '<BigValue data={figures} value=rank title="Rank, all time" comparison=rank_note '
            'comparisonDelta=false comparisonTitle="" />'
        ),
        (
            '<BigValue data={figures} value=top_month title="Most played month" '
            'comparison=top_month_note comparisonDelta=false comparisonTitle="" />'
        ),
        "",
        "## Plays per month",
        "",
        (
            '<BarChart data={months} x=month_label y=plays sort=false showAllXAxisLabels=false '
            'title="Plays per month, all time" yAxisTitle="Plays" yFmt=num0 '
            'echartsOptions={{yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to '
            'show." />'
        ),
        "",
        *PLACES_DRAWN,
        *GONE_DRAWN,
    ],
    PLAYLIST: [
        "{#if chosen[0]?.state === 'found'}",
        "",
        "## <Value data={chosen} column=name />",
        "",
        "{@html figures[0]?.cover ?? ''}",
        "",
        (
            "<Value data={figures} column=owner_note /> <Value data={figures} column=since_note /> "
            "Every figure counts plays in New Zealand days: a skipped or a short play is not one, "
            "and a play is the playlist's when it was started from it."
        ),
        "",
        (
            '<BigValue data={figures} value=plays title="Plays, since the first sync" fmt=num0 '
            'comparison=share_note comparisonDelta=false comparisonTitle="" />'
        ),
        (
            '<BigValue data={figures} value=rank title="Rank, since the first sync" '
            'comparison=rank_note comparisonDelta=false comparisonTitle="" />'
        ),
        '<BigValue data={figures} value=songs title="Different songs played" fmt=num0 />',
        (
            '<BigValue data={figures} value=top_month title="Most played month" '
            'comparison=top_month_note comparisonDelta=false comparisonTitle="" />'
        ),
        "",
        "## Plays per month",
        "",
        (
            '<BarChart data={months} x=month_label y=plays sort=false showAllXAxisLabels=false '
            'title="Plays per month, since the first sync" yAxisTitle="Plays" yFmt=num0 '
            'echartsOptions={{yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to '
            'show." />'
        ),
        "",
        "## Most played songs",
        "",
        "The 7 most played from this playlist. A tie goes to the name that sorts first.",
        "",
        (
            '<DataTable data={songs} rows=7 downloadable=false sortable=false emptySet=pass '
            'emptyMessage="No songs to show.">'
        ),
        '    <Column id=place title="#" align=left fmt=num0 />',
        '    <Column id=cover title="Cover" contentType=html />',
        '    <Column id=link title="Song" contentType=link linkLabel=name wrap=true />',
        '    <Column id=artist title="By" wrap=true />',
        '    <Column id=plays title="Plays" fmt=num0 />',
        "</DataTable>",
        "",
        *GONE_DRAWN,
    ],
}

# The heading and the sentence over each page's list.
EVERY = {
    ARTIST: (
        "## Every artist",
        "Every artist with a counted play, most played first. Type part of a name to shorten "
        "the list, and pick a name to open that artist here.",
    ),
    SONG: (
        "## Every song",
        "Every song with a counted play, most played first. Type part of a song's or an "
        "artist's name to shorten the list, and pick a name to open that song here.",
    ),
    PLAYLIST: (
        "## Every playlist",
        "Every playlist a counted play was started from, most played first. Type part of a "
        "playlist's or an owner's name to shorten the list, and pick a name to open that "
        "playlist here.",
    ),
}


def _drawn(page):
    """What a page draws: its text after its last query."""
    return _page_text(page).rpartition("\n```\n")[2]


def test_what_each_page_draws_is_pinned_word_for_word():
    # Every card, every `<Value>`, the chart and every column, with the query and the
    # column each one reads, its title and its format. A card that shows another column
    # under its title, a column or a card that is gone, two days swapped: each is a line
    # that differs here. What the columns hold is worked out by hand in the tests below.
    for page in DETAILS:
        heading, sentence = EVERY[page]
        assert _drawn(page).split("\n") == [
            "",
            # The warning every page holds (tests/test_dashboard_pages.py).
            *WARNING_BLOCK.splitlines(),
            "",
            "Data as of <Value data={freshness} column=last_day_long />",
            "",
            WRAPPERS[page],
            "",
            *DRAWN[page],
            "",
            "</div>",
            "",
            heading,
            "",
            sentence,
            "",
            FIND_BOX[page],
            "",
            *LISTS[page].split("\n"),
            "",
        ], page


def test_every_column_a_page_draws_is_one_its_query_gives(zone):
    con = _site(zone)
    read_by_a_tag = r"<(?:Value|BigValue|BarChart|DataTable) data=\{(\w+)\}([^>]*)>"
    for page in DETAILS:
        drawn = _drawn(page)
        gives = {
            name: set(_q(con, page, name, MOST_PLAYED[page])[0])
            for name in page_queries(page)
            if name != "asked"
        }
        reads = set()
        for query, props in re.findall(read_by_a_tag, drawn):
            reads |= {
                (query, column)
                for column in re.findall(r" (?:column|value|comparison|x|y)=(\w+)", props)
            }
        tables = re.findall(r"<DataTable data=\{(\w+)\}[^>]*>\n(.*?)</DataTable>", drawn, re.DOTALL)
        for query, columns in tables:
            reads |= {
                (query, column) for column in re.findall(r" (?:id|linkLabel)=(\w+)", columns)
            }
        # What the page reads in its own braces: a state, a stamp, a cover, a link.
        reads |= set(re.findall(r"(\w+)\[0\]\??\.(\w+)", drawn))
        assert len(reads) > 20, page
        for query, column in sorted(reads):
            assert column in gives[query], f"{page}: {query}.{column}"
        # And no tag is left that names no query: each one that draws rows reads one.
        assert len(re.findall(r"<(?:Value|BigValue|BarChart|DataTable) ", drawn)) == len(
            re.findall(read_by_a_tag, drawn)
        ), page


def test_a_name_in_a_table_is_a_link_in_the_tables_own_flow():
    # The stock table can make each row a link (`link=`), and then writes a hidden link at
    # the end of the row, outside the box the table scrolls in: on a phone, a table wider
    # than the screen then makes the whole page scroll sideways. So a name is a link
    # column instead, which stays inside that box. The stock search box (`search=`) would
    # compare what is typed with the link's address too, so the list has a text box.
    for page in DETAILS:
        text = _page_text(page)
        for word in ("link=link", "search=", "openInNewTab"):
            assert word not in text, f"{page}: {word}"
        # The text box is right over the list it shortens.
        assert f"{FIND_BOX[page]}\n\n{LISTS[page]}\n" in text, page
        # Every table: no row link, and any link column shows a name.
        tables = re.findall(r"<DataTable ([^>]*)>\n(.*?)</DataTable>", text, re.DOTALL)
        assert tables, page
        for props, columns in tables:
            assert " link=" not in f" {props}", page
            assert "sortable=false" in props and "downloadable=false" in props, page
            for column in re.findall(r"<Column ([^>]*) />", columns):
                if "contentType=link" in column:
                    assert re.fullmatch(
                        r'id=link title="\w+" contentType=link linkLabel=(artist_name|name) '
                        r"wrap=true",
                        column,
                    ), f"{page}: {column}"
    # The songs of an artist and of a playlist are links to the song's page.
    for page in (ARTIST, PLAYLIST):
        assert (
            '<DataTable data={songs} rows=7 downloadable=false sortable=false emptySet=pass '
            'emptyMessage="No songs to show.">\n'
            '    <Column id=place title="#" align=left fmt=num0 />\n'
            '    <Column id=cover title="Cover" contentType=html />\n'
            '    <Column id=link title="Song" contentType=link linkLabel=name wrap=true />\n'
        ) in _page_text(page), page


def test_every_query_of_the_three_pages_is_one_this_file_runs():
    # A query added to a page with no test here would count unchecked.
    assert sorted(page_queries(ARTIST)) == [
        "artists",
        "asked",
        "build_warning",
        "chosen",
        "covers",
        "figures",
        "freshness",
        "matches",
        "months",
        "place_state",
        "places",
        "songs",
    ]
    assert sorted(page_queries(SONG)) == [
        "asked",
        "build_warning",
        "chosen",
        "covers",
        "figures",
        "freshness",
        "matches",
        "months",
        "place_state",
        "places",
        "songs",
    ]
    assert sorted(page_queries(PLAYLIST)) == [
        "asked",
        "build_warning",
        "chosen",
        "covers",
        "figures",
        "first_sync",
        "freshness",
        "matches",
        "months",
        "playlists",
        "songs",
    ]


# What gets a page.


def test_the_pickers_list_what_has_a_counted_play_and_nothing_else(zone):
    con = _site(zone)

    def listed(page):
        return [
            (row[ID_COLUMN[page]], row[name_column], row["place"], row["plays"], row["link"])
            for row in _q(con, page, PICKER[page])
        ]

    # Artists: the primary artist of a song with a counted play. Fay only features, Eve's
    # one song never counts, and the song with no artist is no artist's. Two artists are
    # called Bob: two rows, told apart by ID, and the tie goes to the ID.
    name_column = "artist_name"
    assert listed(ARTIST) == [
        ("ada", "Ada", 1, 11, "/artist/?id=ada"),
        ("bob", "Bob", 2, 1, "/artist/?id=bob"),
        ("cy", "Bob", 3, 1, "/artist/?id=cy"),
        ("dee", "Dee", 4, 1, "/artist/?id=dee"),
    ]
    # Songs: every song with a counted play, the one with no name and no artist included.
    name_column = "name"
    assert listed(SONG) == [
        ("a1", "Alpha", 1, 6, "/song/?id=a1"),
        ("a2", "Beta", 2, 3, "/song/?id=a2"),
        ("a3", "Gamma", 3, 2, "/song/?id=a3"),
        ("n1", "(no name)", 4, 1, "/song/?id=n1"),
        ("old1", "Old", 5, 1, "/song/?id=old1"),
        ("b1", "Zed", 6, 1, "/song/?id=b1"),
        ("c1", "Zed", 7, 1, "/song/?id=c1"),
    ]
    assert [row["artist"] for row in _q(con, SONG, "songs")] == [
        "Ada",
        "Ada",
        "Ada",
        "(no artist yet)",
        "Dee",
        "Bob",
        "Bob",
    ]
    # Playlists: each one a counted play was started from. `unplayed` has one play, which
    # does not count.
    assert listed(PLAYLIST) == [
        ("mine", "Mine", 1, 2, "/playlist/?id=mine"),
        ("made", "Spotify-made playlist", 2, 1, "/playlist/?id=made"),
    ]
    assert [row["owner"] for row in _q(con, PLAYLIST, "playlists")] == ["Me", None]

    # The list is the same whatever the address asks for, and before it is read.
    for page in DETAILS:
        rows = _q(con, page, PICKER[page])
        assert run_page_query(con, page, PICKER[page], not_read()) == rows
        assert _q(con, page, PICKER[page], "nope") == rows
        # With nothing typed the list under the page is all of it, in the same order.
        shown = _q(con, page, "matches")
        assert shown == [{column: row[column] for column in shown[0]} for row in rows], page
        assert run_page_query(con, page, "matches", not_read()) == shown
        assert _q(con, page, "matches", "nope") == shown
        # Everything in the list has a page, and nothing else does.
        for row in rows:
            assert _one(con, page, "chosen", row[ID_COLUMN[page]])["state"] == "found"
    assert _one(con, ARTIST, "chosen", "fay")["state"] == "missing"
    assert _one(con, ARTIST, "chosen", "eve")["state"] == "missing"
    assert _one(con, SONG, "chosen", "e1")["state"] == "missing"
    assert _one(con, PLAYLIST, "chosen", "unplayed")["state"] == "missing"


def _found(con, page, find):
    column = {ARTIST: "artist_name", SONG: "name", PLAYLIST: "name"}[page]
    return [row[column] for row in run_page_query(con, page, "matches", asked(find=find))]


def test_the_text_box_shortens_the_list_to_the_names_that_hold_what_was_typed(zone):
    con = _site(zone)
    everyone = ["Ada", "Bob", "Bob", "Dee"]
    assert _found(con, ARTIST, "") == everyone
    # Part of a name, in any case, with spaces around it.
    assert _found(con, ARTIST, "ad") == ["Ada"]
    assert _found(con, ARTIST, "  DA ") == ["Ada"]
    assert _found(con, ARTIST, "b") == ["Bob", "Bob"]
    assert _found(con, ARTIST, "e") == ["Dee"]
    assert _found(con, ARTIST, "nobody") == []
    # A `%` or a `_` is looked for as it is, and a quote cannot end the text.
    assert _found(con, ARTIST, "%") == []
    assert _found(con, ARTIST, "_") == []
    assert _found(con, ARTIST, "a_a") == []
    assert _found(con, ARTIST, "'") == []
    assert _found(con, ARTIST, "' or true or '") == []
    assert _found(con, ARTIST, "\\") == []
    # A song is found by its own name or its artist's, a playlist by its name or its
    # owner's, and one with no owner by its name.
    assert _found(con, SONG, "alp") == ["Alpha"]
    assert _found(con, SONG, "ada") == ["Alpha", "Beta", "Gamma"]
    assert _found(con, SONG, "(no") == ["(no name)"]
    assert _found(con, PLAYLIST, "min") == ["Mine"]
    assert _found(con, PLAYLIST, "me") == ["Mine"]
    assert _found(con, PLAYLIST, "m") == ["Mine", "Spotify-made playlist"]
    assert _found(con, PLAYLIST, "spotify-made") == ["Spotify-made playlist"]
    # The place and the plays are the whole list's: a shorter list renumbers nothing.
    (dee,) = run_page_query(con, ARTIST, "matches", asked(find="dee"))
    assert dee == {
        "place": 4,
        "artist_name": "Dee",
        "plays": 1,
        "link": "/artist/?id=dee",
    }
    # What is typed changes the list and nothing else on the page.
    for page in DETAILS:
        for name in page_queries(page):
            if name != "matches":
                assert run_page_query(con, page, name, asked(find="zz")) == _q(con, page, name)

    # Accents and names with a quote, a `%` or markup in them.
    marked = _site(
        zone,
        plays=[Play("2026-03-01", f"s{n}") for n in range(1, 6)],
        artists={f"s{n}": [f"r{n}"] for n in range(1, 6)},
        artist_names={
            "r1": "Åsa Ärtist",
            "r2": "It's \"us\"",
            "r3": "100% Pure",
            "r4": "<b>x</b>",
            "r5": "under_score",
        },
    )
    assert _found(marked, ARTIST, "asa art") == ["Åsa Ärtist"]
    assert _found(marked, ARTIST, "ÅSA") == ["Åsa Ärtist"]
    assert _found(marked, ARTIST, "t's") == ["It's \"us\""]
    assert _found(marked, ARTIST, '"us"') == ["It's \"us\""]
    assert _found(marked, ARTIST, "0%") == ["100% Pure"]
    assert _found(marked, ARTIST, "%") == ["100% Pure"]
    assert _found(marked, ARTIST, "_") == ["under_score"]
    assert _found(marked, ARTIST, "<b>") == ["<b>x</b>"]


def test_a_name_that_is_empty_shows_as_a_missing_one_does(zone):
    # Spotify does hand out a track with an empty name.
    con = _site(
        zone,
        plays=[Play("2026-03-01", "a1", playlist="mine"), Play("2026-03-02", "a2", playlist="p2")],
        artists={"a1": ["ada"], "a2": ["bob"]},
        artist_names={"ada": ""},
        track_names={"a1": "", "a2": "Beta"},
        playlists={"mine": "", "p2": None},
        playlist_owners={"mine": "", "p2": None},
    )
    # An empty name shows as a missing one does, on the page too.
    assert [row["artist_name"] for row in _q(con, ARTIST, "artists")] == ["(no name)", "Bob"]
    assert _one(con, ARTIST, "chosen", "ada")["artist_name"] == "(no name)"
    assert [(row["name"], row["artist"]) for row in _q(con, SONG, "songs")] == [
        ("(no name)", "(no name)"),
        ("Beta", "Bob"),
    ]
    assert [(row["name"], row["owner"]) for row in _q(con, PLAYLIST, "playlists")] == [
        ("(no name)", None),
        ("Spotify-made playlist", None),
    ]
    assert _one(con, PLAYLIST, "figures", "mine")["owner_note"] == ""


# The words a detail page shows where a name is missing or empty. They are the Charts
# page's words for a song and an artist; an album has its own.
NO_NAME = "(no name)"
NO_ARTIST = "(no artist yet)"
NO_ALBUM = "(no album yet)"


def _with_holes(zone):
    # Four songs by Ada, from two playlists. One has an empty name, one has no name, one
    # is on an album with an empty name, one is on no album. The playlist `blank` has an
    # empty name, and `made` is one Spotify made. A fifth song is by an artist with an
    # empty name: that artist is one, with a page, so the word beside the song is the one
    # for a name, not the one for a song with no artist yet.
    plays = [
        Play("2026-03-01", "s-empty", playlist="blank"),
        Play("2026-03-01", "s-empty", playlist="blank"),
        Play("2026-03-01", "s-empty", playlist="blank"),
        Play("2026-03-01", "s-empty", playlist="blank"),
        Play("2026-03-02", "s-none", playlist="blank"),
        Play("2026-03-02", "s-none", playlist="blank"),
        Play("2026-03-02", "s-none", playlist="blank"),
        Play("2026-03-03", "s-album", playlist="made"),
        Play("2026-03-03", "s-album", playlist="made"),
        Play("2026-03-04", "s-bare", playlist="blank"),
        Play("2026-03-05", "s-other", playlist="blank"),
        Play("2026-03-05", "s-other", playlist="blank"),
        Play("2026-03-05", "s-other", playlist="blank"),
        Play("2026-03-05", "s-other", playlist="blank"),
        Play("2026-03-05", "s-other", playlist="blank"),
    ]
    return load_sources(
        crafted_warehouse(
            plays,
            "2026-03-05",
            time_zone=zone,
            artists={
                "s-empty": ["ada"],
                "s-none": ["ada"],
                "s-album": ["ada"],
                "s-bare": ["ada"],
                "s-other": ["nobody"],
            },
            artist_names={"nobody": ""},
            track_names={
                "s-empty": "",
                "s-none": None,
                "s-album": "Named",
                "s-bare": "Bare",
                "s-other": "Other",
            },
            albums={
                "s-empty": "al-1",
                "s-none": "al-1",
                "s-album": "al-empty",
                "s-bare": None,
                "s-other": "al-1",
            },
            album_names={"al-1": "One", "al-empty": ""},
            covers={},
            playlists={"blank": "", "made": None},
            playlist_owners={"blank": "Me"},
        )
    )


def test_no_cell_and_no_link_is_blank_where_a_name_is_missing_or_empty(zone):
    con = _with_holes(zone)

    def blanks(rows, columns):
        return [(column, row) for row in rows for column in columns if not row[column]]

    # The artist's songs: every name and every album is a word.
    songs = _q(con, ARTIST, "songs", "ada")
    shown = [(row["place"], row["name"], row["album"], row["plays"], row["link"]) for row in songs]
    assert shown == [
        (1, NO_NAME, "One", 4, "/song/?id=s-empty"),
        (2, NO_NAME, "One", 3, "/song/?id=s-none"),
        (3, "Named", NO_NAME, 2, "/song/?id=s-album"),
        (4, "Bare", NO_ALBUM, 1, "/song/?id=s-bare"),
    ]
    assert not blanks(songs, ["name", "album", "cover", "first_day_label", "link"])
    # A song on no album has the grey square, not an empty cell.
    assert 'title="No cover"' in songs[3]["cover"]

    # The playlist's songs: every name and every artist is a word.
    songs = _q(con, PLAYLIST, "songs", "blank")
    assert [(row["place"], row["name"], row["artist"], row["plays"]) for row in songs] == [
        (1, "Other", NO_NAME, 5),
        (2, NO_NAME, "Ada", 4),
        (3, NO_NAME, "Ada", 3),
        (4, "Bare", "Ada", 1),
    ]
    assert not blanks(songs, ["name", "artist", "cover", "link"])

    # A song's header: its album and its artist are words, and its own name too.
    assert _one(con, SONG, "figures", "s-album")["album"] == NO_NAME
    assert _one(con, SONG, "figures", "s-bare")["album"] == NO_ALBUM
    assert _one(con, SONG, "figures", "s-other")["artist"] == NO_NAME
    assert _one(con, SONG, "figures", "s-other")["artist_link"] == "/artist/?id=nobody"
    assert _one(con, SONG, "chosen", "s-empty")["name"] == NO_NAME
    assert _one(con, SONG, "chosen", "s-none")["name"] == NO_NAME
    for song in ("s-empty", "s-none", "s-album", "s-bare", "s-other"):
        assert not blanks(_q(con, SONG, "figures", song), ["album", "artist"]), song

    # The starting places: a playlist with an empty name is its own group under the word,
    # and one Spotify made stays in "Spotify-made playlists".
    for page, item, from_blank, from_made in (
        (ARTIST, "ada", 8, 2),
        (SONG, "s-empty", 4, 0),
        (SONG, "s-album", 0, 2),
    ):
        places = _q(con, page, "places", item)
        assert not blanks(places, ["started_from"]), (page, item)
        by_name = {(row["started_from"], row["kind"]): row["plays"] for row in places}
        assert by_name.get((NO_NAME, "Playlist"), 0) == from_blank, (page, item)
        assert by_name[("Spotify-made playlists", "")] == from_made, (page, item)
        assert "Spotify-made playlist" not in {row["started_from"] for row in places}

    # The lists and the headings: the same words, and a playlist Spotify made keeps its own.
    assert [row["name"] for row in _q(con, PLAYLIST, "playlists")] == [
        NO_NAME,
        "Spotify-made playlist",
    ]
    assert [(row["name"], row["artist"]) for row in _q(con, SONG, "matches")][:3] == [
        ("Other", NO_NAME),
        (NO_NAME, "Ada"),
        (NO_NAME, "Ada"),
    ]
    # The artist beside a song is worded by one rule wherever a page shows it, the Overview
    # and the Charts page included: no artist yet when the song has none, and the word for
    # a name when the artist's own is missing or empty.
    rule = re.compile(
        r"case\s+when (\w+)\.artist_id is null then '\(no artist yet\)'\s+"
        r"else coalesce\(nullif\(\1\.artist_name, ''\), '\(no name\)'\)\s+end as (\w+)"
    )
    for page, times in {"index.md": 2, CHARTS: 1, SONG: 1, PLAYLIST: 1}.items():
        text = _page_text(page)
        assert len(rule.findall(text)) == text.count(f"'{NO_ARTIST}'") == times, page
    # On these pages each word is written the same way wherever a name is shown: an empty
    # text first becomes a missing one.
    for page in DETAILS:
        text = _page_text(page)
        shown = re.findall(r"coalesce\((.+?), '\((no [a-z ]+)\)'\) as (\w+)", text)
        assert shown, page
        for value, word, column in shown:
            assert value.startswith("nullif(") and value.endswith(", '')"), (page, column)
            assert f"({word})" in (NO_NAME, NO_ARTIST, NO_ALBUM), (page, word)


def test_a_page_opens_on_the_most_played_and_an_unknown_id_is_not_found(zone):
    con = _site(zone)
    sentences = {
        ARTIST: "Not found: no artist with a counted play has this ID.",
        SONG: "Not found: no song with a counted play has this ID.",
        PLAYLIST: "Not found: no playlist with a counted play has this ID.",
    }
    for page in DETAILS:
        opened = _one(con, page, "chosen")
        assert (opened["state"], opened["note"]) == ("found", "")
        assert opened[ID_COLUMN[page]] == MOST_PLAYED[page]
        other = _one(con, page, "chosen", ANOTHER[page])
        assert (other["state"], other[ID_COLUMN[page]]) == ("found", ANOTHER[page])
        # An ID nothing has: a sentence and no figure, and no row of any part of the page.
        missing = _one(con, page, "chosen", "nope")
        assert (missing["state"], missing["note"]) == ("missing", sentences[page])
        assert missing[ID_COLUMN[page]] is None and missing["plays"] is None
        figures = _one(con, page, "figures", "nope")
        assert {figures[column] for column in ("plays", "rank", "top_month")} == {None}
        for name in set(STAMPED[page]) - {"chosen", "figures", "place_state"}:
            assert _q(con, page, name, "nope") == [], f"{page}: {name}"
        # The page says so and gives a way back, and neither is an empty state of a table.
        text = _page_text(page)
        assert "<Value data={chosen} column=note />\n\n[Back to Charts](/charts/)\n" in text


def test_a_warehouse_with_nothing_to_show_says_so(zone):
    # No play counts, so nothing has a page: each page says so, with and without an ID.
    con = _site(zone, plays=[Play("2026-03-01", "a1", counted=False, playlist="mine")])
    sentences = {
        ARTIST: "No artist has a counted play yet.",
        SONG: "No song has a counted play yet.",
        PLAYLIST: (
            "No playlist has a counted play yet. Only the sync records which playlist a play "
            "came from."
        ),
    }
    for page in DETAILS:
        assert _q(con, page, PICKER[page]) == []
        for inputs in (not_read(), asked()):
            chosen = run_page_query(con, page, "chosen", inputs)[0]
            assert (chosen["state"], chosen["note"]) == ("none", sentences[page])
        assert _one(con, page, "chosen", "a1")["state"] == "missing"
        # Every query still gives what its component can take: one row, or none.
        assert len(_q(con, page, "figures")) == 1
        for name in set(STAMPED[page]) - {"chosen", "figures", "place_state"}:
            assert _q(con, page, name) == [], f"{page}: {name}"
    for page in (ARTIST, SONG):
        assert len(_q(con, page, "place_state")) == 1


# The artist's page.


def test_the_artists_header_and_totals_are_the_hand_worked_ones(zone):
    con = _site(zone)

    # Ada is the primary artist of Alpha, Beta and Gamma: 6, 3 and 2 counted plays. Her
    # plays that do not count are in no figure, and neither is the Zed she only features
    # on. Alpha is first met on 5 January as a play that does not count, so her first day
    # is its first counted play.
    chosen = _one(con, ARTIST, "chosen", "ada")
    assert (chosen["artist_name"], chosen["plays"], chosen["place"]) == ("Ada", 11, 1)
    figures = _one(con, ARTIST, "figures", "ada")
    assert {key: value for key, value in figures.items() if key not in ("stamp", "cover")} == {
        "first_day_label": "31 Jan 2026",
        "last_day_label": "4 Mar 2026",
        "plays": 11,
        # 11 of the 15 counted plays, to one decimal.
        "share_note": "73.3% of all plays",
        "rank": "#1",
        "rank_note": "Among 4 artists",
        "songs": 3,
        # 1 in January, 3 in February and 7 in March.
        "top_month": "March 2026",
        "top_month_note": "7 plays",
    }
    # Bob's one counted play is his Zed: Gamma, which he features on, is Ada's.
    bob = _one(con, ARTIST, "figures", "bob")
    assert (bob["plays"], bob["songs"], bob["rank"]) == (1, 1, "#2")
    assert (bob["first_day_label"], bob["last_day_label"]) == ("3 Mar 2026", "3 Mar 2026")
    assert (bob["share_note"], bob["top_month_note"]) == ("6.7% of all plays", "1 play")
    # A rank tie goes to the name that sorts first, then to the ID: the two Bobs, then Dee.
    assert _one(con, ARTIST, "figures", "cy")["rank"] == "#3"
    assert _one(con, ARTIST, "figures", "dee")["rank"] == "#4"
    # Nothing is compared, and the last day is a date.
    text = _page_text(ARTIST)
    assert "comparisonDelta=true" not in text and "yesterday" not in text.lower()


def test_an_items_rank_and_plays_are_the_charts_pages_for_all_time(zone):
    con = _site(zone)
    kinds = {ARTIST: "artists", SONG: "songs", PLAYLIST: "playlists"}
    for page in DETAILS:
        ranking = run_page_query(con, CHARTS, "ranking", picked("all", tab=kinds[page]))
        charts = [(row["item_id"], row["rank"], row["plays"]) for row in ranking]
        here = [
            (row[ID_COLUMN[page]], row["place"], row["plays"])
            for row in _q(con, page, PICKER[page])
        ]
        assert here == charts and len(here) > 1, page
        # The share is the Charts page's too: a playlist's is out of the counted plays
        # since the first sync day.
        shares = {row["item_id"]: row["share"] for row in ranking}
        for row in _q(con, page, PICKER[page]):
            assert row["share"] == pytest.approx(shares[row[ID_COLUMN[page]]]), page
    assert _one(con, PLAYLIST, "chosen", "mine")["share"] == pytest.approx(
        2 / COUNTED_SINCE_THE_SYNC
    )
    assert _one(con, ARTIST, "chosen", "ada")["share"] == pytest.approx(11 / COUNTED)


def test_a_rank_tie_goes_to_the_name_that_sorts_first_and_then_to_the_id(zone):
    # Three of each kind with one play each. By name: Apple, then the two called Pear by
    # their IDs. By ID alone the order would be the other way round.
    plays = [
        Play("2026-03-01", "s1", playlist="p1"),
        Play("2026-03-01", "s2", playlist="p2"),
        Play("2026-03-01", "s3", playlist="p3"),
    ]
    con = _site(
        zone,
        plays=plays,
        artists={"s1": ["r1"], "s2": ["r2"], "s3": ["r3"]},
        artist_names={"r1": "Pear", "r2": "Pear", "r3": "Apple"},
        track_names={"s1": "Pear", "s2": "Pear", "s3": "Apple"},
        playlists={"p1": "Pear", "p2": "Pear", "p3": "Apple"},
        albums={},
    )
    kinds = {ARTIST: "artists", SONG: "songs", PLAYLIST: "playlists"}
    for page, last in ((ARTIST, "r"), (SONG, "s"), (PLAYLIST, "p")):
        ranked = [(row[ID_COLUMN[page]], row["place"]) for row in _q(con, page, PICKER[page])]
        assert ranked == [(f"{last}3", 1), (f"{last}1", 2), (f"{last}2", 3)], page
        # The page opens on the first of them, and each one's rank is its place in the list.
        assert _one(con, page, "chosen")[ID_COLUMN[page]] == f"{last}3"
        assert _one(con, page, "figures", f"{last}2")["rank"] == "#3"
        # The Charts page ranks them the same way.
        charts = run_page_query(con, CHARTS, "ranking", picked("all", tab=kinds[page]))
        assert [(row["item_id"], row["rank"]) for row in charts] == ranked, page


def test_the_most_played_month_goes_to_the_earlier_month_on_a_tie(zone):
    plays = [
        Play("2026-01-15", "a1"),
        Play("2026-02-10", "a1", playlist="mine"),
        Play("2026-02-11", "a1", playlist="mine"),
        Play("2026-03-10", "a1", playlist="mine"),
        Play("2026-03-11", "a1", playlist="mine"),
    ]
    con = _site(zone, plays=plays)
    for page in DETAILS:
        figures = _one(con, page, "figures")
        assert (figures["top_month"], figures["top_month_note"]) == ("February 2026", "2 plays")
    assert "The most played month goes to the earlier month on a tie." in " ".join(
        page_queries(ARTIST)["figures"].replace("--", "").split()
    )


def test_plays_per_month_has_every_month_the_warehouse_holds_and_adds_up(zone):
    con = _site(zone)

    def months(page, item):
        return [(row["year_month"], row["plays"]) for row in _q(con, page, "months", item)]

    # A play on a month's first or last day is in that month: Ada's are on 31 January,
    # 1 and 28 February, and 1 March among others.
    assert months(ARTIST, "ada") == [("2026-01", 1), ("2026-02", 3), ("2026-03", 7)]
    assert months(SONG, "a1") == [("2026-01", 1), ("2026-02", 1), ("2026-03", 4)]
    # A month with no play of the item is a bar of zero.
    assert months(ARTIST, "dee") == [("2026-01", 1), ("2026-02", 0), ("2026-03", 0)]
    assert months(SONG, "c1") == [("2026-01", 0), ("2026-02", 0), ("2026-03", 1)]
    # A playlist's months start with the first sync day's month.
    assert months(PLAYLIST, "mine") == [("2026-03", 2)]
    assert months(PLAYLIST, "made") == [("2026-03", 1)]
    assert [row["month_label"] for row in _q(con, ARTIST, "months", "ada")] == [
        "January 2026",
        "February 2026",
        "March 2026",
    ]
    # The bars add up to the plays total, for everything that has a page.
    for page in DETAILS:
        for row in _q(con, page, PICKER[page]):
            item = row[ID_COLUMN[page]]
            assert sum(plays for _, plays in months(page, item)) == row["plays"], (page, item)
            assert _one(con, page, "figures", item)["plays"] == row["plays"]
        # One bar with a tooltip for every month, in the order given.
        assert (
            "<BarChart data={months} x=month_label y=plays sort=false showAllXAxisLabels=false "
        ) in _page_text(page)

    # A warehouse that holds more months than the item has plays in: every one is a bar.
    longer = _site(zone, last_day="2026-06-30")
    assert [month for month, _ in months_of(longer, ARTIST, "ada")] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
    ]
    assert [month for month, _ in months_of(longer, PLAYLIST, "mine")] == [
        "2026-03",
        "2026-04",
        "2026-05",
        "2026-06",
    ]


def months_of(con, page, item):
    return [(row["year_month"], row["plays"]) for row in _q(con, page, "months", item)]


def test_the_artists_most_played_songs_are_the_top_7_with_the_marts_first_day(zone):
    con = _site(zone)

    def songs(artist):
        return [
            (row["place"], row["name"], row["album"], row["first_day_label"], row["plays"])
            for row in _q(con, ARTIST, "songs", artist)
        ]

    # Alpha's first play does not count, so its first day is the mart's: 31 January.
    assert songs("ada") == [
        (1, "Alpha", "Night", "31 Jan 2026", 6),
        (2, "Beta", "Night", "1 Feb 2026", 3),
        (3, "Gamma", "Comp", "1 Mar 2026", 2),
    ]
    assert songs("bob") == [(1, "Zed", "Comp", "3 Mar 2026", 1)]
    assert [row["link"] for row in _q(con, ARTIST, "songs", "ada")] == [
        "/song/?id=a1",
        "/song/?id=a2",
        "/song/?id=a3",
    ]
    # Only the first-play mart says when a song was first played.
    (first_plays,) = [
        table
        for table in _reads(re.sub(r"\$\{[^}]*\}", "a_value", page_queries(ARTIST)["songs"]))[0]
        if table.name == "first_plays"
    ]
    assert first_plays == Table("", "backtrack", "first_plays")
    con.execute("update backtrack.first_plays set first_day = '2026-01-10' where track_id = 'a1'")
    assert songs("ada")[0] == (1, "Alpha", "Night", "10 Jan 2026", 6)

    # Nine songs by one artist: the table holds 7, and a tie goes to the name that sorts
    # first, then to the ID.
    plays = [Play("2026-03-01", f"s{number}") for number in range(1, 10)]
    plays += [Play("2026-03-02", "s9"), Play("2026-03-02", "s8"), Play("2026-03-02", "s9")]
    many = _site(
        zone,
        plays=plays,
        artists={f"s{number}": ["ada"] for number in range(1, 10)},
        track_names={"s1": "Same", "s2": "Same", "s3": "A", **{"s8": "H", "s9": "I"}},
        albums={},
    )
    found = [(row["place"], row["name"], row["plays"]) for row in _q(many, ARTIST, "songs")]
    assert found == [
        (1, "I", 3),
        (2, "H", 2),
        (3, "A", 1),
        (4, "S4", 1),
        (5, "S5", 1),
        (6, "S6", 1),
        (7, "S7", 1),
    ]
    assert _one(many, ARTIST, "figures")["songs"] == 9
    for page in (ARTIST, PLAYLIST):
        assert "<DataTable data={songs} rows=7 " in _page_text(page)
        assert "where ranked.place between 1 and 7" in page_queries(page)["songs"]


# Where an artist's and a song's plays start.

GROUPS = ["Albums", "Artist pages", "Spotify-made playlists", "Not recorded"]


# The two skips that end an item's history: the plays of PLAYS that don't count and come
# after the item's last counted play.
ENDING_SKIPS = [
    Play("2026-03-20", "old1", counted=False, context="album"),
    Play("2026-03-25", "b1", counted=False, playlist="mine"),
]


def test_a_skip_after_an_items_last_counted_play_moves_no_figure(zone):
    assert all(skip in PLAYS for skip in ENDING_SKIPS)
    con = _site(zone)

    # The last day played is the last counted play's, not the skip's.
    dee = _one(con, ARTIST, "figures", "dee")
    assert (dee["first_day_label"], dee["last_day_label"]) == ("10 Jan 2026", "10 Jan 2026")
    old = _one(con, SONG, "figures", "old1")
    assert (old["first_day_label"], old["last_day_label"]) == ("10 Jan 2026", "10 Jan 2026")
    bob = _one(con, ARTIST, "figures", "bob")
    assert (bob["plays"], bob["songs"], bob["last_day_label"]) == (1, 1, "3 Mar 2026")
    zed = _one(con, SONG, "figures", "b1")
    assert (zed["plays"], zed["last_day_label"]) == (1, "3 Mar 2026")

    # Old's and Dee's one counted play is before the first sync day. The skip after it does
    # not make them "played since": the page shows the sentence, never a table of zeros.
    for page, item in ((ARTIST, "dee"), (SONG, "old1")):
        assert _one(con, page, "place_state", item)["state"] == "before", page
        assert [plays for _, _, plays, _ in _places(con, page, item)] == [0, 0, 0, 0], page
    # Zed's skip from `mine` is no play from `mine`: Zed's one play was started from an album.
    assert _places(con, SONG, "b1") == [
        ("Albums", "", 1, 1),
        ("Artist pages", "", 0, 0),
        ("Spotify-made playlists", "", 0, 0),
        ("Not recorded", "", 0, 0),
    ]

    # `mine` has one different song, Alpha: Zed never had a counted play from it.
    mine = _one(con, PLAYLIST, "figures", "mine")
    assert (mine["plays"], mine["songs"]) == (2, 1)
    assert [(row["name"], row["plays"]) for row in _q(con, PLAYLIST, "songs", "mine")] == [
        ("Alpha", 2)
    ]

    # And every row a page draws, for every item, is what it is with no such skip at all.
    without = _site(zone, plays=[play for play in PLAYS if play not in ENDING_SKIPS])
    items = {
        ARTIST: ["", "ada", "bob", "cy", "dee"],
        SONG: ["", "a1", "a2", "a3", "b1", "c1", "n1", "old1"],
        PLAYLIST: ["", "mine", "made"],
    }
    for page in DETAILS:
        for name in [*STAMPED[page], PICKER[page], "matches"]:
            for item in items[page]:
                assert _q(con, page, name, item) == _q(without, page, name, item), (
                    page,
                    name,
                    item,
                )


def _places(con, page, item):
    return [
        (row["started_from"], row["kind"], row["plays"], row["share"])
        for row in _q(con, page, "places", item)
    ]


def test_each_play_since_the_first_sync_is_in_one_group_and_the_last_four_are_always_listed(
    zone,
):
    con = _site(zone)

    # Ada's counted plays from 2 March on: Alpha from `mine` twice, from an artist's page
    # and from an album, Beta from a playlist Spotify made, and Gamma, which does not say.
    # Gamma's play on 1 March is before the first sync day and in no group, and Alpha's
    # play from `mine` that does not count is in none either.
    assert _places(con, ARTIST, "ada") == [
        ("Mine", "Playlist", 2, pytest.approx(2 / 6)),
        ("Albums", "", 1, pytest.approx(1 / 6)),
        ("Artist pages", "", 1, pytest.approx(1 / 6)),
        ("Spotify-made playlists", "", 1, pytest.approx(1 / 6)),
        ("Not recorded", "", 1, pytest.approx(1 / 6)),
    ]
    assert _places(con, SONG, "a1") == [
        ("Mine", "Playlist", 2, 0.5),
        ("Albums", "", 1, 0.25),
        ("Artist pages", "", 1, 0.25),
        ("Spotify-made playlists", "", 0, 0),
        ("Not recorded", "", 0, 0),
    ]
    # The last four are listed with nothing in them, and no playlist is listed with none.
    assert _places(con, ARTIST, "bob") == [
        ("Albums", "", 1, 1),
        ("Artist pages", "", 0, 0),
        ("Spotify-made playlists", "", 0, 0),
        ("Not recorded", "", 0, 0),
    ]
    assert _places(con, SONG, "n1")[-1] == ("Not recorded", "", 1, 1)
    # The counts add up to the item's counted plays since the first sync day, counted here
    # straight from the play rows.
    for page, column in ((ARTIST, "artist_id"), (SONG, "track_id")):
        for row in _q(con, page, PICKER[page]):
            item = row[ID_COLUMN[page]]
            (counted,) = con.execute(
                f"select count(*) from backtrack.plays where is_counted and {column} = ? "
                "and date_nz >= '2026-03-02'",
                [item],
            ).fetchone()
            found = _places(con, page, item)
            assert sum(plays for _, _, plays, _ in found) == counted, (page, item)
            assert [name for name, _, _, _ in found][-4:] == GROUPS
            if counted:
                assert sum(share for _, _, _, share in found) == pytest.approx(1)
            else:
                # Nothing to place: the rows are there to carry the stamp, the share is
                # empty and never a zero, and the page shows a sentence in their place.
                assert {share for _, _, _, share in found} == {None}
                assert _one(con, page, "place_state", item)["state"] == "before"


def test_named_playlists_are_groups_of_their_own_most_played_first(zone):
    plays = [
        Play("2026-03-01", "a1", playlist="zulu"),
        Play("2026-03-01", "a1", playlist="alpha"),
        Play("2026-03-02", "a1", playlist="twin-1"),
        Play("2026-03-02", "a1", playlist="twin-1"),
        Play("2026-03-02", "a1", playlist="twin-2"),
        Play("2026-03-02", "a1", playlist="twin-2"),
        Play("2026-03-03", "a1", playlist="made"),
        Play("2026-03-03", "a1", playlist="made-too"),
    ]
    con = _site(
        zone,
        plays=plays,
        playlists={"twin-1": "Twin", "twin-2": "Twin", "made": None, "made-too": None},
    )
    for page in (ARTIST, SONG):
        # Two playlists with one name are two groups. A tie goes to the name that sorts
        # first, then to the ID. Both playlists with no name are in the one group.
        assert [row[:3] for row in _places(con, page, "")] == [
            ("Twin", "Playlist", 2),
            ("Twin", "Playlist", 2),
            ("Alpha", "Playlist", 1),
            ("Zulu", "Playlist", 1),
            ("Albums", "", 0),
            ("Artist pages", "", 0),
            ("Spotify-made playlists", "", 2),
            ("Not recorded", "", 0),
        ]
        # No share comes from a join that could repeat a play: the same playlists listed
        # twice leave every count as it was.
        before = _places(con, page, "")
        con.execute("create table again as select * from backtrack.playlists")
        con.execute("insert into backtrack.playlists select * from again")
        assert _places(con, page, "") == before
        con.execute("delete from backtrack.playlists")
        con.execute("insert into backtrack.playlists select * from again")
        con.execute("drop table again")


def _accepted_context_types():
    """The values `stg_plays` accepts as `context_type`, read from its dbt tests."""
    text = (ROOT / "transform/models/staging/_staging.yml").read_text(encoding="utf-8")
    column = text.split("      - name: context_type\n", 1)[1].split("      - name: ", 1)[0]
    (values,) = re.findall(r"- accepted_values:\n\s+arguments:\n\s+values: (\[.*\])\n", column)
    return json.loads(values)


def test_every_context_type_staging_accepts_has_a_group_on_both_pages(zone):
    accepted = _accepted_context_types()
    assert sorted(accepted) == ["album", "artist", "playlist"]
    for page in (ARTIST, SONG):
        # One play of each type. A type the page has no group for would be counted under
        # "Not recorded", as if Spotify had said nothing.
        found = {}
        for kind in accepted:
            play = Play("2026-03-03", "a1", playlist="mine") if kind == "playlist" else None
            con = _site(zone, plays=[play or Play("2026-03-03", "a1", context=kind)])
            (group,) = [name for name, _, plays, _ in _places(con, page, "") if plays]
            found[kind] = group
        assert found == {"playlist": "Mine", "album": "Albums", "artist": "Artist pages"}, page
        assert "Not recorded" not in found.values()
        # And the check does catch a type with no group: a made-up one is "Not recorded".
        con = _site(
            zone, plays=[Play("2026-03-03", "a1", context="album"), Play("2026-03-03", "a1")]
        )
        con.execute(
            "update backtrack.plays set context_type = 'made_up' where context_type is null"
        )
        assert _places(con, page, "")[-1] == ("Not recorded", "", 1, 0.5)
        # The page says what "Not recorded" holds.
        assert (
            "Spotify gives no starting place for Liked Songs, radio, search or the queue, so "
            'those plays are under "Not recorded".'
        ) in _page_text(page)


def test_the_starting_places_say_since_when_they_count_or_why_there_are_none(zone):
    con = _site(zone)

    def state(page, item):
        row = _one(con, page, "place_state", item)
        return row["state"], row["note"]

    partly = (
        "partly",
        "Counted since the first play that says what it was started from, on 2 Mar 2026. "
        "Older plays don't say.",
    )
    before = (
        "before",
        "Not played since the first play that says what it was started from, on 2 Mar 2026. "
        "Only the sync records that, so no older play says.",
    )
    # Ada and Alpha were played before the first sync day and since: the page says since
    # when it counts. Dee and Old were not played since: a sentence, never a zero. Bob and
    # the two Zeds were first played after it: nothing to say.
    assert state(ARTIST, "ada") == partly
    assert state(SONG, "a1") == partly
    assert state(SONG, "a3") == partly
    assert state(ARTIST, "dee") == before
    assert state(SONG, "old1") == before
    assert state(ARTIST, "bob") == ("since", "")
    assert state(SONG, "c1") == ("since", "")
    # A play on the first sync day itself is since it.
    on_the_day = _site(
        zone, plays=[Play("2026-03-02", "a1", context="album"), Play("2026-03-02", "a2")]
    )
    assert _one(on_the_day, SONG, "place_state", "a2")["state"] == "since"
    assert _one(on_the_day, ARTIST, "place_state", "ada")["state"] == "since"
    assert _places(on_the_day, SONG, "a2")[-1] == ("Not recorded", "", 1, 1)
    # No play says where it was started from: nothing is placed, and the page says why.
    never = _site(zone, plays=[Play("2026-03-01", "a1"), Play("2026-03-02", "a1")])
    for page in (ARTIST, SONG):
        row = _one(never, page, "place_state")
        assert (row["state"], row["note"]) == (
            "never",
            "Only the sync records what a play was started from, and no play here says yet.",
        )
        assert {share for _, _, _, share in _places(never, page, "")} == {None}
        # The page draws the sentence in place of the table for both, and under the table
        # when the item was played before the first sync day too.
        text = _page_text(page)
        assert (
            "{#if place_state[0]?.state === 'never' || place_state[0]?.state === 'before'}\n\n"
            "<Value data={place_state} column=note />\n\n{:else}\n\n<DataTable data={places} "
        ) in text
        assert (
            "{#if place_state[0]?.state === 'partly'}\n\n"
            "<Value data={place_state} column=note />\n\n{/if}\n"
        ) in text


# The song's page.


def test_the_songs_header_and_totals_are_the_hand_worked_ones(zone):
    con = _site(zone)

    chosen = _one(con, SONG, "chosen", "a1")
    assert (chosen["name"], chosen["plays"], chosen["place"]) == ("Alpha", 6, 1)
    figures = _one(con, SONG, "figures", "a1")
    assert {key: value for key, value in figures.items() if key not in ("stamp", "cover")} == {
        "artist": "Ada",
        "artist_link": "/artist/?id=ada",
        "album": "Night",
        # The first-play mart's day: the play on 5 January does not count.
        "first_day_label": "31 Jan 2026",
        "last_day_label": "4 Mar 2026",
        "plays": 6,
        "share_note": "40.0% of all plays",
        "rank": "#1",
        "rank_note": "Among 7 songs",
        # 1 in January, 1 in February and 4 in March.
        "top_month": "March 2026",
        "top_month_note": "4 plays",
    }
    # Gamma features Bob: its artist is its primary artist, Ada.
    gamma = _one(con, SONG, "figures", "a3")
    assert (gamma["artist"], gamma["artist_link"], gamma["album"]) == (
        "Ada",
        "/artist/?id=ada",
        "Comp",
    )
    # The two Zeds are two songs, each with its own artist's page.
    assert _one(con, SONG, "figures", "b1")["artist_link"] == "/artist/?id=bob"
    assert _one(con, SONG, "figures", "c1")["artist_link"] == "/artist/?id=cy"
    assert (_one(con, SONG, "figures", "b1")["rank"], _one(con, SONG, "figures", "c1")["rank"]) == (
        "#6",
        "#7",
    )
    # A song with no name, no artist and no album: a plain word for each, and no link.
    bare = _one(con, SONG, "figures", "n1")
    assert _one(con, SONG, "chosen", "n1")["name"] == "(no name)"
    assert (bare["artist"], bare["artist_link"], bare["album"]) == (
        "(no artist yet)",
        None,
        "(no album yet)",
    )
    assert (bare["plays"], bare["share_note"]) == (1, "6.7% of all plays")
    # The first day is the mart's own, whatever the play rows say.
    con.execute("update backtrack.first_plays set first_day = '2026-01-10' where track_id = 'a1'")
    assert _one(con, SONG, "figures", "a1")["first_day_label"] == "10 Jan 2026"
    # The artist's card is the link to the artist's page.
    assert (
        "<BigValue data={figures} value=artist title=\"Artist\" "
        "link={figures[0]?.artist_link} />"
    ) in _page_text(SONG)


# The playlist's page.


def test_the_playlists_figures_count_since_the_first_sync_and_say_so(zone):
    con = _site(zone)

    # `mine`: Alpha twice. Its third play from there does not count.
    chosen = _one(con, PLAYLIST, "chosen", "mine")
    assert (chosen["name"], chosen["owner"], chosen["plays"], chosen["place"]) == (
        "Mine",
        "Me",
        2,
        1,
    )
    figures = _one(con, PLAYLIST, "figures", "mine")
    assert {key: value for key, value in figures.items() if key not in ("stamp", "cover")} == {
        "owner_note": "By Me. ",
        "since_note": (
            "Counted since the first play that says where it was started from, on 2 Mar 2026. "
            "Older plays don't say which playlist they came from."
        ),
        "plays": 2,
        # 2 of the 9 counted plays from 2 March on.
        "share_note": "22.2% of plays since then",
        "rank": "#1",
        "rank_note": "Among 2 playlists",
        "songs": 1,
        "top_month": "March 2026",
        "top_month_note": "2 plays",
    }
    # A playlist the warehouse has no name for is one Spotify made, with no owner.
    made = _one(con, PLAYLIST, "chosen", "made")
    assert (made["name"], made["owner"], made["plays"], made["place"]) == (
        "Spotify-made playlist",
        None,
        1,
        2,
    )
    made_figures = _one(con, PLAYLIST, "figures", "made")
    assert (made_figures["owner_note"], made_figures["share_note"]) == (
        "",
        "11.1% of plays since then",
    )
    # The first sync day is the first play that says where it was started from, counted
    # or not, and of anything.
    assert _q(con, PLAYLIST, "first_sync") == [
        {"first_day": "2026-03-02", "first_day_label": "2 Mar 2026", "first_month": "2026-03"}
    ]


def test_the_playlists_most_played_songs_are_its_top_7(zone):
    plays = [Play("2026-03-01", f"s{number}", playlist="mine") for number in range(1, 10)]
    plays += [
        Play("2026-03-02", "s9", playlist="mine"),
        Play("2026-03-02", "s8", playlist="mine"),
        Play("2026-03-02", "s9", playlist="mine"),
        # Played elsewhere, and from the playlist without counting: neither is its play.
        Play("2026-03-03", "s1", playlist="other"),
        Play("2026-03-03", "s1", context="album"),
        Play("2026-03-03", "s1", counted=False, playlist="mine"),
    ]
    con = _site(
        zone,
        plays=plays,
        artists={"s9": ["ada", "bob"], "s8": []},
        track_names={"s1": "Same", "s2": "Same", "s3": "A", "s8": "H", "s9": "I"},
        albums={},
    )
    found = [
        (row["place"], row["name"], row["artist"], row["plays"], row["link"])
        for row in _q(con, PLAYLIST, "songs", "mine")
    ]
    assert found == [
        (1, "I", "Ada", 3, "/song/?id=s9"),
        (2, "H", "(no artist yet)", 2, "/song/?id=s8"),
        (3, "A", "S3 Artist", 1, "/song/?id=s3"),
        (4, "S4", "S4 Artist", 1, "/song/?id=s4"),
        (5, "S5", "S5 Artist", 1, "/song/?id=s5"),
        (6, "S6", "S6 Artist", 1, "/song/?id=s6"),
        (7, "S7", "S7 Artist", 1, "/song/?id=s7"),
    ]
    figures = _one(con, PLAYLIST, "figures", "mine")
    assert (figures["plays"], figures["songs"]) == (12, 9)
    assert _q(con, PLAYLIST, "songs", "other")[0]["plays"] == 1


# Covers.


def test_the_three_pages_write_their_covers_in_one_block_each_word_for_word(zone):
    blocks = {page_queries(page)["covers"] for page in DETAILS}
    assert len(blocks) == 1
    (block,) = blocks
    for page in DETAILS:
        text = _page_text(page)
        # The one address a page holds is the cover's link to Spotify, once, in that block.
        assert text.count(COVER_LINK) == 1 and COVER_LINK in page_queries(page)["covers"], page
        assert text.count("http") == 1, page
        for name, sql in page_queries(page).items():
            if name != "covers":
                assert not re.findall(r"<[a-z][^>]*>", sql), f"{page}: {name}"
        # No image element: the cover is the linked square's background, as on Charts.
        assert "<img" not in text and "referrerpolicy" not in text, page

    # The markup is the Charts page's, word for word: how the ID and the image's address
    # are written out, the two tags, and the comment that says why it is a background.
    items = page_queries(CHARTS)["items"]
    written_out = items.split("        described.link_kind,\n", 1)[1].split(
        "\n    from described\n", 1
    )[0]
    assert written_out.count("replace(") == 18
    as_here = written_out.replace("described.link_id,", "item_id,").replace(
        "images.image_url,", "image_url,"
    )
    assert as_here != written_out and as_here in block
    why = items.split("\n)\n\n-- The image is the background", 1)[1].split("\nselect\n", 1)[0]
    assert "\n)\n\n-- The image is the background" + why + "\nselect\n" in block
    tags = items.split("    detail_link,\n    case\n", 1)[1].split("from pictured", 1)[0]
    assert tags.count("<span ") == 1 and tags.count("<a ") == 1
    assert "    item_id,\n    case\n" + tags + "from escaped" in block

    con = _site(
        zone,
        albums={**CATALOGUE["albums"], "a1": "al\"b<u>m&'s"},
        covers={
            **CATALOGUE["covers"],
            "al\"b<u>m&'s": "https://img.example/x?a=1&b=\"2\"<3>'4' (5)\\",
            "made": "https://img.example/made",
        },
    )
    covers = {
        (row["link_kind"], row["item_id"]): row["cover"] for row in _q(con, SONG, "covers")
    }
    grey = (
        '<span title="No cover" style="display: block; width: 40px; height: 40px; '
        'background: rgba(128, 128, 128, 0.25)"></span>'
    )
    # No image, and no album at all: the same plain square, and no link.
    assert covers[("album", "cy-album")] == grey
    assert covers[("none", None)] == grey
    assert covers[("playlist", "mine")] == (
        '<a href="https://open.spotify.com/playlist/mine" target="_blank" '
        'rel="noopener noreferrer" title="Open on Spotify" '
        'aria-label="Cover: open on Spotify" '
        'style="display: block; width: 40px; height: 40px; '
        "background: rgba(128, 128, 128, 0.25) url('https://img.example/mine') "
        'center / contain no-repeat"></a>'
    )
    # Only the ID and the image's address go into the markup. The ID has what could end
    # its attribute written out as entities, and the address what could end it inside
    # url('…') written as percent codes.
    hostile = covers[("album", "al\"b<u>m&'s")]
    assert (
        '<a href="https://open.spotify.com/album/al&quot;b&lt;u&gt;m&amp;&#39;s" target="_blank" '
    ) in hostile
    assert (
        "url('https://img.example/x?a=1&amp;b=%222%22%3C3%3E%274%27%20%285%29%5C') "
        'center / contain no-repeat"></a>'
    ) in hostile
    assert len(re.findall(r"<[a-z]", hostile)) == 1
    # A song's and a playlist's cover is the one on its Charts row, for every one of them.
    for page, tab in ((SONG, "songs"), (PLAYLIST, "playlists")):
        rows = run_page_query(con, CHARTS, "items", picked("all", tab=tab))
        compared = 0
        for row in rows:
            if _one(con, page, "chosen", row["item_id"])["state"] == "found":
                assert _one(con, page, "figures", row["item_id"])["cover"] == row["cover"], (
                    page,
                    row["item_id"],
                )
                compared += 1
        assert compared >= 2, page
    # Every album and every playlist is in the list once, and the row for no album.
    assert len(covers) == len(_q(con, SONG, "covers"))
    # A song's cover is its album's, a playlist's is its own, and each list shows a song's.
    assert _one(con, SONG, "figures", "a1")["cover"] == hostile
    assert _one(con, SONG, "figures", "c1")["cover"] == grey
    assert _one(con, SONG, "figures", "n1")["cover"] == grey
    assert _one(con, PLAYLIST, "figures", "mine")["cover"] == covers[("playlist", "mine")]
    assert _one(con, PLAYLIST, "figures", "made")["cover"] == covers[("playlist", "made")]
    assert [row["cover"] for row in _q(con, ARTIST, "songs", "ada")] == [
        hostile,
        covers[("album", "night")],
        covers[("album", "comp")],
    ]
    assert [row["cover"] for row in _q(con, PLAYLIST, "songs", "mine")] == [hostile]
    for page in DETAILS:
        assert "{@html figures[0]?.cover ?? ''}" in _page_text(page)


def test_an_artists_cover_is_the_one_on_their_charts_row(zone):
    # Ada's own album `night` beats the compilation her Gamma is on. Bob's one song is on
    # the compilation, which is not his: the most played album his songs are on. `cy` has
    # an album with no image: a plain square on both pages.
    plays = [*PLAYS, Play("2026-03-05", "a3"), Play("2026-03-05", "a3"), Play("2026-03-05", "a3")]
    plays += [Play("2026-03-06", "a3")] * 6
    con = _site(zone, plays=plays)
    items = {
        row["item_id"]: row["cover"]
        for row in run_page_query(con, CHARTS, "items", picked("all", tab="artists"))
    }
    assert len(items) >= 4
    for artist, cover in items.items():
        if _one(con, ARTIST, "chosen", artist)["state"] == "found":
            assert _one(con, ARTIST, "figures", artist)["cover"] == cover, artist
    # Gamma, on the compilation, now has 11 plays to the 9 of the two songs on `night`:
    # Ada's own album still wins.
    assert "https://open.spotify.com/album/night" in items["ada"]
    assert "https://open.spotify.com/album/comp" in items["bob"]
    assert items["cy"].startswith('<span title="No cover"')


def _artists_cover(zone, plays, **catalogue):
    """An artist's cover on their own page, after checking it is their Charts row's."""
    con = load_sources(crafted_warehouse(plays, "2026-03-31", time_zone=zone, **catalogue))
    (row,) = [
        row
        for row in run_page_query(con, CHARTS, "items", picked("all", tab="artists"))
        if row["item_id"] == "ada"
    ]
    cover = _one(con, ARTIST, "figures", "ada")["cover"]
    assert cover == row["cover"]
    return cover


def test_an_artists_cover_is_their_most_played_own_album_that_has_an_image(zone):
    # Ada has two albums of her own. Their IDs sort one way and their names the other, so
    # each rule of the choice can be told from the next.
    catalogue = {
        "artists": {"x1": ["ada"], "x2": ["ada"], "x3": ["ada"]},
        "albums": {"x1": "al-1", "x2": "al-2", "x3": "al-3"},
        "album_names": {"al-1": "Zeta", "al-2": "Beta", "al-3": "Alpha"},
        "album_artists": {"al-1": ["ada"], "al-2": ["ada"], "al-3": ["ada"]},
        "covers": {
            "al-1": "https://img.example/zeta",
            "al-2": "https://img.example/beta",
            "al-3": None,
        },
    }
    zeta, beta = "https://open.spotify.com/album/al-1", "https://open.spotify.com/album/al-2"

    # More plays win, whatever the names: Zeta's 3 to Beta's 2.
    plays = [Play("2026-03-01", "x1")] * 3 + [Play("2026-03-02", "x2")] * 2
    cover = _artists_cover(zone, plays, **catalogue)
    assert zeta in cover and "https://img.example/zeta" in cover

    # On a tie the album whose name sorts first wins: Beta, though its ID sorts second.
    plays = [Play("2026-03-01", "x1")] * 2 + [Play("2026-03-02", "x2")] * 2
    cover = _artists_cover(zone, plays, **catalogue)
    assert beta in cover and "https://img.example/beta" in cover

    # Alpha is the most played and sorts first, and has no image: the cover is the most
    # played album that has one, never a grey square while another album has a cover.
    plays = (
        [Play("2026-03-01", "x1")] * 2
        + [Play("2026-03-02", "x2")] * 3
        + [Play("2026-03-03", "x3")] * 9
    )
    cover = _artists_cover(zone, plays, **catalogue)
    assert beta in cover and "https://img.example/beta" in cover
    assert 'title="No cover"' not in cover

    # With no image on any album it is the grey square, with no link.
    bare = {**catalogue, "covers": {"al-1": None, "al-2": None, "al-3": None}}
    cover = _artists_cover(zone, plays, **bare)
    assert cover.startswith('<span title="No cover"')
    assert "open.spotify.com" not in cover


# Links to a detail page, and counts inside sentences.

ODD_IDS = {"artist": "r &=#%+/?é'\"<", "song": "t &=#%+/?é'\"<", "playlist": "p &=#%+/?é'\"<"}


def test_an_id_is_percent_encoded_where_it_goes_into_a_link(zone):
    # An ID with the characters that mean something in an address. Left as they are, the
    # browser would read `&`, `#` and `+` as the end of the ID or as a space, and the link
    # would open another item or none.
    artist, song, playlist = ODD_IDS["artist"], ODD_IDS["song"], ODD_IDS["playlist"]
    con = load_sources(
        crafted_warehouse(
            [Play("2026-03-01", song, playlist=playlist)] * 2,
            "2026-03-02",
            time_zone=zone,
            artists={song: [artist]},
            artist_names={artist: "Ada"},
            track_names={song: "Alpha"},
            playlists={playlist: "Mine"},
        )
    )
    links = {
        (ARTIST, "artists", "link"): ("artist", artist),
        (ARTIST, "matches", "link"): ("artist", artist),
        (ARTIST, "songs", "link"): ("song", song),
        (SONG, "songs", "link"): ("song", song),
        (SONG, "matches", "link"): ("song", song),
        (SONG, "figures", "artist_link"): ("artist", artist),
        (PLAYLIST, "playlists", "link"): ("playlist", playlist),
        (PLAYLIST, "matches", "link"): ("playlist", playlist),
        (PLAYLIST, "songs", "link"): ("song", song),
    }
    for (page, name, column), (kind, item) in links.items():
        link = _one(con, page, name)[column]
        assert link == f"/{kind}/?id={quote(item, safe='')}", (page, name)
        # Only letters, digits and the four marks an address leaves alone, after `?id=`.
        assert re.fullmatch(r"/[a-z]+/\?id=[A-Za-z0-9._~%-]+", link), link
        # What the browser hands the page for that address is the ID, whole.
        assert parse_qs(urlsplit(link).query, keep_blank_values=True) == {"id": [item]}
    # Every link a page's queries write goes through the same call, and no other does.
    for page in DETAILS:
        text = _page_text(page)
        written = re.findall(r"'/(?:artist|song|playlist)/\?id=' \|\| (\S+)", text)
        assert written and all(what.startswith("url_encode(") for what in written), page
        assert len(written) == text.count("?id='") == text.count("url_encode("), page
    # And the page asked for such an ID finds it.
    assert _one(con, ARTIST, "chosen", artist)["state"] == "found"
    assert _one(con, SONG, "chosen", song)["state"] == "found"
    assert _one(con, PLAYLIST, "chosen", playlist)["state"] == "found"


def test_a_count_inside_a_sentence_has_its_thousands_separator(zone):
    # 1,200 songs, each by an artist of its own and from a playlist of its own. The first
    # was played 1,234 times in one month, the others once each.
    # An ID here holds no run of four digits, so a name made from one is no figure.
    def number(n):
        return f"{n // 100:02}-{n % 100:02}"

    plays = [Play("2026-03-01", "s00-00", playlist="p00-00")] * 1234
    plays += [
        Play("2026-03-02", f"s{number(n)}", playlist=f"p{number(n)}") for n in range(1, 1200)
    ]
    con = load_sources(
        crafted_warehouse(
            plays,
            "2026-03-02",
            time_zone=zone,
            artists={f"s{number(n)}": [f"r{number(n)}"] for n in range(1200)},
            covers={},
        )
    )
    for page, first, kinds in (
        (ARTIST, "r00-00", "artists"),
        (SONG, "s00-00", "songs"),
        (PLAYLIST, "p00-00", "playlists"),
    ):
        top = _one(con, page, "figures", first)
        assert (top["plays"], top["rank"], top["rank_note"], top["top_month_note"]) == (
            1234,
            "#1",
            f"Among 1,200 {kinds}",
            "1,234 plays",
        ), page
        last = _q(con, page, PICKER[page])[-1]
        assert last["place"] == 1200, page
        bottom = _one(con, page, "figures", last[ID_COLUMN[page]])
        assert (bottom["rank"], bottom["rank_note"], bottom["top_month_note"]) == (
            "#1,200",
            f"Among 1,200 {kinds}",
            "1 play",
        ), page
        # And no other text of the page's queries holds a bare run of four digits, for the
        # first of the list and for the last.
        assert bare_figures(con, page, asked(first)) == [], page
        assert bare_figures(con, page, asked(last[ID_COLUMN[page]])) == [], page


def test_the_starting_places_are_one_text_on_the_artists_and_the_songs_page():
    # The two queries are copied between the two pages. The song's are the artist's with
    # the song's key in place of the artist's and "the song's" for "the artist's", and
    # nothing else: a fix made on one page and not on the other fails here.
    artist, song = page_queries(ARTIST), page_queries(SONG)
    for name in ("place_state", "places"):
        assert "track_id" not in artist[name] and "song" not in artist[name], name
        assert artist[name].count("artist_id") >= 2, name
        assert artist[name].count("the artist's") >= 1, name
        # The artist's page names its artist in those two ways and no other. What is left
        # is a starting place: a play started from an artist's page on Spotify.
        left = artist[name].replace("artist_id", "").replace("the artist's", "")
        for place in ("'Artist pages'", "'artist'", "an artist's page"):
            left = left.replace(place, "")
        assert "artist" not in left.lower(), name
        as_the_songs = artist[name].replace("artist_id", "track_id").replace(
            "the artist's", "the song's"
        )
        assert song[name] == as_the_songs, name


# Shares, by hand.


def test_a_play_on_the_first_sync_day_is_in_the_plays_a_playlists_share_is_out_of(zone):
    # The first sync day is 2 March: a skip that says it was started from an album. The
    # same day holds a counted play with no starting place. `mine` has one play, on the
    # 3rd. So `mine` has 1 of the 2 counted plays since the first sync day: 50%, not the
    # 100% it would be with the first sync day's own play left out. The play on the 1st is
    # before it and is no part of the total.
    plays = [
        Play("2026-03-01", "a2"),
        Play("2026-03-02", "e1", counted=False, context="album"),
        Play("2026-03-02", "a2"),
        Play("2026-03-03", "a1", playlist="mine"),
    ]
    con = _site(zone, plays=plays)

    (listed,) = _q(con, PLAYLIST, "playlists")
    assert (listed["playlist_id"], listed["plays"], listed["share"]) == ("mine", 1, 0.5)
    assert _one(con, PLAYLIST, "chosen", "mine")["share"] == 0.5
    figures = _one(con, PLAYLIST, "figures", "mine")
    assert (figures["plays"], figures["share_note"]) == (1, "50.0% of plays since then")
    # The Charts page's row for the same playlist, all time, has the same share.
    (row,) = run_page_query(con, CHARTS, "ranking", picked("all", tab="playlists"))
    assert (row["item_id"], row["plays"], row["share"]) == ("mine", 1, 0.5)


def test_a_share_that_lands_on_a_half_rounds_up_on_each_page(zone):
    # 16 counted plays, all since the first sync day: one of Alpha, from `mine`, and 15 of
    # Zed. 1 in 16 is 6.25%, which is written 6.3%: a half rounds up, never down to 6.2%.
    plays = [Play("2026-03-02", "a1", playlist="mine")]
    plays += [Play("2026-03-03", "b1", context="album")] * 15
    con = _site(zone, plays=plays)

    assert _one(con, ARTIST, "chosen", "ada")["share"] == 1 / 16
    assert _one(con, ARTIST, "figures", "ada")["share_note"] == "6.3% of all plays"
    assert _one(con, SONG, "figures", "a1")["share_note"] == "6.3% of all plays"
    assert _one(con, PLAYLIST, "figures", "mine")["share_note"] == "6.3% of plays since then"
    # The rest: 15 in 16 is 93.75%, written 93.8%.
    assert _one(con, ARTIST, "figures", "bob")["share_note"] == "93.8% of all plays"
    assert _one(con, SONG, "figures", "b1")["share_note"] == "93.8% of all plays"

    # A share just under a half and just over one, so the rule is rounding and not cutting
    # off or always going up: 1 in 3 is 33.3% and 2 in 3 is 66.7%.
    thirds = _site(
        zone,
        plays=[
            Play("2026-03-02", "a1", playlist="mine"),
            Play("2026-03-03", "b1", playlist="made"),
            Play("2026-03-03", "b1", playlist="made"),
        ],
    )
    assert _one(thirds, ARTIST, "figures", "ada")["share_note"] == "33.3% of all plays"
    assert _one(thirds, ARTIST, "figures", "bob")["share_note"] == "66.7% of all plays"
    assert _one(thirds, SONG, "figures", "a1")["share_note"] == "33.3% of all plays"
    assert _one(thirds, SONG, "figures", "b1")["share_note"] == "66.7% of all plays"
    assert _one(thirds, PLAYLIST, "figures", "mine")["share_note"] == "33.3% of plays since then"
    assert _one(thirds, PLAYLIST, "figures", "made")["share_note"] == "66.7% of plays since then"


# Real builds, with Evidence itself, on crafted warehouses. They need Node and the
# installed packages (`make dashboard-build` installs them), so they run on the laptop and
# are skipped in CI's `test` job, which has neither. CI's `dashboard` job builds the site
# from the default fake data.
#
# A built page holds the most played item's rows, out of sight behind the wrapper until the
# browser has read the address. What a table's cells and a chart show is drawn in the
# browser, so the built file holds a heading, the sentences and the totals.

# The links from the Overview and from the Charts page: every artist, song and playlist
# name they list opens that item's page, by its ID.

OVERVIEW = "index.md"
TABS = ("songs", "artists", "albums", "playlists")


def _to(kind, item):
    """The address of an item's page, as a query writes it: the ID percent-encoded."""
    return f"/{kind}/?id={quote(item, safe='')}"


def _listed(con, page, name, *columns, **choice):
    rows = run_page_query(con, page, name, picked("all", **choice))
    return [tuple(row[column] for column in columns) for row in rows]


def test_every_name_the_overview_lists_links_to_its_page_by_id(zone):
    # All time, on the small history: Alpha 6, Beta 3, Gamma 2, then one play each, where
    # the name that sorts first goes first. The two Zeds and the two Bobs are told apart by
    # the ID in the link, never by the name. `n1` has no artist: its row has no artist link.
    con = _site(zone)
    ada, bob, cy = _to("artist", "ada"), _to("artist", "bob"), _to("artist", "cy")
    assert _listed(con, OVERVIEW, "top_songs", "song", "song_link", "artist", "artist_link") == [
        ("Alpha", _to("song", "a1"), "Ada", ada),
        ("Beta", _to("song", "a2"), "Ada", ada),
        ("Gamma", _to("song", "a3"), "Ada", ada),
        (NO_NAME, _to("song", "n1"), NO_ARTIST, None),
        ("Old", _to("song", "old1"), "Dee", _to("artist", "dee")),
        ("Zed", _to("song", "b1"), "Bob", bob),
        ("Zed", _to("song", "c1"), "Bob", cy),
    ]
    assert _listed(con, OVERVIEW, "top_artists", "artist", "artist_link") == [
        ("Ada", ada),
        ("Bob", bob),
        ("Bob", cy),
        ("Dee", _to("artist", "dee")),
    ]
    assert _listed(con, OVERVIEW, "top_playlists", "playlist", "playlist_link") == [
        ("Mine", _to("playlist", "mine")),
        ("Spotify-made playlist", _to("playlist", "made")),
    ]


def test_a_new_favourites_card_links_its_song_and_its_artist_by_id(zone):
    # Two songs with 8 plays in their first days: one by Ada, one with no artist yet.
    plays = [Play("2026-03-01", "s1")] * 9 + [Play("2026-03-02", "s2")] * 8
    con = load_sources(
        crafted_warehouse(
            plays,
            "2026-03-31",
            time_zone=zone,
            artists={"s1": ["ada"], "s2": []},
            track_names={"s1": "One", "s2": ""},
        )
    )
    cards = _listed(con, OVERVIEW, "new_favourites", "song", "song_link", "artist", "artist_link")
    assert cards == [
        ("One", _to("song", "s1"), "Ada", _to("artist", "ada")),
        (NO_NAME, _to("song", "s2"), NO_ARTIST, None),
    ]


def test_every_name_the_charts_page_lists_links_to_its_page_by_id(zone):
    con = _site(zone)
    ada, bob, cy = _to("artist", "ada"), _to("artist", "bob"), _to("artist", "cy")

    def top(tab):
        return _listed(con, CHARTS, "top", "name", "name_link", "detail", "detail_link", tab=tab)

    # Songs: the name opens the song's page and the artist beside it the artist's.
    assert top("songs") == [
        ("Alpha", _to("song", "a1"), "Ada", ada),
        ("Beta", _to("song", "a2"), "Ada", ada),
        ("Gamma", _to("song", "a3"), "Ada", ada),
        (NO_NAME, _to("song", "n1"), NO_ARTIST, None),
        ("Old", _to("song", "old1"), "Dee", _to("artist", "dee")),
        ("Zed", _to("song", "b1"), "Bob", bob),
        ("Zed", _to("song", "c1"), "Bob", cy),
    ]
    # Artists: nothing is beside the name.
    assert top("artists") == [
        ("Ada", ada, "", None),
        ("Bob", bob, "", None),
        ("Bob", cy, "", None),
        ("Dee", _to("artist", "dee"), "", None),
    ]
    # Albums: an album has no page, so its name is no link. Its artist beside it is one
    # when that artist has a page: Ada, Cy and Dee each have a counted play of a song of
    # their own. `comp` is a compilation: its artist is "Various", who is the primary
    # artist of no song, so has no page, and the name beside the album is no link.
    albums = top("albums")
    assert [row[1:] for row in albums] == [
        (None, "Ada", ada),
        (None, "Various", None),
        (None, "Bob", cy),
        (None, "Dee", _to("artist", "dee")),
    ]
    assert "various" not in {row["artist_id"] for row in _q(con, ARTIST, "artists")}
    assert _one(con, ARTIST, "chosen", "various")["state"] == "missing"
    # Playlists: the owner beside the name is no artist, song or playlist, and no link.
    assert top("playlists") == [
        ("Mine", _to("playlist", "mine"), "Me", None),
        ("Spotify-made playlist", _to("playlist", "made"), "", None),
    ]

    # The number one of every month, newest first: the same links, tab by tab.
    def ones(tab):
        return _listed(
            con, CHARTS, "number_ones", "name", "name_link", "detail", "detail_link", tab=tab
        )

    assert ones("songs") == [
        ("Alpha", _to("song", "a1"), "Ada", ada),
        ("Beta", _to("song", "a2"), "Ada", ada),
        ("Alpha", _to("song", "a1"), "Ada", ada),
    ]
    assert ones("artists") == [("Ada", ada, "", None)] * 3
    assert [row[1:] for row in ones("albums")][:2] == [(None, "Ada", ada)] * 2
    assert {row[1] for row in ones("albums")} == {None}
    # A month whose most played album is the compilation: "Various" beside it is no link.
    comp = _site(zone, plays=[Play("2026-03-03", "b1"), Play("2026-03-04", "a3")])
    assert _listed(
        comp, CHARTS, "number_ones", "name_link", "detail", "detail_link", tab="albums"
    ) == [(None, "Various", None)]
    assert ones("playlists") == [("Mine", _to("playlist", "mine"), "Me", None)]


def test_a_month_with_no_number_one_has_no_link(zone):
    # Plays in January and in March, none in February.
    plays = [Play("2026-01-05", "s"), Play("2026-03-05", "s")]
    con = load_sources(crafted_warehouse(plays, "2026-03-31", time_zone=zone))
    for tab in ("songs", "artists", "albums"):
        rows = _listed(con, CHARTS, "number_ones", "name", "name_link", "detail_link", tab=tab)
        assert rows[1] == ("No counted play this month", None, None), tab
        assert (rows[0][1] is None) == (tab == "albums"), tab


def test_an_odd_id_is_percent_encoded_in_every_link_of_the_overview_and_the_charts_page(zone):
    # The ID with the characters that mean something in an address, as the detail pages'
    # own test has it. 8 plays make the song a new favourite too.
    artist, song, playlist = ODD_IDS["artist"], ODD_IDS["song"], ODD_IDS["playlist"]
    con = load_sources(
        crafted_warehouse(
            [Play("2026-03-01", song, playlist=playlist)] * 8,
            "2026-03-02",
            time_zone=zone,
            artists={song: [artist]},
            artist_names={artist: "Ada"},
            track_names={song: "Alpha"},
            playlists={playlist: "Mine"},
        )
    )
    links = {
        (OVERVIEW, "new_favourites", "song_link", "songs"): ("song", song),
        (OVERVIEW, "new_favourites", "artist_link", "songs"): ("artist", artist),
        (OVERVIEW, "top_songs", "song_link", "songs"): ("song", song),
        (OVERVIEW, "top_songs", "artist_link", "songs"): ("artist", artist),
        (OVERVIEW, "top_artists", "artist_link", "songs"): ("artist", artist),
        (OVERVIEW, "top_playlists", "playlist_link", "songs"): ("playlist", playlist),
        (CHARTS, "top", "name_link", "songs"): ("song", song),
        (CHARTS, "top", "detail_link", "songs"): ("artist", artist),
        (CHARTS, "top", "name_link", "artists"): ("artist", artist),
        (CHARTS, "top", "detail_link", "albums"): ("artist", artist),
        (CHARTS, "top", "name_link", "playlists"): ("playlist", playlist),
        (CHARTS, "number_ones", "name_link", "songs"): ("song", song),
        (CHARTS, "number_ones", "detail_link", "songs"): ("artist", artist),
        (CHARTS, "number_ones", "name_link", "artists"): ("artist", artist),
        (CHARTS, "number_ones", "detail_link", "albums"): ("artist", artist),
        (CHARTS, "number_ones", "name_link", "playlists"): ("playlist", playlist),
    }
    for (page, name, column, tab), (kind, item) in links.items():
        ((link,),) = _listed(con, page, name, column, tab=tab)
        assert link == _to(kind, item), (page, name, column, tab)
        assert re.fullmatch(r"/[a-z]+/\?id=[A-Za-z0-9._~%-]+", link), link
        # What the browser hands the page for that address is the ID, whole.
        assert parse_qs(urlsplit(link).query, keep_blank_values=True) == {"id": [item]}
    # Every link the two pages' queries write goes through the same call, and none is made
    # from a name.
    for page in (OVERVIEW, CHARTS):
        text = _page_text(page)
        written = re.findall(r"'/(artist|song|playlist)/\?id=' \|\| (\S+)", text)
        assert written, page
        for kind, what in written:
            assert re.fullmatch(r"url_encode\([a-z_.]+_id\)", what), (page, what)
            assert ("track" if kind == "song" else kind) in what, (page, kind, what)
        assert len(written) == text.count("?id='") == text.count("url_encode("), page
    # Nothing is added to the Habits page to make a link.
    assert "?id=" not in _page_text("habits.md") and "url_encode" not in _page_text("habits.md")


def test_the_overview_and_the_charts_page_show_the_word_for_a_missing_or_an_empty_name(zone):
    # The history with holes: two songs with no name (one empty, one missing), an artist
    # and an album with an empty name, and a playlist with one. Each is a row that links to
    # its page, so each has a word to click.
    con = _with_holes(zone)
    ada, nobody = _to("artist", "ada"), _to("artist", "nobody")
    songs = [
        ("Other", _to("song", "s-other"), NO_NAME, nobody),
        (NO_NAME, _to("song", "s-empty"), "Ada", ada),
        (NO_NAME, _to("song", "s-none"), "Ada", ada),
        ("Named", _to("song", "s-album"), "Ada", ada),
        ("Bare", _to("song", "s-bare"), "Ada", ada),
    ]
    artists = [("Ada", ada), (NO_NAME, nobody)]
    playlists = [
        (NO_NAME, _to("playlist", "blank")),
        ("Spotify-made playlist", _to("playlist", "made")),
    ]
    assert (
        _listed(con, OVERVIEW, "top_songs", "song", "song_link", "artist", "artist_link") == songs
    )
    assert _listed(con, OVERVIEW, "top_artists", "artist", "artist_link") == artists
    assert _listed(con, OVERVIEW, "top_playlists", "playlist", "playlist_link") == playlists

    def top(tab, *columns):
        return _listed(con, CHARTS, "top", *columns, tab=tab)

    assert top("songs", "name", "name_link", "detail", "detail_link") == songs
    assert top("artists", "name", "name_link") == artists
    assert top("albums", "name", "name_link", "detail", "detail_link") == [
        ("One", None, "Ada", ada),
        (NO_NAME, None, "Ada", ada),
    ]
    assert top("playlists", "name", "name_link") == playlists

    # One song whose own name, its artist's, its album's and its playlist's are all the
    # empty text: every list of both pages shows the word, and so does the number one of
    # its month.
    con = load_sources(
        crafted_warehouse(
            [Play("2026-03-01", "s", playlist="p")] * 8,
            "2026-03-02",
            time_zone=zone,
            artists={"s": ["r"]},
            artist_names={"r": ""},
            track_names={"s": ""},
            albums={"s": "al"},
            album_names={"al": ""},
            playlists={"p": ""},
        )
    )
    shown = {
        (OVERVIEW, "new_favourites", "songs"): ("song", "artist"),
        (OVERVIEW, "top_songs", "songs"): ("song", "artist"),
        (OVERVIEW, "top_artists", "songs"): ("artist",),
        (OVERVIEW, "top_playlists", "songs"): ("playlist",),
        (CHARTS, "top", "songs"): ("name", "detail"),
        (CHARTS, "top", "artists"): ("name",),
        (CHARTS, "top", "albums"): ("name", "detail"),
        (CHARTS, "top", "playlists"): ("name",),
        (CHARTS, "number_ones", "songs"): ("name", "detail"),
        (CHARTS, "number_ones", "artists"): ("name",),
        (CHARTS, "number_ones", "albums"): ("name", "detail"),
        (CHARTS, "number_ones", "playlists"): ("name",),
    }
    for (page, name, tab), columns in shown.items():
        (row,) = _listed(con, page, name, *columns, tab=tab)
        assert row == (NO_NAME,) * len(columns), (page, name, tab)


def test_an_empty_name_has_one_place_on_the_overview_the_charts_page_and_its_own_page(zone):
    # Two songs tie on one play, by two artists, from two playlists. One of each has the
    # empty text for a name and the other is "(aaa". As the warehouse has them the empty
    # name sorts first. As they are shown, "(aaa" would sort before "(no name)". Every page
    # puts them in order by the name as the warehouse has it, so each has one place.
    con = load_sources(
        crafted_warehouse(
            [Play("2026-03-01", "s-b", playlist="p-b"), Play("2026-03-01", "s-a", playlist="p-a")],
            "2026-03-02",
            time_zone=zone,
            artists={"s-a": ["r-a"], "s-b": ["r-b"]},
            artist_names={"r-a": "(aaa", "r-b": ""},
            track_names={"s-a": "(aaa", "s-b": ""},
            playlists={"p-a": "(aaa", "p-b": ""},
        )
    )
    for kind, prefix, list_name, label, tab, page in (
        ("song", "s", "top_songs", "song", "songs", SONG),
        ("artist", "r", "top_artists", "artist", "artists", ARTIST),
        ("playlist", "p", "top_playlists", "playlist", "playlists", PLAYLIST),
    ):
        order = [(NO_NAME, _to(kind, f"{prefix}-b")), ("(aaa", _to(kind, f"{prefix}-a"))]
        assert _listed(con, OVERVIEW, list_name, label, f"{label}_link") == order, kind
        assert _listed(con, CHARTS, "top", "name", "name_link", tab=tab) == order, kind
        own = [row["link"] for row in _q(con, page, PICKER[page])]
        assert own == [link for _, link in order], kind


def test_an_album_with_no_name_is_no_name_and_no_album_yet_is_only_a_song_with_no_album(zone):
    # Four songs by Ada, on an album with an empty name, on one whose name is missing, on a
    # named one, and on no album. "Yet" is true only of the last: the others have an album,
    # whose name is what is missing, so they say "(no name)", as the Charts page's Albums
    # tab does for the same albums.
    con = load_sources(
        crafted_warehouse(
            [
                *[Play("2026-03-01", "s-empty")] * 4,
                *[Play("2026-03-01", "s-none")] * 3,
                *[Play("2026-03-01", "s-named")] * 2,
                Play("2026-03-01", "s-loose", playlist="mix"),
                Play("2026-03-01", "s-empty", playlist="mix"),
            ],
            "2026-03-02",
            time_zone=zone,
            artists={song: ["ada"] for song in ("s-empty", "s-none", "s-named", "s-loose")},
            albums={
                "s-empty": "al-empty",
                "s-none": "al-none",
                "s-named": "al-named",
                "s-loose": None,
            },
            album_names={"al-empty": "", "al-none": None, "al-named": "Named"},
        )
    )
    wanted = {"s-empty": NO_NAME, "s-none": NO_NAME, "s-named": "Named", "s-loose": NO_ALBUM}
    # The artist's page, in its table of songs.
    songs = _q(con, ARTIST, "songs", "ada")
    assert {row["link"].split("?id=")[1]: row["album"] for row in songs} == wanted
    # Each song's own page, in its header.
    assert {song: _one(con, SONG, "figures", song)["album"] for song in wanted} == wanted
    # The Charts page: the two albums with no name are "(no name)" on the Albums tab, and a
    # song with no album is in no row of it.
    albums = _listed(con, CHARTS, "top", "name", "plays", tab="albums")
    assert albums == [(NO_NAME, 5), (NO_NAME, 3), ("Named", 2)]
    # The playlist's page names no album: its songs have their artist beside them.
    for row in _q(con, PLAYLIST, "songs", "mix"):
        assert "album" not in row and NO_ALBUM not in row.values()
    # And "(no album yet)" is written once on each of the two pages that show an album,
    # behind the one test of whether the song has one.
    for page in (ARTIST, SONG):
        text = (PAGES / page).read_text()
        assert text.count(NO_ALBUM) == 1, page
        assert f"album_id is null then '{NO_ALBUM}'" in text, page
    assert NO_ALBUM not in (PAGES / PLAYLIST).read_text()


def test_a_missing_name_in_a_tie_has_one_place_on_the_overview_the_charts_page_and_its_own_page(
    zone,
):
    # Two songs tie on one play, by two artists, from two playlists. One song and one
    # artist have no name at all and the other of each is called "A". A missing name is
    # ordered as the word it shows as, "(no name)", which sorts before "A": on the
    # Overview, on the Charts page and in the list on its own page alike. Left as the
    # warehouse has it, a missing name would sort last, and the Overview's second would
    # link to a page that says "#1".
    #
    # A playlist's name is never missing on a page: every playlist played from has its row,
    # and one with no name is one Spotify made, which the source query gives its own words.
    # Those words are what it is ordered by on all three, before "T" here.
    warehouse = crafted_warehouse(
        [Play("2026-03-01", "s-a", playlist="p-a"), Play("2026-03-01", "s-n", playlist="p-n")],
        "2026-03-02",
        time_zone=zone,
        artists={"s-a": ["r-a"], "s-n": ["r-n"]},
        artist_names={"r-a": "A"},
        track_names={"s-a": "A", "s-n": None},
        playlists={"p-a": "T", "p-n": None},
    )
    # The crafted warehouse names every artist: take one name away.
    warehouse.execute("update marts.dim_artist set artist_name = null where artist_id = 'r-n'")
    con = load_sources(warehouse)
    for kind, list_name, label, tab, page, order in (
        ("song", "top_songs", "song", "songs", SONG, [(NO_NAME, "s-n"), ("A", "s-a")]),
        ("artist", "top_artists", "artist", "artists", ARTIST, [(NO_NAME, "r-n"), ("A", "r-a")]),
        (
            "playlist",
            "top_playlists",
            "playlist",
            "playlists",
            PLAYLIST,
            [("Spotify-made playlist", "p-n"), ("T", "p-a")],
        ),
    ):
        order = [(name, _to(kind, item)) for name, item in order]
        assert _listed(con, OVERVIEW, list_name, label, f"{label}_link") == order, kind
        assert _listed(con, CHARTS, "top", "name", "name_link", tab=tab) == order, kind
        own = _q(con, page, PICKER[page])
        assert [(row["place"], row["link"]) for row in own] == [
            (place, link) for place, (_, link) in enumerate(order, start=1)
        ], kind
        # The place a page gives its own item is the one the two lists give it.
        for place, (_, link) in enumerate(order, start=1):
            item = unquote(link.split("?id=")[1])
            assert _one(con, page, "figures", item)["rank"] == f"#{place}", (kind, item)


# A history with every kind of hole a link could fall into. `comp` is a compilation, whose
# artist "Various" is the primary artist of no song. `quiet-album` is by Quiet, whose own
# song was only ever skipped. `guest-album` is by Guest, who is on a played song but never
# its primary artist. None of the three has a page. `s-solo` has no artist, `s-loose` no
# album, `s-empty` an empty name and `s-none` none. `blank` is a playlist with an empty
# name, `made` one Spotify made, and `gone` one with a name like any other.
HOLES_PLAYS = [
    *[Play("2026-03-01", "s-comp", playlist="blank")] * 9,
    *[Play("2026-03-02", "s-quiet", playlist="made")] * 8,
    *[Play("2026-03-03", "s-guest", playlist="gone")] * 8,
    *[Play("2026-03-04", "s-solo")] * 8,
    Play("2026-03-05", "s-loose", context="album"),
    Play("2026-03-05", "s-empty", context="artist"),
    Play("2026-03-05", "s-none"),
    Play("2026-03-05", "quiet-own", counted=False),
    Play("2026-02-10", "s-comp"),
]
HOLES = {
    "artists": {
        "s-comp": ["ada"],
        "s-quiet": ["ada"],
        "s-guest": ["bob", "guest"],
        "s-solo": [],
        "s-loose": ["bob"],
        "s-empty": ["nameless"],
        "s-none": ["bob"],
        "quiet-own": ["quiet"],
    },
    "artist_names": {"nameless": ""},
    "track_names": {"s-empty": "", "s-none": None},
    "albums": {
        "s-comp": "comp",
        "s-quiet": "quiet-album",
        "s-guest": "guest-album",
        "s-solo": "solo-album",
        "s-loose": None,
        "quiet-own": "quiet-album",
    },
    "album_artists": {
        "comp": ["various"],
        "quiet-album": ["quiet"],
        "guest-album": ["guest"],
        "solo-album": [],
    },
    "playlists": {"blank": "", "made": None},
}
LINK_QUERIES = [
    (OVERVIEW, "new_favourites"),
    (OVERVIEW, "top_songs"),
    (OVERVIEW, "top_artists"),
    (OVERVIEW, "top_playlists"),
    (CHARTS, "ranking"),
    (CHARTS, "top"),
    (CHARTS, "number_ones"),
]


def _dead_links(con, first_day, last_day):
    """(every link a list of the Overview or the Charts page gives, those with no page).

    Each link is (kind, ID) as the browser reads the address. An item has a page when the
    list on that kind's own page holds it: the rule that decides who gets one. Every query
    that gives an address is run for every period, and the Charts page's behind every tab.
    A detail page's own links are checked the same way, for every item its list holds.
    """
    listed = {
        SLUGS[page]: {row[ID_COLUMN[page]] for row in _q(con, page, PICKER[page])}
        for page in DETAILS
    }
    links, dead = set(), set()

    def read(rows, where):
        for row in rows:
            for column, address in row.items():
                if not (column == "link" or column.endswith("_link")) or address is None:
                    continue
                found = re.fullmatch(r"/(artist|song|playlist)/\?id=(.*)", address)
                assert found, (where, column, address)
                link = (found.group(1), unquote(found.group(2)))
                links.add(link)
                if link[1] not in listed[link[0]]:
                    dead.add((*where, column, *link))

    for period in PERIODS:
        for page, name in LINK_QUERIES:
            for tab in TABS if page == CHARTS else TABS[:1]:
                inputs = picked(
                    period,
                    month=last_day[:7],
                    custom_from=first_day,
                    custom_to=last_day,
                    tab=tab,
                )
                read(run_page_query(con, page, name, inputs), (page, name, tab, period))
    for page in DETAILS:
        for name in page_queries(page):
            for item in sorted(listed[SLUGS[page]]):
                read(_q(con, page, name, item), (page, name, item))
    return links, dead, listed


def test_every_link_names_an_item_that_has_a_page_on_a_history_with_holes(zone):
    con = load_sources(crafted_warehouse(HOLES_PLAYS, "2026-03-05", time_zone=zone, **HOLES))
    links, dead, listed = _dead_links(con, "2026-02-10", "2026-03-05")
    assert sorted(dead) == []
    # Who has a page: Ada, Bob and the artist with no name. Not Various, Quiet or Guest.
    assert listed["artist"] == {"ada", "bob", "nameless"}
    assert listed["song"] == {
        "s-comp",
        "s-quiet",
        "s-guest",
        "s-solo",
        "s-loose",
        "s-empty",
        "s-none",
    }
    assert listed["playlist"] == {"blank", "made", "gone"}
    # And every one of them is linked to from somewhere, so the check above saw each kind.
    assert links == {(kind, item) for kind, items in listed.items() for item in items}
    # The three albums whose artist has no page are on the Albums tab with that artist's
    # name beside them and no address.
    albums = _listed(con, CHARTS, "top", "name", "detail", "detail_link", tab="albums")
    assert [row for row in albums if row[2] is None] == [
        ("Comp", "Various", None),
        ("Guest Album", "Guest", None),
        ("Quiet Album", "Quiet", None),
        ("Solo Album", "", None),
    ]
    # An album by an artist with a page keeps its link, a missing name included.
    assert ("S Empty Album", NO_NAME, _to("artist", "nameless")) in albums


def test_every_link_names_an_item_that_has_a_page_on_the_fake_warehouse(built, tmp_path):
    copy = tmp_path / "listening.duckdb"
    shutil.copy(built["warehouse"], copy)
    con = load_sources(duckdb.connect(str(copy)))
    first, last = con.execute(
        "select min(date_nz), max(date_nz) from backtrack.plays"
    ).fetchall()[0]
    links, dead, listed = _dead_links(con, str(first), str(last))
    assert sorted(dead) == []
    assert links == {(kind, item) for kind, items in listed.items() for item in items}
    assert all(len(items) >= 3 for items in listed.values())
    # The fake catalogue has a compilation: an album whose artist is the primary artist of
    # no song. It is on the Albums tab with that name beside it and no address.
    albums = _listed(con, CHARTS, "top", "name", "detail", "detail_link", tab="albums")
    unlinked = [(name, detail) for name, detail, link in albums if detail and link is None]
    assert unlinked, albums


def test_no_link_of_the_overview_or_the_charts_page_is_without_text(zone):
    # Whatever the names are, a cell with an address has text to click, on every list.
    for con in (_site(zone), _with_holes(zone)):
        pairs = [
            (OVERVIEW, "top_songs", "songs", "song", "song_link"),
            (OVERVIEW, "top_songs", "songs", "artist", "artist_link"),
            (OVERVIEW, "top_artists", "songs", "artist", "artist_link"),
            (OVERVIEW, "top_playlists", "songs", "playlist", "playlist_link"),
        ]
        for name in ("top", "number_ones"):
            for tab in TABS:
                pairs += [
                    (CHARTS, name, tab, "name", "name_link"),
                    (CHARTS, name, tab, "detail", "detail_link"),
                ]
        for page, name, tab, label, link in pairs:
            rows = _listed(con, page, name, label, link, tab=tab)
            assert rows, (page, name, tab)
            for text, address in rows:
                assert text is not None, (page, name, tab)
                assert not (address and not text.strip()), (page, name, tab, address)
                if address:
                    assert re.fullmatch(r"/(artist|song|playlist)/\?id=\S+", address), address


LINK_CLASS = 'class="text-primary hover:brightness-110"'
OVERVIEW_TABLES = """\
<DataTable data={top_songs} title="Top songs" rows=10 downloadable=false sortable=false \
emptySet=pass emptyMessage="No plays in this period.">
    <Column id=rank title="#" align=left fmt=num0 />
    <Column id=song_link title="Song" contentType=link linkLabel=song wrap=true />
    <Column id=artist_link title="Artist" contentType=link linkLabel=artist wrap=true />
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>

<DataTable data={top_artists} title="Top artists" rows=10 downloadable=false sortable=false \
emptySet=pass emptyMessage="No plays in this period.">
    <Column id=rank title="#" align=left fmt=num0 />
    <Column id=artist_link title="Artist" contentType=link linkLabel=artist wrap=true />
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>
"""
OVERVIEW_PLAYLISTS = """\
<DataTable data={top_playlists} title="Top playlists" rows=10 downloadable=false \
sortable=false emptySet=pass emptyMessage="No plays from a playlist in this period.">
    <Column id=rank title="#" align=left fmt=num0 />
    <Column id=playlist_link title="Playlist" contentType=link linkLabel=playlist wrap=true />
    <Column id=plays title="Plays" fmt=num0 />
</DataTable>
"""
# A card's two names. The song always has a page. A song with no artist yet has no artist
# link, and its words stay plain text.
CARD_NAMES = (
    f'<div class="font-medium"><a href={{song.song_link}} {LINK_CLASS}>{{song.song}}</a></div>\n'
    '<div class="text-xs text-base-content-muted">{#if song.artist_link}'
    f"<a href={{song.artist_link}} {LINK_CLASS}>{{song.artist}}</a>"
    "{:else}{song.artist}{/if}</div>\n"
)


def test_the_overview_and_the_charts_page_draw_each_name_as_a_link_in_the_tables_own_flow():
    overview, charts = _page_text(OVERVIEW), _page_text(CHARTS)
    assert OVERVIEW_TABLES in overview and OVERVIEW_PLAYLISTS in overview
    assert overview.count("<DataTable ") == 3
    # The cards are written by hand, so their links are too: the only two on the page,
    # each to an address a query made, in the colour Evidence's own table gives a link.
    assert CARD_NAMES in overview
    assert re.findall(r"<a [^>]*>", overview) == [
        f"<a href={{song.song_link}} {LINK_CLASS}>",
        f"<a href={{song.artist_link}} {LINK_CLASS}>",
    ]
    assert re.findall(r"<a [^>]*>", QUERY_BLOCK.sub("", charts)) == []
    for page, text in ((OVERVIEW, overview), (CHARTS, charts)):
        columns = re.findall(r"<Column ([^>]*)/>", text)
        links = [column for column in columns if "contentType=link" in column]
        assert links, page
        for column in links:
            # The cell shows the name and goes to the address: the column is named after
            # the address, and its label is the name beside it.
            assert re.fullmatch(
                r'id=(\w+)_link title="[A-Z][a-z]+" contentType=link linkLabel=\w+ wrap=true ',
                column,
            ), column
        # The link is a cell of the table's own flow, never the table's row link, which
        # adds a column that scrolls a phone sideways. It opens in the same tab, so Back
        # returns to the list.
        assert not re.search(r"<DataTable [^>]*\blink=", text), page
        assert "openInNewTab" not in text and "target=" not in QUERY_BLOCK.sub("", text), page
        # A table with a link column is not sorted by a click on a heading: the Name
        # heading would sort by the address under the name, which is by ID.
        for table in re.findall(r"<DataTable [^>]*>", text):
            assert " sortable=false " in table, table
    # Each of the Overview's names is drawn from the column the query made for it.
    drawn = re.findall(r"<Column (id=\w+) [^>]*contentType=link[^>]*/>", overview)
    assert drawn == [
        "id=song_link",
        "id=artist_link",
        "id=artist_link",
        "id=playlist_link",
    ]


SLUGS = {ARTIST: "artist", SONG: "song", PLAYLIST: "playlist"}


def _built(build, page):
    """What a built page says, with a quote written as itself, and its HTML as built.

    The text runs from the freshness line to the end of the page's own part: the rows the
    file carries for the browser come after it, and are no part of what the page says.
    """
    text = built_text(build, SLUGS[page]).replace("&#39;", "'").replace("&quot;", '"')
    text = text[text.index("Data as of") :].split('{"status"')[0]
    html = (build / SLUGS[page] / "index.html").read_text(encoding="utf-8")
    return text, html


def _passed(result):
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    # No query of any page failed: the build printed no line that says one did.
    assert QUERY_FAILED not in result.stdout + result.stderr


MARKUP = "<b>x</b>"
QUOTES = "It's \"the\" one"
HOSTILE_PLAYS = [
    *[Play("2026-03-01", "t1", playlist="quo") for _ in range(5)],
    Play("2026-03-02", "t2", playlist="quo"),
    Play("2026-03-02", "t3", context="album"),
    Play("2026-03-02", "long-1"),
    Play("2026-03-02", "long-2", playlist="made"),
]
HOSTILE = {
    "artists": {track: ["tag"] for track in ("t1", "t2", "t3", "long-1", "long-2")},
    "artist_names": {"tag": MARKUP},
    "track_names": {
        "t1": "A & B",
        "t2": MARKUP,
        "t3": QUOTES,
        "long-1": "L" * 90,
        "long-2": "long " * 30,
    },
    "albums": {track: "al" for track in ("t1", "t2", "t3", "long-1", "long-2")},
    "album_names": {"al": "<i>al</i>"},
    "album_artists": {"al": ["tag"]},
    "covers": {"al": "https://img.example/al?a=1&b=2", "quo": None},
    "playlists": {"quo": QUOTES, "made": None},
    "playlist_owners": {"quo": "O'Neil & \"Co\""},
}


def _internal_links(html):
    """Every link of a built page to another page of the site: (its path, its ID or None).

    The ID is as the browser hands it to the page: a link holds it percent-encoded.
    """
    links = set()
    for href in re.findall(r'<a [^>]*?href="(/[^"]*)"', html):
        path, _, query = href.replace("&amp;", "&").partition("?")
        if path.startswith("/_app/") or "." in path.rsplit("/", 1)[-1] or "#" in path:
            continue
        links.add((path.strip("/"), unquote(query.removeprefix("id=")) if query else None))
    return links


@needs_node
def test_the_strict_build_draws_names_that_look_like_markup_and_no_link_is_dead(tmp_path):
    result, build = strict_build(tmp_path, HOSTILE_PLAYS, "2026-03-02", **HOSTILE)
    _passed(result)

    # Each name is on its page as the text it is: the heading, the sentences and the
    # cards. The built files hold its `<` and its `&` written out, so it is never a tag.
    artist, artist_html = _built(build, ARTIST)
    assert "Data as of 2 March 2026 &lt;b>x&lt;/b> First played on 1 Mar 2026" in artist
    song, song_html = _built(build, SONG)
    assert "Data as of 2 March 2026 A &amp; B On the album &lt;i>al&lt;/i> ." in song
    assert "Artist &lt;b>x&lt;/b> Plays, all time 5 " in song
    playlist, playlist_html = _built(build, PLAYLIST)
    assert (
        'Data as of 2 March 2026 It\'s "the" one By O\'Neil &amp; "Co". Counted since the '
        "first play that says where it was started from, on 1 Mar 2026."
    ) in playlist
    for page in DETAILS:
        text, html = _built(build, page)
        for tag in ("<b>x</b>", "<i>al</i>"):
            assert tag not in html, f"{page}: {tag}"
        # The figures are in the file and out of sight: the wrapper is closed until the
        # browser has read the address.
        assert html.count('<div style="display: none">') == 1, page
        assert "Not found" not in text and "Back to Charts" not in text, page
    # The cover in each header is the markup the page's one block writes, as it is: the
    # image's address with its `&` written out, and a plain square for no image.
    background = "url('https://img.example/al?a=1&amp;b=2') center / contain no-repeat\"></a>"
    assert background in artist_html
    assert background in song_html
    for html in (artist_html, song_html, playlist_html):
        assert "<img" not in html.split('id="every-')[0].split("Data as of")[1]
    assert '<span title="No cover" style="display: block; ' in playlist_html

    # The nav lists the four pages in order, and no detail page.
    home = (build / "index.html").read_text(encoding="utf-8")
    nav = re.findall(r'<a [^>]*href="(/[a-z-]*)"[^>]*>\s*([^<]*?)\s*</a>', home)
    assert list(dict.fromkeys(nav)) == [
        ("/", "Home"),
        ("/charts", "Charts"),
        ("/habits", "Habits"),
        ("/data-health", "Data health"),
    ]

    # No dead link: every link from any built page to another page of the site names a
    # page that was built, and an ID in it is one that page's picker lists.
    con = load_sources(crafted_warehouse(HOSTILE_PLAYS, "2026-03-02", **HOSTILE))
    listed = {
        SLUGS[page]: {row[ID_COLUMN[page]] for row in _q(con, page, PICKER[page])}
        for page in DETAILS
    }
    assert listed == {
        "artist": {"tag"},
        "song": {"t1", "t2", "t3", "long-1", "long-2"},
        "playlist": {"quo", "made"},
    }
    pages = sorted(path.parent for path in build.rglob("index.html"))
    assert len(pages) == 7
    walked = set()
    for folder in pages:
        built = (folder / "index.html").read_text(encoding="utf-8")
        for path, item in _internal_links(built):
            assert (build / path / "index.html").is_file(), (folder.name, path)
            if item is not None:
                assert item in listed[path], (folder.name, path, item)
            walked.add((path, item))
    # A built page holds the nav's links, the artist of the song it was built with, and
    # one hidden link for each row of each link column, which the stock table writes while
    # the site is built: SvelteKit checks every one of them.
    assert ("artist", "tag") in walked
    assert ("charts", None) in walked
    # The links are read from the queries too, for every item and not only the one a page
    # was built with: each names a page that was built and an ID that page lists.
    linked = set()
    for page in DETAILS:
        for name in page_queries(page):
            for item in listed[SLUGS[page]]:
                for row in _q(con, page, name, item):
                    for column in ("link", "artist_link"):
                        if row.get(column) is not None:
                            ((path, item_linked),) = _internal_links(
                                f'<a href="{escape(row[column])}">'
                            )
                            assert (build / path / "index.html").is_file(), (page, name)
                            assert item_linked in listed[path], (page, name, row[column])
                            linked.add((path, item_linked))
    # Each list's names are links, and so are the songs of an artist and of a playlist,
    # and the artist of a song: every ID listed is linked to from somewhere.
    for kind, ids in listed.items():
        assert {item for path, item in linked if path == kind} == ids, kind


LINKED_PLAYS = [
    # Two new favourites: one with the odd IDs, one with no artist yet and an empty name.
    *[Play("2026-03-01", ODD_IDS["song"], playlist=ODD_IDS["playlist"])] * 9,
    *[Play("2026-03-01", "bare")] * 8,
    Play("2026-03-02", "t2", playlist="made"),
]
# `t2` is on a compilation: the album's artist is "Various", who is the primary artist of
# no song and so has no page. `bare` is on an album whose artist's own songs were never
# played: no page either. Nothing may link to them.
LINKED = {
    "artists": {ODD_IDS["song"]: [ODD_IDS["artist"]], "bare": [], "t2": ["tag"]},
    "artist_names": {ODD_IDS["artist"]: MARKUP, "tag": "A & B"},
    "track_names": {ODD_IDS["song"]: QUOTES, "bare": "", "t2": MARKUP},
    "albums": {"t2": "comp", "bare": "unplayed-artists"},
    "album_artists": {"comp": ["various"], "unplayed-artists": ["quiet"]},
    "playlists": {ODD_IDS["playlist"]: "A & B", "made": None},
}


@needs_node
def test_no_link_of_any_built_page_is_dead_and_each_names_an_item_its_page_lists(tmp_path):
    result, build = strict_build(tmp_path, LINKED_PLAYS, "2026-03-02", **LINKED)
    _passed(result)
    con = load_sources(crafted_warehouse(LINKED_PLAYS, "2026-03-02", **LINKED))
    listed = {
        SLUGS[page]: {row[ID_COLUMN[page]] for row in _q(con, page, PICKER[page])}
        for page in DETAILS
    }
    assert listed == {
        "artist": {ODD_IDS["artist"], "tag"},
        "song": {ODD_IDS["song"], "bare", "t2"},
        "playlist": {ODD_IDS["playlist"], "made"},
    }

    # Every internal link of every built page: its page was built, and its ID is one that
    # page's list holds.
    pages = sorted(path.parent for path in build.rglob("index.html"))
    assert len(pages) == 7
    walked = {}
    for folder in pages:
        built = (folder / "index.html").read_text(encoding="utf-8")
        walked[folder.name] = _internal_links(built)
        assert walked[folder.name], folder.name
        for path, item in walked[folder.name]:
            assert (build / path / "index.html").is_file(), (folder.name, path)
            if item is not None:
                assert item in listed[path], (folder.name, path, item)
    # The Overview is built with its 30 days, which hold every play: each song, artist and
    # playlist is linked from it. The Charts page is built on its Songs tab: each song and
    # each artist is.
    every = {(kind, item) for kind, items in listed.items() for item in items}
    assert {link for link in walked["build"] if link[1] is not None} == every
    assert {link for link in walked["charts"] if link[1] is not None} == {
        link for link in every if link[0] != "playlist"
    }
    # Nothing on the Habits page or the Data health page links to an item.
    for page in ("habits", "data-health"):
        assert {link for link in walked[page] if link[1] is not None} == set(), page

    # The cards are in the built file as they are drawn: each name is the text of its link,
    # with its quotes and its `<` written out, and the song with no artist yet has its
    # words and no link.
    home = (build / "index.html").read_text(encoding="utf-8")
    song = quote(ODD_IDS["song"], safe="")
    artist = quote(ODD_IDS["artist"], safe="")
    plain = home.replace("&#39;", "'").replace("&quot;", '"')
    assert (
        f'<div class="font-medium"><a href="/song/?id={song}" {LINK_CLASS}>'
        "It's \"the\" one</a></div>"
    ) in plain
    assert f'<a href="/artist/?id={artist}" {LINK_CLASS}>&lt;b>x&lt;/b></a>' in plain
    assert f'<a href="/song/?id=bare" {LINK_CLASS}>(no name)</a>' in plain
    assert '<div class="text-xs text-base-content-muted">(no artist yet)</div>' in home
    assert "<b>x</b>" not in home

    # The links the browser draws later, on a tab or a period the build did not pick, are
    # read from the queries: for all time and on every tab, each names a page that was
    # built and an ID that page lists.
    linked = set()
    for page, name, tab in [
        (OVERVIEW, "new_favourites", "songs"),
        (OVERVIEW, "top_songs", "songs"),
        (OVERVIEW, "top_artists", "songs"),
        (OVERVIEW, "top_playlists", "songs"),
        *[(CHARTS, name, tab) for name in ("top", "number_ones") for tab in TABS],
    ]:
        rows = run_page_query(con, page, name, picked("all", tab=tab))
        assert rows, (page, name, tab)
        for row in rows:
            for column, address in row.items():
                if column.endswith("_link") and address is not None:
                    ((path, item),) = _internal_links(f'<a href="{escape(address)}">')
                    assert (build / path / "index.html").is_file(), (page, name, tab)
                    assert item in listed[path], (page, name, tab, address)
                    linked.add((path, item))
    assert linked == every


@needs_node
def test_the_strict_build_passes_with_no_counted_play(tmp_path):
    plays = [Play("2026-03-01", "a1", counted=False, playlist="mine")]
    result, build = strict_build(tmp_path, plays, "2026-03-02", **CATALOGUE)
    _passed(result)

    sentences = {
        ARTIST: "No artist has a counted play yet.",
        SONG: "No song has a counted play yet.",
        PLAYLIST: (
            "No playlist has a counted play yet. Only the sync records which playlist a play "
            "came from."
        ),
    }
    a_kind = {ARTIST: "an artist", SONG: "a song", PLAYLIST: "a playlist"}
    for page in DETAILS:
        text, html = _built(build, page)
        # The sentence, the way back, and the list's own empty state. No figure.
        assert f"Data as of 2 March 2026 {sentences[page]} Back to Charts" in text, page
        assert '<a href="/charts/"' in html, page
        assert text.rstrip().endswith(f"Find {a_kind[page]} No {SLUGS[page]} to list."), page
        for title in ("Plays per month", "Rank, all time", "Most played", "Where the plays"):
            assert title not in text, f"{page}: {title}"


@needs_node
def test_the_strict_build_passes_with_no_play_from_a_playlist(tmp_path):
    # No play says where it was started from, and the most played song's album has no image.
    plays = [Play("2026-03-01", "a1"), Play("2026-03-02", "a1"), Play("2026-03-02", "a2")]
    result, build = strict_build(
        tmp_path, plays, "2026-03-02", **{**CATALOGUE, "covers": {"night": None}}
    )
    _passed(result)

    playlist, _ = _built(build, PLAYLIST)
    assert (
        "Data as of 2 March 2026 No playlist has a counted play yet. Only the sync records "
        "which playlist a play came from. Back to Charts"
    ) in playlist
    for page in (ARTIST, SONG):
        text, html = _built(build, page)
        # The starting places: the sentence in place of the table, and never a zero.
        assert (
            "Where the plays start Only the sync records what a play was started from, and "
            "no play here says yet."
        ) in text, page
        assert "No plays to count." not in text and "Not recorded" not in text, page
        # An album with no image: the plain square in the header.
        assert '<span title="No cover" style="display: block; ' in html, page
        assert "<img " not in html.split('id="every-')[0].split("Data as of")[1], page
    artist, _ = _built(build, ARTIST)
    assert "Data as of 2 March 2026 Ada First played on 1 Mar 2026 and last played" in artist
    assert (
        "Plays, all time 3 100.0% of all plays Rank, all time #1 The only artist with a play"
    ) in artist


@needs_node
def test_the_strict_build_passes_with_no_artist_and_no_album_and_a_playlist_with_no_name(
    tmp_path,
):
    plays = [
        Play("2026-03-01", "a1", playlist="made"),
        Play("2026-03-02", "a1", playlist="made"),
        Play("2026-03-02", "a2"),
    ]
    catalogue = {
        "artists": {"a1": [], "a2": []},
        "albums": {"a1": None, "a2": None},
        "track_names": {"a1": None},
        "playlists": {"made": None},
    }
    result, build = strict_build(tmp_path, plays, "2026-03-02", **catalogue)
    _passed(result)

    # No song has an artist: nothing has an artist's page.
    artist, _ = _built(build, ARTIST)
    assert "Data as of 2 March 2026 No artist has a counted play yet. Back to Charts" in artist
    # The most played song has no name, no artist and no album: a plain word for each, a
    # plain square for its cover, and a card with no link for its artist.
    song, song_html = _built(build, SONG)
    assert "Data as of 2 March 2026 (no name) On the album (no album yet) . First played" in song
    assert "Artist (no artist yet) Plays, all time 2 66.7% of all plays" in song
    header = song_html.split("Data as of")[1].split('id="every-')[0]
    assert '<span title="No cover" style="display: block; ' in header
    assert "/artist/" not in header
    # The playlist the warehouse has no name for.
    playlist, playlist_html = _built(build, PLAYLIST)
    assert "Data as of 2 March 2026 Spotify-made playlist Counted since the first play" in playlist
    assert "Plays, since the first sync 2 66.7% of plays since then" in playlist
    assert '<span title="No cover" style="display: block; ' in playlist_html


# A column that is not there. Most queries of a detail page end up in something a
# `<Value>` shows, and a failed query a Value reads stops Evidence's strict build by itself
# (tests/test_dashboard_pages.py). The ones below do not: a table reads them, or a test of
# a state does. Evidence exits 0 with one of those failed, and prints the line that
# `make dashboard-build` looks for, which then fails and removes the site
# (tests/test_dashboard_make.py).
# A query that only a table shows: where its text is right, and a column no table has to put
# there. Each wrong name says which page it is on, so a line the build prints is that
# page's.
BEHIND_A_TABLE = {
    ARTIST: {
        "songs": ("    cast(ranked.plays as integer)", "ranked.plays", "ranked.plays_of_artist"),
        "place_state": (
            "when own_days.first_day < ",
            "own_days.first_day",
            "own_days.first_day_of_artist",
        ),
        "places": ("    listed.kind,", "listed.kind", "listed.kind_of_artist"),
        "matches": ("    everything.plays,\n", "everything.plays", "everything.plays_of_artist"),
    },
    SONG: {
        "place_state": (
            "when own_days.first_day < ",
            "own_days.first_day",
            "own_days.first_day_of_song",
        ),
        "places": ("    listed.kind,", "listed.kind", "listed.kind_of_song"),
        "matches": ("    everything.plays,\n", "everything.plays", "everything.plays_of_song"),
    },
    PLAYLIST: {
        "songs": ("    ranked.artist,\n    cast(", "ranked.artist", "ranked.artist_of_playlist"),
        "matches": (
            "    everything.plays,\n",
            "everything.plays",
            "everything.plays_of_playlist",
        ),
    },
}
# What a Value shows, on each page: the item's name or the sentence, and the header.
BEHIND_A_VALUE = ["chosen", "figures"]


def _reads_of(page, name):
    """Every query of a page that a query reads, itself included, through the others."""
    queries = page_queries(page)
    found = {name}
    todo = [name]
    while todo:
        for other in re.findall(r"\$\{(\w+)\}", queries[todo.pop()]):
            if other not in found:
                found.add(other)
                todo.append(other)
    return found


def test_every_query_of_a_detail_page_fails_the_build_when_it_fails():
    for page in DETAILS:
        text = _page_text(page)
        # `chosen` is read by a Value whatever it holds: the name when there is an item,
        # the sentence when there is none. `figures` is read by one whenever there is.
        assert "## <Value data={chosen} column=" in text, page
        assert "<Value data={chosen} column=note />" in text, page
        assert "<BigValue data={figures} value=plays " in text, page
        behind_a_value = set().union(*(_reads_of(page, name) for name in BEHIND_A_VALUE))
        # Every query is one of those, or one the build below plants a mistake in, apart
        # from the day the data ends, which a Value reads on every page, and the warning's
        # query, which the page's first `{#if}` reads: the build that plants a mistake in
        # it on every page is in tests/test_dashboard_pages.py.
        assert set(page_queries(page)) == behind_a_value | set(BEHIND_A_TABLE[page]) | {
            "build_warning",
            "freshness",
        }, page
        assert not behind_a_value & set(BEHIND_A_TABLE[page]), page
        assert "Data as of <Value data={freshness} column=last_day_long />" in text


# One query of each page at a time: four builds plant every query a table shows. When
# several queries of one page fail in the same build, Evidence prints the line for the
# first of them only, so each is planted with no other of its page.
ROUNDS = [
    {page: list(BEHIND_A_TABLE[page])[turn] for page in DETAILS if turn < len(BEHIND_A_TABLE[page])}
    for turn in range(max(len(queries) for queries in BEHIND_A_TABLE.values()))
]


def test_the_rounds_plant_every_query_a_table_shows_once():
    planted = [(page, name) for planted_in in ROUNDS for page, name in planted_in.items()]
    assert sorted(planted) == sorted(
        (page, name) for page, queries in BEHIND_A_TABLE.items() for name in queries
    )
    assert len(ROUNDS) == 4 and ROUNDS[0] == {
        ARTIST: "songs",
        SONG: "place_state",
        PLAYLIST: "songs",
    }


@needs_node
@pytest.mark.parametrize("planted_in", ROUNDS, ids=lambda planted_in: "-".join(planted_in.values()))
def test_a_bad_column_behind_a_table_of_a_detail_page_is_named_by_the_build(tmp_path, planted_in):
    def plant(text, page):
        if page not in planted_in:
            return text
        where, good, bad = BEHIND_A_TABLE[page][planted_in[page]]
        assert text.count(where) == 1 and where.count(good) == 1, (page, where)
        return text.replace(where, where.replace(good, bad))

    def plant_in_all_three(artist_page):
        pages = tmp_path / "dashboard" / "pages"
        for page in (SONG, PLAYLIST):
            file = pages / page
            file.write_text(plant(file.read_text(encoding="utf-8"), page), encoding="utf-8")
        return plant(artist_page, ARTIST)

    result, _ = strict_build(
        tmp_path, PLAYS, LAST_DAY, change_page=plant_in_all_three, page=ARTIST, **CATALOGUE
    )

    # Evidence prints the line `make dashboard-build` looks for, naming each page's planted
    # query and its wrong column, and names no other query.
    printed = (result.stdout + result.stderr).splitlines()
    failed = [line.strip() for line in printed if QUERY_FAILED in line]
    for page, name in planted_in.items():
        wrong = BEHIND_A_TABLE[page][name][2].split(".")[1]
        assert any(
            line.startswith(f"{name} |") and f'"{wrong}"' in line for line in failed
        ), (page, name, failed)
    assert {line.split(" |")[0] for line in failed} == set(planted_in.values()), failed


@needs_node
def test_a_bad_column_far_from_a_value_still_stops_the_strict_build(tmp_path):
    # The covers' query is read by `figures`, which a Value shows: a mistake in it stops
    # the strict build with no help from the Makefile.
    def plant(page):
        good = "        nullif(image_url, '') as image_url\n    from backtrack.albums"
        assert page.count(good) == 1
        return page.replace(good, good.replace("nullif(image_url", "nullif(image_urll"))

    result, build = strict_build(
        tmp_path, PLAYS, LAST_DAY, change_page=plant, page=ARTIST, **CATALOGUE
    )

    assert result.returncode != 0
    assert not (build / "artist" / "index.html").exists()


# A long history, on the laptop and only when asked for:
#   BACKTRACK_LONG_HISTORY=1 .venv/bin/python -m pytest tests/test_dashboard_details.py -k long -s
@needs_node
@pytest.mark.skipif(
    os.environ.get("BACKTRACK_LONG_HISTORY") != "1",
    reason="a laptop-only check of some minutes: set BACKTRACK_LONG_HISTORY=1 to run it",
)
def test_a_long_history_builds_the_three_detail_pages_in_under_five_minutes(tmp_path):
    # The Charts page's long history: 12 years and 250,000 plays, with thousands of songs
    # and hundreds of artists to list, far past the number that chose one page per kind.
    warehouse = long_history(tmp_path / "listening.duckdb")
    con = duckdb.connect(str(warehouse), read_only=True)
    (plays,) = con.execute("select count(*) from marts.fct_plays").fetchone()
    con.close()
    assert plays == LONG_PLAYS
    copy = tmp_path / "copy.duckdb"
    copy.write_bytes(warehouse.read_bytes())
    con = load_sources(duckdb.connect(str(copy)))
    listed = {page: len(_q(con, page, PICKER[page])) for page in DETAILS}
    con.close()
    assert listed[ARTIST] > 500 and listed[SONG] > 5_000 and listed[PLAYLIST] > 30, listed

    started = time.monotonic()
    result, build = build_site(tmp_path, warehouse)
    seconds = time.monotonic() - started

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert QUERY_FAILED not in result.stdout + result.stderr
    sizes = {}
    for page in DETAILS:
        built = build / SLUGS[page] / "index.html"
        assert built.is_file(), page
        sizes[SLUGS[page]] = built.stat().st_size
    print(
        f"\nlong history: {plays} plays, {listed[ARTIST]} artists, {listed[SONG]} songs and "
        f"{listed[PLAYLIST]} playlists built in {seconds:.0f} s; built pages' bytes: {sizes}"
    )
    assert seconds < 300

