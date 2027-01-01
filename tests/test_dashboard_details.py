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
    DASHBOARD,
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
from test_dashboard import Table, _reads
from test_dashboard_charts import LONG_PLAYS, PERIODS, long_history

ITEM = DASHBOARD / "components" / "item.js"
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


# The one script a page holds: the function that reads the address, by its name.
IMPORT = "<script>\n\timport { idAt } from '$lib/item.js';\n</script>\n"


def test_each_page_reads_its_address_in_one_place():
    for page in DETAILS:
        text = _page_text(page)
        queries = page_queries(page)
        # The one piece of JavaScript, once, in the `asked` query: the page's whole text
        # holds nothing else of the browser's.
        assert text.count(ADDRESS) == 1, page
        assert queries["asked"].count(ADDRESS) == 1, page
        assert text.count(IMPORT) == 1, page
        without = text.replace(ADDRESS, "").replace(IMPORT, "")
        for word in ("$page", "_mounted", "searchParams", "browser &&", "window", "location"):
            assert word not in without, f"{page}: {word}"
        assert "<script" not in without, page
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
    # Two IDs: the first. Percent signs that are no code are the text they are.
    ("?id=ada&id=bob", "ada"),
    ("?id=&id=bob", ""),
    ("?id=%ZZ", "%ZZ"),
]
RUN_ADDRESS = """
import { readFileSync } from 'node:fs';
const { module, query, searches } = JSON.parse(readFileSync(0, 'utf8'));
const { idAt } = await import(module);
// Evidence puts a page's query in a template literal: its ${...} are JavaScript.
const fill = new Function('_mounted', '$page', 'idAt', 'return `' + query + '`;');
const page = (search) => ({url: new URL('http://site.test/song/' + search)});
const out = {
    unread: fill(false, page('?id=ada'), idAt),
    read: searches.map((search) => fill(true, page(search), idAt)),
    held: searches.map((search) => idAt(page(search))),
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
            ["node", "--input-type=module", "-e", RUN_ADDRESS],
            input=json.dumps(
                {
                    "module": ITEM.as_uri(),
                    "query": query,
                    "searches": [search for search, _ in ADDRESSES],
                }
            ),
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(ran.stdout)
        # Until the page is up the stamp is empty, whatever the address.
        assert out["unread"] == before + not_read()["address"] + after, page
        assert con.execute(out["unread"]).fetchall() == [("",)], page
        for (search, item), sql, held in zip(ADDRESSES, out["read"], out["held"], strict=True):
            # Settled is handed the same function, so the text it looks for in a query is
            # the text the query has.
            assert f"'{held}' as stamp" in sql, (page, search)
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
    # The page's one function doubles the quote, in the address's text and nowhere else.
    reads = ITEM.read_text(encoding="utf-8")
    assert """.replaceAll("'", "''")""" in reads
    assert asked("it's")["address"] == "id=it''s"
    # The browser's DuckDB cannot take a NUL inside a query: every query of the page would
    # fail and the page would have nothing to say. The expression reads a NUL as a space,
    # which no ID has either, so such an address is "not found" like any unknown ID.
    assert reads.count(".replaceAll(String.fromCharCode(0), ' ')") == 1
    assert reads.count("searchParams") == 1 and "import" not in reads
    assert asked("a\0b'\0")["address"] == "id=a b'' "
    for page in DETAILS:
        for odd in ("\0", "ada\0", "\0'\0"):
            assert "\0" not in compiled(page_queries(page), "chosen", asked(odd)), page
            row = _one(con, page, "chosen", odd)
            assert row["state"] == "missing" and row["note"].startswith("Not found: no "), page


# What keeps a page's figures out of sight until they are for its address. The built page
# holds the most played item's rows, and a link can ask for another. `Settled` draws nothing
# until the page has read its address and every query it holds has answered for it, and on the
# way from one item to the next it keeps the last one's figures until all of the next one's
# are there. How it tells is in tests/test_dashboard_filter.py.
HELD = {
    ARTIST: ["chosen", "figures", "months", "songs", "albums", "place_state", "places"],
    SONG: ["chosen", "figures", "months", "more", "place_state", "places"],
    PLAYLIST: ["chosen", "figures", "months", "songs"],
}
MOST_PLAYED = {ARTIST: "ada", SONG: "a1", PLAYLIST: "mine"}
ANOTHER = {ARTIST: "dee", SONG: "old1", PLAYLIST: "made"}


def _settled(page):
    names = HELD[page]
    lets = " ".join(f"let:{name}" for name in names)
    return f"<Settled stampAt={{idAt}} queries={{{{{', '.join(names)}}}}} {lets}>"


def _whole(page, name):
    """A query's text as Evidence sends it, with the queries it reads written inside it."""
    queries = page_queries(page)
    return re.sub(r"\$\{(\w+)\}", lambda inner: _whole(page, inner[1]), queries[name])


def test_no_other_word_of_script_is_on_the_page():
    # What the page's own braces hold: a state, an item's words and links, a plural, and what
    # a failed query says.
    shared = {
        # The warning every page holds, above everything else.
        "{#if build_warning[0]?.failed > 0}",
        "{#if chosen[0]?.state === 'found'}",
        "{fmt(chosen[0].plays, 'num0')}",
        "{#if chosen[0].plays === 1}",
        "{#if figures.error}",
        "{figures[0]?.first_day_label}",
        "{figures[0]?.last_day_label}",
        "{figures[0]?.cover_kind}",
        "{figures[0]?.cover_id}",
        "{figures[0]?.cover_image}",
    }
    places = {
        "{#if place_state[0]?.state === 'never' || place_state[0]?.state === 'before'}",
        "{#if place_state[0]?.state === 'partly'}",
    }
    own = {
        ARTIST: places
        | {
            "{chosen[0].artist_id}",
            "{chosen[0].artist_name}",
            "{#if figures[0]?.no_album_note}",
            "{chosen[0]?.state === 'found' ? 'lg:grid-cols-2' : ''}",
        },
        SONG: places
        | {
            "{chosen[0].track_id}",
            "{chosen[0].name}",
            "{#if !figures.error}",
            "{#if figures[0]?.artist_link}",
            "{figures[0].artist_link}",
            "{figures[0].artist}",
            "{figures[0]?.artist}",
            "{figures[0]?.album}",
            "{#if more.error || more.length > 0}",
            "{more.length > 0 ? 'lg:grid-cols-3' : chosen[0]?.state === 'found' ? "
            "'lg:grid-cols-2' : ''}",
        },
        PLAYLIST: {
            "{chosen[0].playlist_id}",
            "{chosen[0].name}",
            "{#if chosen[0].owner}",
            "{chosen[0].owner}",
            "{#if !figures.error}",
            "{figures[0]?.since_label}",
            "{chosen[0]?.state === 'found' ? 'lg:grid-cols-2' : ''}",
        },
    }
    for page in DETAILS:
        braces = set(
            re.findall(r"\{[^{}\n]*(?:\[0\]|\.error|\.length)[^{}\n]*\}", _drawn(page))
        )
        assert braces == shared | own[page], page


def test_nothing_of_an_item_is_drawn_outside_what_holds_it_together(zone):
    for page in DETAILS:
        text = _page_text(page)
        tag = _settled(page)
        assert text.count(tag) == text.count("<Settled") == 1, page
        before, rest = text.split(tag + "\n", 1)
        inside, after = rest.split("\n</Settled>\n", 1)
        assert after == "", page
        # Inside, every query that is drawn is one it holds, or the list to pick from: that
        # depends on no address, so its rows are right beside any item.
        drawn = {
            name
            for name in page_queries(page)
            if re.search(rf"\b{name}(?:\[|\.error|\}})", inside)
        }
        assert drawn == {*HELD[page], "matches"}, page
        # Before it the warning is drawn and nothing else, so it shows with an item and
        # without one.
        assert before.split("```")[-1] == f"\n\n{WARNING_BLOCK}\n", page
        # Each query it holds has the address's text in it, whole, which is how Settled knows
        # the rows of this address from the last one's. The others never have.
        for name in HELD[page]:
            assert _whole(page, name).count(f"'{ADDRESS}' as stamp") >= 1, f"{page}: {name}"
        for name in ("build_warning", PICKER[page], "matches"):
            assert "stamp" not in _whole(page, name), f"{page}: {name}"

    # The rows the site is built with are the most played item's: what the address with
    # no ID shows, so a page opened with none needs no other rows.
    con = _site(zone)
    for page in DETAILS:
        for name in HELD[page]:
            built = run_page_query(con, page, name, not_read())
            for row in built:
                assert row.pop("stamp", "") == "", f"{page}: {name}"
            asked_for = [{**row} for row in _q(con, page, name, "")]
            for row in asked_for:
                assert row.pop("stamp", "id=") == "id=", f"{page}: {name}"
            assert built == asked_for and (built or name == "more"), f"{page}: {name}"
        assert _one(con, page, "chosen")[ID_COLUMN[page]] == MOST_PLAYED[page]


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


# What each page draws, line by line, from the tag that holds it together to the end.


def _banner(kind, id_column, name, *rest):
    """The top card: the cover, the words `rest` gives, and the plays per month."""
    return [
        "<Card>",
        '<div class="flex flex-wrap items-center gap-6">',
        (
            f"<Cover id={{chosen[0].{id_column}}} name={{chosen[0].{name}}} "
            "linkKind={figures[0]?.cover_kind} linkId={figures[0]?.cover_id} "
            "image={figures[0]?.cover_image} size={200} />"
        ),
        '<div class="number-one">',
        f'<div class="text-[13px] text-base-content-muted">{kind}</div>',
        (
            '<h2 class="mt-1 text-3xl font-semibold leading-tight">'
            f"<Value data={{chosen}} column={name} /></h2>"
        ),
        *rest,
        "</div>",
        '<div class="number-one-chart">',
        '<div class="text-[13px] text-base-content-muted">Plays per month</div>',
        "",
        (
            "<BarChart data={months} x=month_label y=plays yFmt=num0 sort=false "
            "showAllXAxisLabels=false chartAreaHeight=150 echartsOptions={{backgroundColor: "
            "'transparent', xAxis: {axisLabel: {alignMinLabel: 'left', alignMaxLabel: 'right'}}, "
            'yAxis: {minInterval: 1}}} emptySet=pass emptyMessage="No months to show." />'
        ),
        "",
        "</div>",
        "</div>",
        "</Card>",
    ]


def _plays(since):
    return (
        '<div class="mt-4 text-[13px] text-base-content-muted"><span class="text-xl '
        "font-semibold text-base-content\">{fmt(chosen[0].plays, 'num0')}</span> "
        f"{{#if chosen[0].plays === 1}}play{{:else}}plays{{/if}}{since}</div>"
    )


def _facts(*more):
    """The two days, or the words for a query that failed."""
    return [
        "",
        "{#if figures.error}",
        "",
        (
            '<p class="mt-4 text-[13px] text-base-content-muted" role="alert">These figures '
            "could not be read.</p>"
        ),
        "",
        "{:else}",
        "",
        '<div class="facts">',
        "<span>First played</span>",
        "<div>{figures[0]?.first_day_label}</div>",
        "<span>Last played</span>",
        "<div>{figures[0]?.last_day_label}</div>",
        "</div>",
        *more,
        "",
        "{/if}",
        "",
    ]


def _figure(value, title, note="", fmt=""):
    compared = f' comparison={note} comparisonDelta=false comparisonTitle=""' if note else ""
    return (
        f'<Card><BigValue data={{figures}} value={value} title="{title}"'
        f"{fmt and f' fmt={fmt}'}{compared} /></Card>"
    )


FIGURES = [
    _figure("plays", "Plays", fmt="num0"),
    _figure("rank", "Rank", "rank_note"),
    _figure("share", "Share", "share_note"),
    _figure("top_month", "Most played month", "top_month_note"),
]
SONGS_FIGURE = _figure("songs", "Different songs", fmt="num0")
SONGS_DRAWN = (
    '<RankedList data={songs} title="Most played songs" id=track_id name=name link=link '
)
PLACES_DRAWN = [
    "{#if place_state[0]?.state === 'never' || place_state[0]?.state === 'before'}",
    "",
    '<Card title="Where the plays start">',
    "",
    "<Value data={place_state} column=note />",
    "",
    "</Card>",
    "",
    "{:else}",
    "",
    (
        '<BarList data={places} title="Where the plays start" key=place_id name=started_from '
        'link=link detail=kind rows={8} empty="No plays to count.">'
    ),
    "",
    "{#if place_state[0]?.state === 'partly'}",
    "",
    '<div class="list-note"><Value data={place_state} column=note /></div>',
    "",
    "{/if}",
    "",
    "</BarList>",
    "",
    "{/if}",
]
GONE_DRAWN = [
    "{:else}",
    "",
    "<Card>",
    "",
    "<Value data={chosen} column=note />",
    "",
    "<BackToCharts />",
    "",
    "</Card>",
    "",
    "{/if}",
]


def _grid(columns):
    return f'<div class="grid grid-cols-1 gap-6 {{{columns}}}">'


TWO = "chosen[0]?.state === 'found' ? 'lg:grid-cols-2' : ''"
# The list to pick from: the box that shortens it is over its rows, in the same card.
LISTS = {
    page: [
        (
            f'<RankedList data={{matches}} title="Every {KIND[page]}" note="{note}, most '
            f'played first" id={ID_COLUMN[page]} name={name} link=link {detail}perPage={{10}} '
            f'empty="No {KIND[page]} to list.">'
        ),
        '<div slot="before">',
        "",
        FIND_BOX[page],
        "",
        "</div>",
        "</RankedList>",
    ]
    for page, name, note, detail in (
        (ARTIST, "artist_name", "With a counted play", ""),
        (SONG, "name", "With a counted play", "detail=artist "),
        (PLAYLIST, "name", "With a counted play started from it", "detail=owner "),
    )
}
DRAWN = {
    ARTIST: [
        "{#if chosen[0]?.state === 'found'}",
        "",
        *_banner("Artist", "artist_id", "artist_name", _plays(", all time"), *_facts()),
        "",
        '<div class="stat-cards item">',
        *FIGURES,
        SONGS_FIGURE,
        "</div>",
        "",
        *GONE_DRAWN,
        "",
        _grid(TWO),
        "",
        "{#if chosen[0]?.state === 'found'}",
        "",
        SONGS_DRAWN + 'detail=detail empty="No songs to show." />',
        "",
        (
            '<RankedList data={albums} title="Most played albums" id=album_id name=name '
            'detail=detail empty="No album to show yet.">'
        ),
        "",
        "{#if figures[0]?.no_album_note}",
        "",
        '<div class="list-note"><Value data={figures} column=no_album_note /></div>',
        "",
        "{/if}",
        "",
        "</RankedList>",
        "",
        *PLACES_DRAWN,
        "",
        "{/if}",
        "",
    ],
    SONG: [
        "{#if chosen[0]?.state === 'found'}",
        "",
        *_banner(
            "Song",
            "track_id",
            "name",
            (
                '{#if !figures.error}<div class="mt-1 text-base">{#if figures[0]?.artist_link}'
                "<a href={figures[0].artist_link}>{figures[0].artist}</a>"
                "{:else}{figures[0]?.artist}{/if}{' · '}{figures[0]?.album}</div>{/if}"
            ),
            _plays(", all time"),
            *_facts(),
        ),
        "",
        '<div class="stat-cards four item">',
        *FIGURES,
        "</div>",
        "",
        *GONE_DRAWN,
        "",
        _grid(
            "more.length > 0 ? 'lg:grid-cols-3' : chosen[0]?.state === 'found' ? "
            "'lg:grid-cols-2' : ''"
        ),
        "",
        "{#if chosen[0]?.state === 'found'}",
        "",
        "{#if more.error || more.length > 0}",
        "",
        (
            '<RankedList data={more} title="More by this artist" id=track_id name=name link=link '
            'detail=album empty="No other song by this artist." />'
        ),
        "",
        "{/if}",
        "",
        *PLACES_DRAWN,
        "",
        "{/if}",
        "",
    ],
    PLAYLIST: [
        "{#if chosen[0]?.state === 'found'}",
        "",
        *_banner(
            "Playlist",
            "playlist_id",
            "name",
            '{#if chosen[0].owner}<div class="mt-1 text-base">By {chosen[0].owner}</div>{/if}',
            # Svelte drops a space that starts an `{#if}`, so this one is in quotes.
            _plays("{#if !figures.error}{' since '}{figures[0]?.since_label}{/if}"),
            *_facts(
                '<div class="list-note"><Value data={figures} column=since_note /></div>',
            ),
        ),
        "",
        '<div class="stat-cards item">',
        *FIGURES,
        SONGS_FIGURE,
        "</div>",
        "",
        *GONE_DRAWN,
        "",
        _grid(TWO),
        "",
        "{#if chosen[0]?.state === 'found'}",
        "",
        SONGS_DRAWN + 'detail=artist detailLink=artist_link empty="No songs to show." />',
        "",
        "{/if}",
        "",
    ],
}
# The one closed section, whose words are the page's small print.
HOW_IT_IS_COUNTED = {
    ARTIST: [
        "Every figure is for all time and counts plays in New Zealand days. A skipped or a short "
        "play is not one.",
        "An artist's plays are the plays of the songs they are the primary artist of. A featured "
        "artist gets no play for the feature.",
        "The rank is among every artist with a counted play. A tie goes to the name that sorts "
        "first, and between two months to the earlier one.",
        "The two lists hold the 7 most played. An album's plays are this artist's plays on it, and "
        "a song is on one album.",
        'Spotify gives no starting place for Liked Songs, radio, search or the queue, so those '
        'plays are under "Not recorded".',
        "An artist's cover is the cover of one of their albums: the warehouse holds no photo of an "
        "artist.",
    ],
    SONG: [
        "Every figure is for all time and counts plays in New Zealand days. A skipped or a short "
        "play is not one.",
        "The rank is among every song with a counted play. A tie goes to the name that sorts "
        "first, and between two months to the earlier one.",
        "The other songs by this artist are the 7 most played with the same primary artist.",
        'Spotify gives no starting place for Liked Songs, radio, search or the queue, so those '
        'plays are under "Not recorded".',
    ],
    PLAYLIST: [
        "Every figure counts plays in New Zealand days, and a play is the playlist's when it was "
        "started from it. A skipped or a short play is not one.",
        "The share is out of every counted play since the first play that says where it was "
        "started from.",
        "The rank is among every playlist with a counted play. A tie goes to the name that sorts "
        "first, and between two months to the earlier one.",
        "The songs are the 7 most played from this playlist.",
    ],
}


def _drawn(page):
    """What a page draws: its text after its last query."""
    return _page_text(page).rpartition("\n```\n")[2]


def test_what_each_page_draws_is_pinned_word_for_word():
    # Every card, every figure, the chart and every list, with the query and the column each
    # one reads, its title and its format. A figure that shows another column under its
    # title, a list or a card that is gone, two days swapped: each is a line that differs
    # here. What the columns hold is worked out by hand in the tests below.
    for page in DETAILS:
        assert _drawn(page).split("\n") == [
            "",
            # The warning every page holds (tests/test_dashboard_pages.py).
            *WARNING_BLOCK.splitlines(),
            "",
            _settled(page),
            "",
            '<div class="flex flex-col gap-6 pt-2">',
            "",
            *DRAWN[page],
            *LISTS[page],
            "",
            "</div>",
            "",
            '<Details title="How this is counted">',
            "",
            *[line for said in HOW_IT_IS_COUNTED[page] for line in (said, "")],
            "</Details>",
            "",
            "</div>",
            "",
            "</Settled>",
            "",
        ], page


# A figure written out by hand, and the parts of an `{#if}`.
FIGURE_OR_BRANCH = re.compile(
    r"\{#if ([^{}]*)\}|(\{:else\})|(\{/if\})|(<Cover [^>]*>)"
    r"|(\{figures\[0\][^{}]*\}|<Value data=\{figures\}[^>]*>)"
)


def _figures_unguarded(markup):
    """Each figure drawn where nothing says the query of the figures has answered.

    It has when it did not fail, or when one of its values is there. A cover with no
    address shows the initials, and a `<BigValue>` says by itself that its query failed.
    """
    branches, unguarded = [], []
    for condition, other, end, _, figure in FIGURE_OR_BRANCH.findall(markup):
        if condition:
            answered = condition == "!figures.error" or condition.startswith("figures[0]?.")
            # Whether this branch, and its `{:else}`, is one where the query has answered.
            branches.append((answered, condition == "figures.error"))
        elif other:
            branches[-1] = (branches[-1][1], False)
        elif end:
            branches.pop()
        elif figure and not any(answered for answered, _ in branches):
            unguarded.append(figure)
    assert branches == []
    return unguarded


def test_no_figure_is_drawn_when_the_query_of_the_figures_failed():
    # In the browser `figures` can fail while `chosen` answers. A value of it written out
    # would then read "undefined", so each is behind a test that the query answered.
    for page in DETAILS:
        markup = _page_text(page).rpartition("\n```\n")[2]
        assert markup.count("{figures[0]") >= 2, page
        assert _figures_unguarded(markup) == [], page
    # What the rule sees: a figure on its own, in the branch for a failure, and in the branch
    # for a value that is not there.
    drawn = "{figures[0]?.album}"
    assert _figures_unguarded(drawn) == [drawn]
    assert _figures_unguarded("{#if figures.error}" + drawn + "{:else}x{/if}") == [drawn]
    assert _figures_unguarded("{#if figures[0]?.link}x{:else}" + drawn + "{/if}") == [drawn]
    assert _figures_unguarded("{#if !figures.error}x{/if}" + drawn) == [drawn]
    assert _figures_unguarded("{#if !figures.error}{#if a}x{/if}" + drawn + "{/if}") == []


def test_every_column_a_page_draws_is_one_its_query_gives(zone):
    con = _site(zone)
    read_by_a_tag = r"<(?:Value|BigValue|BarChart|RankedList|BarList) data=\{(\w+)\}([^>]*)>"
    # What our two lists read of every row without being told.
    always = {
        "RankedList": {"rank", "plays", "cover_kind", "cover_id", "cover_image"},
        "BarList": {"plays", "share"},
    }
    for page in DETAILS:
        drawn = _drawn(page)
        gives = {
            name: set(_q(con, page, name, MOST_PLAYED[page])[0])
            for name in page_queries(page)
            if name != "asked"
        }
        reads = set()
        for query, props in re.findall(read_by_a_tag, drawn):
            props = re.sub(r'"[^"]*"', "", props)
            reads |= {
                (query, column)
                for column in re.findall(
                    r" (?:column|value|comparison|x|y|id|key|name|link|detail|detailLink)=(\w+)",
                    props,
                )
            }
        for component, query in re.findall(r"<(RankedList|BarList) data=\{(\w+)\}", drawn):
            reads |= {(query, column) for column in always[component]}
        # What the page reads in its own braces: a state, a name, a day, a cover, a link.
        reads |= set(re.findall(r"(\w+)\[0\]\??\.(\w+)", drawn))
        assert len(reads) > 30, page
        for query, column in sorted(reads):
            assert column in gives[query], f"{page}: {query}.{column}"
        # And no tag is left that names no query: each one that draws rows reads one.
        assert len(re.findall(r"<(?:Value|BigValue|BarChart|RankedList|BarList) ", drawn)) == len(
            re.findall(read_by_a_tag, drawn)
        ), page


def test_the_text_box_is_over_the_list_it_shortens_and_the_list_has_pages():
    # The box is in the list's own card. The rows come 10 to a page: thousands of songs, each
    # with a cover, would ask Spotify for as many images at once.
    for page in DETAILS:
        text = _page_text(page)
        assert "\n".join(LISTS[page]) in text, page
        assert text.count("perPage=") == 1 and "<DataTable" not in text, page


def test_every_query_of_the_three_pages_is_one_this_file_runs():
    # A query added to a page with no test here would count unchecked.
    assert sorted(page_queries(ARTIST)) == [
        "albums",
        "artists",
        "asked",
        "build_warning",
        "chosen",
        "figures",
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
        "figures",
        "matches",
        "months",
        "more",
        "place_state",
        "places",
        "songs",
    ]
    assert sorted(page_queries(PLAYLIST)) == [
        "asked",
        "build_warning",
        "chosen",
        "figures",
        "first_sync",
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
        assert len(shown) == len(rows), page
        for line, row in zip(shown, rows, strict=True):
            listed_as = {**row, "rank": row["place"]}
            assert line == {
                key: value if key.startswith("cover_") else listed_as[key]
                for key, value in line.items()
            }, page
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
        "rank": 4,
        "artist_id": "dee",
        "artist_name": "Dee",
        "plays": 1,
        "link": "/artist/?id=dee",
        "cover_kind": "album",
        "cover_id": "old-album",
        "cover_image": "https://covers.example/old-album.jpg",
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
    assert _one(con, PLAYLIST, "chosen", "mine")["owner"] is None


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
    shown = [(row["rank"], row["name"], row["detail"], row["plays"], row["link"]) for row in songs]
    assert shown == [
        (1, NO_NAME, "One · first played 1 Mar 2026", 4, "/song/?id=s-empty"),
        (2, NO_NAME, "One · first played 2 Mar 2026", 3, "/song/?id=s-none"),
        (3, "Named", f"{NO_NAME} · first played 3 Mar 2026", 2, "/song/?id=s-album"),
        (4, "Bare", f"{NO_ALBUM} · first played 4 Mar 2026", 1, "/song/?id=s-bare"),
    ]
    # A song on no album has a cover with nothing to open.
    assert (songs[3]["cover_id"], songs[3]["cover_image"]) == (None, None)

    # Her albums: one with an empty name is a word, and her one play of a song on no album is
    # said under the list.
    albums = _q(con, ARTIST, "albums", "ada")
    assert [(row["rank"], row["name"], row["detail"], row["plays"]) for row in albums] == [
        (1, "One", "2 songs", 7),
        (2, NO_NAME, "1 song", 2),
    ]
    assert _one(con, ARTIST, "figures", "ada")["no_album_note"] == (
        "1 more play has no album yet."
    )
    # The other songs beside one of hers: every name and every album is a word.
    more = _q(con, SONG, "more", "s-album")
    assert [(row["rank"], row["name"], row["album"], row["plays"]) for row in more] == [
        (1, NO_NAME, "One", 4),
        (2, NO_NAME, "One", 3),
        (3, "Bare", NO_ALBUM, 1),
    ]
    assert _q(con, SONG, "more", "s-other") == []

    # The playlist's songs: every name and every artist is a word.
    songs = _q(con, PLAYLIST, "songs", "blank")
    assert [(row["rank"], row["name"], row["artist"], row["plays"]) for row in songs] == [
        (1, "Other", NO_NAME, 5),
        (2, NO_NAME, "Ada", 4),
        (3, NO_NAME, "Ada", 3),
        (4, "Bare", "Ada", 1),
    ]
    assert not blanks(songs, ["name", "artist", "artist_link", "link"])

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
    for page, times in {"index.md": 3, CHARTS: 1, SONG: 1, PLAYLIST: 1}.items():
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
        for name in set(HELD[page]) - {"chosen", "figures", "place_state"}:
            assert _q(con, page, name, "nope") == [], f"{page}: {name}"
        # The page says so and gives a way back, in a card.
        text = _page_text(page)
        assert "<Card>\n\n<Value data={chosen} column=note />\n\n<BackToCharts />\n" in text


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
        for name in set(HELD[page]) - {"chosen", "figures", "place_state"}:
            assert _q(con, page, name) == [], f"{page}: {name}"
    for page in (ARTIST, SONG):
        assert len(_q(con, page, "place_state")) == 1


# What a page's `figures` gives that is a figure or a word, and not its cover.
FIGURES_SHOWN = {
    "artist", "artist_link", "album", "first_day_label", "last_day_label", "since_label",
    "since_note", "plays", "rank", "rank_note", "share", "share_note", "songs", "top_month",
    "top_month_note", "no_album_note",
}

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
    assert {key: value for key, value in figures.items() if key in FIGURES_SHOWN} == {
        "first_day_label": "31 Jan 2026",
        "last_day_label": "4 Mar 2026",
        "plays": 11,
        # 11 of the 15 counted plays, to one decimal.
        "share": "73.3%",
        "share_note": "of all plays",
        "rank": "#1",
        "rank_note": "Among 4 artists",
        "songs": 3,
        # 1 in January, 3 in February and 7 in March.
        "top_month": "Mar 2026",
        "top_month_note": "7 plays",
        "no_album_note": "",
    }
    # Bob's one counted play is his Zed: Gamma, which he features on, is Ada's.
    bob = _one(con, ARTIST, "figures", "bob")
    assert (bob["plays"], bob["songs"], bob["rank"]) == (1, 1, "#2")
    assert (bob["first_day_label"], bob["last_day_label"]) == ("3 Mar 2026", "3 Mar 2026")
    assert (bob["share"], bob["top_month_note"]) == ("6.7%", "1 play")
    # A rank tie goes to the name that sorts first, then to the ID: the two Bobs, then Dee.
    assert _one(con, ARTIST, "figures", "cy")["rank"] == "#3"
    assert _one(con, ARTIST, "figures", "dee")["rank"] == "#4"
    # A month's name is cut to three letters, so it fits its card, and nothing else is.
    assert set(_one(con, ARTIST, "figures", "ada")) - FIGURES_SHOWN == {
        "cover_kind", "cover_id", "cover_image",
    }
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
        assert (figures["top_month"], figures["top_month_note"]) == ("Feb 2026", "2 plays")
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
            "<BarChart data={months} x=month_label y=plays yFmt=num0 sort=false "
            "showAllXAxisLabels=false "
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
            (row["rank"], row["name"], *row["detail"].split(" · first played "), row["plays"])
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

    # Nine songs by one artist: the list holds 7, and a tie goes to the name that sorts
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
    found = [(row["rank"], row["name"], row["plays"]) for row in _q(many, ARTIST, "songs")]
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
        assert "where ranked.place between 1 and 7" in page_queries(page)["songs"]


# The two new lists: an artist's albums, and the other songs of a song's artist.


def _albums(con, artist):
    return [
        (row["rank"], row["name"], row["detail"], row["plays"])
        for row in _q(con, ARTIST, "albums", artist)
    ]


def test_an_artists_albums_count_the_artists_own_plays(zone):
    con = _site(zone)
    # Alpha's 6 and Beta's 3 are on Night. Gamma's 2 are on the compilation, whose artist is
    # Various: the album says so. Bob's Zed is on it too, and is in Bob's list and not Ada's.
    assert _albums(con, "ada") == [
        (1, "Night", "2 songs", 9),
        (2, "Comp", "1 song · album by Various", 2),
    ]
    assert _albums(con, "bob") == [(1, "Comp", "1 song · album by Various", 1)]
    # An artist whose every album is their own.
    assert _albums(con, "cy") == [(1, "Cy Album", "1 song", 1)]


def test_an_artists_albums_and_songs_with_none_add_up_to_the_artists_plays(zone):
    for con in (_site(zone), _with_holes(zone)):
        for artist in _q(con, ARTIST, "artists"):
            item = artist["artist_id"]
            note = _one(con, ARTIST, "figures", item)["no_album_note"]
            with_none = int(note.split()[0]) if note else 0
            listed = sum(plays for *_, plays in _albums(con, item))
            assert listed + with_none == artist["plays"], item

    # A song with no album is in no album's row: its plays are said under the list. With no
    # album at all the list is empty, and the same line says how many plays there are.
    plays = [Play("2026-03-01", "x1")] * 3 + [Play("2026-03-01", "x2")]
    bare = _site(
        zone,
        plays=plays,
        artists={"x1": ["ada"], "x2": ["ada"]},
        albums={"x1": None, "x2": "night"},
    )
    assert _albums(bare, "ada") == [(1, "Night", "1 song", 1)]
    assert _one(bare, ARTIST, "figures", "ada")["no_album_note"] == (
        "3 more plays have no album yet."
    )
    none = _site(
        zone, plays=plays, artists={"x1": ["ada"], "x2": ["ada"]}, albums={"x1": None, "x2": None}
    )
    assert _albums(none, "ada") == []
    assert _one(none, ARTIST, "figures", "ada")["no_album_note"] == (
        "4 plays have no album yet."
    )


def test_an_artists_albums_are_the_7_most_played_and_a_tie_is_the_charts_pages(zone):
    # Nine albums with a song each. A tie goes to the name that sorts first, then to the ID.
    # An empty name sorts first, as on the Charts page, and shows as "(no name)".
    numbers = range(1, 10)
    plays = [Play("2026-03-01", f"s{n}") for n in numbers] + [Play("2026-03-02", "s9")]
    con = _site(
        zone,
        plays=plays,
        artists={f"s{n}": ["ada"] for n in numbers},
        albums={f"s{n}": f"al-{n}" for n in numbers},
        album_names={
            "al-1": "Twin", "al-2": "Twin", "al-3": "Zulu", "al-4": "", "al-5": "Beta",
            "al-6": "Alpha", "al-7": "Yes", "al-8": "Xray", "al-9": "Zz",
        },
        album_artists={f"al-{n}": ["ada"] for n in numbers},
    )
    rows = _q(con, ARTIST, "albums", "ada")
    assert [(row["album_id"], row["name"], row["plays"]) for row in rows] == [
        ("al-9", "Zz", 2),
        ("al-4", NO_NAME, 1),
        ("al-6", "Alpha", 1),
        ("al-5", "Beta", 1),
        ("al-1", "Twin", 1),
        ("al-2", "Twin", 1),
        ("al-8", "Xray", 1),
    ]
    assert [row["rank"] for row in rows] == list(range(1, 8))
    charts = run_page_query(con, CHARTS, "top", picked("all", tab="albums"))
    assert [row["item_id"] for row in charts][:7] == [row["album_id"] for row in rows]


def test_more_by_this_artist_is_the_artists_other_songs_as_their_own_pages_count_them(zone):
    con = _site(zone)

    def more(song):
        return [
            (row["rank"], row["name"], row["album"], row["plays"], row["link"])
            for row in _q(con, SONG, "more", song)
        ]

    assert more("a1") == [
        (1, "Beta", "Night", 3, "/song/?id=a2"),
        (2, "Gamma", "Comp", 2, "/song/?id=a3"),
    ]
    assert [name for _, name, *_ in more("a2")] == ["Alpha", "Gamma"]
    # The first Zed is Bob's and only features Ada, so it is in neither's list; the other
    # Zed is by another artist called Bob. A song with no artist has no others, though
    # `n1` is not the only song: none is said to share "no artist".
    for alone in ("b1", "c1", "n1", "old1"):
        assert more(alone) == [], alone
    two = _site(zone, artists={**CATALOGUE["artists"], "old1": []})
    assert _q(two, SONG, "more", "n1") == _q(two, SONG, "more", "old1") == []
    # Each song's plays are the plays its own page shows.
    for song in ("a1", "a2", "a3"):
        for row in _q(con, SONG, "more", song):
            own = _one(con, SONG, "figures", row["track_id"])
            assert row["plays"] == own["plays"], (song, row["track_id"])


def test_more_by_this_artist_is_the_7_most_played_and_a_tie_is_the_ranks(zone):
    # Ten songs by Ada. The song's own place in the ranking is skipped, not counted.
    numbers = range(1, 11)
    plays = [Play("2026-03-01", f"s{n:02}") for n in numbers] + [Play("2026-03-02", "s10")]
    names = {
        "s01": "Same", "s02": "Same", "s03": "", "s04": "D", "s05": "C", "s06": "B",
        "s07": "A", "s08": "Y", "s09": "Z", "s10": "Top",
    }
    con = _site(
        zone, plays=plays, artists={f"s{n:02}": ["ada"] for n in numbers}, track_names=names,
        albums={},
    )
    rows = _q(con, SONG, "more", "s05")
    assert [(row["track_id"], row["name"]) for row in rows] == [
        ("s10", "Top"),
        ("s03", NO_NAME),
        ("s07", "A"),
        ("s06", "B"),
        ("s04", "D"),
        ("s01", "Same"),
        ("s02", "Same"),
    ]
    assert [row["rank"] for row in rows] == list(range(1, 8))
    ranks = [int(_one(con, SONG, "figures", row["track_id"])["rank"][1:]) for row in rows]
    assert ranks == sorted(ranks)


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
        for name in [*HELD[page], PICKER[page], "matches"]:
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
    # Most played first: the bars get shorter down the list, and a group with none is last.
    assert _places(con, SONG, "n1") == [
        ("Not recorded", "", 1, 1),
        ("Albums", "", 0, 0),
        ("Artist pages", "", 0, 0),
        ("Spotify-made playlists", "", 0, 0),
    ]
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
            assert sorted(name for name, kind, _, _ in found if not kind) == sorted(GROUPS)
            assert [row[2] for row in found] == sorted((row[2] for row in found), reverse=True)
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
        # Two playlists with one name are two groups. A tie goes to a playlist with a name,
        # then to the name that sorts first, then to the ID. Both playlists with no name are
        # in the one group.
        assert [row[:3] for row in _places(con, page, "")] == [
            ("Twin", "Playlist", 2),
            ("Twin", "Playlist", 2),
            ("Spotify-made playlists", "", 2),
            ("Alpha", "Playlist", 1),
            ("Zulu", "Playlist", 1),
            ("Albums", "", 0),
            ("Artist pages", "", 0),
            ("Not recorded", "", 0),
        ]
        # Each row is told from the others by more than its name, and a playlist's opens its
        # page. The four groups open nothing.
        rows = _q(con, page, "places", "")
        assert [row["link"] for row in rows] == [
            "/playlist/?id=twin-1",
            "/playlist/?id=twin-2",
            None,
            "/playlist/?id=alpha",
            "/playlist/?id=zulu",
            None,
            None,
            None,
        ]
        assert len({row["place_id"] for row in rows}) == len(rows)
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
        assert ("Not recorded", "", 1, 0.5) in _places(con, page, "")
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
    assert _places(on_the_day, SONG, "a2")[0] == ("Not recorded", "", 1, 1)
    # No play says where it was started from: nothing is placed, and the page says why.
    never = _site(zone, plays=[Play("2026-03-01", "a1"), Play("2026-03-02", "a1")])
    for page in (ARTIST, SONG):
        row = _one(never, page, "place_state")
        assert (row["state"], row["note"]) == (
            "never",
            "Only the sync records what a play was started from, and no play here says yet.",
        )
        assert {share for _, _, _, share in _places(never, page, "")} == {None}
        # The page draws the sentence in place of the bars for both, and under the bars
        # when the item was played before the first sync day too.
        text = _page_text(page)
        assert (
            "{#if place_state[0]?.state === 'never' || place_state[0]?.state === 'before'}\n\n"
            "<Card title=\"Where the plays start\">\n\n<Value data={place_state} column=note />\n\n"
            "</Card>\n\n{:else}\n\n<BarList data={places} "
        ) in text
        assert (
            "{#if place_state[0]?.state === 'partly'}\n\n"
            '<div class="list-note"><Value data={place_state} column=note /></div>\n\n{/if}\n'
        ) in text


# The song's page.


def test_the_songs_header_and_totals_are_the_hand_worked_ones(zone):
    con = _site(zone)

    chosen = _one(con, SONG, "chosen", "a1")
    assert (chosen["name"], chosen["plays"], chosen["place"]) == ("Alpha", 6, 1)
    figures = _one(con, SONG, "figures", "a1")
    assert {key: value for key, value in figures.items() if key in FIGURES_SHOWN} == {
        "artist": "Ada",
        "artist_link": "/artist/?id=ada",
        "album": "Night",
        # The first-play mart's day: the play on 5 January does not count.
        "first_day_label": "31 Jan 2026",
        "last_day_label": "4 Mar 2026",
        "plays": 6,
        "share": "40.0%",
        "share_note": "of all plays",
        "rank": "#1",
        "rank_note": "Among 7 songs",
        # 1 in January, 1 in February and 4 in March.
        "top_month": "Mar 2026",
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
    assert (bare["plays"], bare["share"]) == (1, "6.7%")
    # The first day is the mart's own, whatever the play rows say.
    con.execute("update backtrack.first_plays set first_day = '2026-01-10' where track_id = 'a1'")
    assert _one(con, SONG, "figures", "a1")["first_day_label"] == "10 Jan 2026"
    # The artist's name is the link to the artist's page, and plain words with no artist.
    assert (
        "{#if figures[0]?.artist_link}<a href={figures[0].artist_link}>{figures[0].artist}</a>"
        "{:else}{figures[0]?.artist}{/if}"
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
    assert {key: value for key, value in figures.items() if key in FIGURES_SHOWN} == {
        "first_day_label": "3 Mar 2026",
        "last_day_label": "4 Mar 2026",
        "since_label": "2 Mar 2026",
        "since_note": (
            "Counted since the first play that says where it was started from, on 2 Mar 2026. "
            "Older plays don't say which playlist they came from."
        ),
        "plays": 2,
        # 2 of the 9 counted plays from 2 March on.
        "share": "22.2%",
        "share_note": "of plays since then",
        "rank": "#1",
        "rank_note": "Among 2 playlists",
        "songs": 1,
        "top_month": "Mar 2026",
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
    assert _one(con, PLAYLIST, "figures", "made")["share"] == "11.1%"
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
        (row["rank"], row["name"], row["artist"], row["plays"], row["link"])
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
    # The artist beside a song opens the artist's page, and one with no artist yet has none.
    links = {row["name"]: row["artist_link"] for row in _q(con, PLAYLIST, "songs", "mine")}
    assert (links["I"], links["H"]) == ("/artist/?id=ada", None)
    figures = _one(con, PLAYLIST, "figures", "mine")
    assert (figures["plays"], figures["songs"]) == (12, 9)
    assert _q(con, PLAYLIST, "songs", "other")[0]["plays"] == 1


# Covers.


def _cover_of(con, kind, item):
    """The row `backtrack.covers` has for an item, which the other pages draw."""
    return con.execute(
        "select link_kind, link_id, image_url from backtrack.covers where kind = ? and item_id = ?",
        [kind, item],
    ).fetchall()


def _cover_in(row):
    return [(row["cover_kind"], row["cover_id"], row["cover_image"])]


def test_every_cover_is_the_one_the_other_pages_draw(zone):
    # `mine` gives its first song an album whose ID and address hold every character that
    # means something in markup: the page's queries hand them on as they are, and the
    # component writes them (tests/test_dashboard_look.py).
    odd = "al\"b<u>m&'s"
    con = _site(
        zone,
        albums={**CATALOGUE["albums"], "a1": odd},
        covers={
            **CATALOGUE["covers"],
            odd: "https://img.example/x?a=1&b=\"2\"<3>'4' (5)\\\t6\n7\f8\r9",
        },
    )
    compared = set()
    for page in DETAILS:
        own = "song" if page == SONG else KIND[page]
        for row in _q(con, page, PICKER[page]):
            item = row[ID_COLUMN[page]]
            assert _cover_in(_one(con, page, "figures", item)) == _cover_of(con, own, item), item
            for name, kind, key in (
                ("songs", "song", "track_id"),
                ("albums", "album", "album_id"),
                ("more", "song", "track_id"),
            ):
                if name in HELD[page]:
                    for listed in _q(con, page, name, item):
                        assert _cover_in(listed) == _cover_of(con, kind, listed[key]), (page, name)
                        compared.add((page, name))
        for row in _q(con, page, "matches"):
            assert _cover_in(row) == _cover_of(con, own, row[ID_COLUMN[page]]), page
    assert compared == {
        (ARTIST, "songs"), (ARTIST, "albums"), (SONG, "more"), (PLAYLIST, "songs"),
    }
    # An album with no image keeps its link, and a song with no album has none.
    assert _cover_in(_one(con, SONG, "figures", "c1")) == [("album", "cy-album", None)]
    assert _cover_in(_one(con, SONG, "figures", "n1")) == [("album", None, None)]
    assert _cover_in(_one(con, SONG, "figures", "a1"))[0][1] == odd

    # A cover is joined to rows already counted: with every cover gone, or there twice, no
    # figure moves on any page.
    def figures():
        return {
            (page, name, row[ID_COLUMN[page]]): {
                key: value
                for line in _q(con, page, name, row[ID_COLUMN[page]])[:1]
                for key, value in line.items()
                if not key.startswith("cover_")
            }
            for page in DETAILS
            for row in _q(con, page, PICKER[page])
            for name in [*HELD[page], "matches"]
        }

    before = figures()
    con.execute("delete from backtrack.covers")
    assert figures() == before
    # No query writes markup, and the page draws none as it is.
    for page in DETAILS:
        assert "{@html" not in _page_text(page) and "http" not in _page_text(page), page
        for name, sql in page_queries(page).items():
            assert not re.findall(r"<[a-z][^>]*>", sql), f"{page}: {name}"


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
        (ARTIST, "places", "link"): ("playlist", playlist),
        (SONG, "places", "link"): ("playlist", playlist),
        (PLAYLIST, "songs", "artist_link"): ("artist", artist),
        (SONG, "songs", "link"): ("song", song),
        (SONG, "matches", "link"): ("song", song),
        (SONG, "figures", "artist_link"): ("artist", artist),
        (PLAYLIST, "playlists", "link"): ("playlist", playlist),
        (PLAYLIST, "matches", "link"): ("playlist", playlist),
        (PLAYLIST, "songs", "link"): ("song", song),
    }
    for (page, name, column), (kind, item) in links.items():
        link = _q(con, page, name)[0][column]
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
    assert (figures["plays"], figures["share"]) == (1, "50.0%")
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
    assert _one(con, ARTIST, "figures", "ada")["share"] == "6.3%"
    assert _one(con, SONG, "figures", "a1")["share"] == "6.3%"
    assert _one(con, PLAYLIST, "figures", "mine")["share"] == "6.3%"
    # The rest: 15 in 16 is 93.75%, written 93.8%.
    assert _one(con, ARTIST, "figures", "bob")["share"] == "93.8%"
    assert _one(con, SONG, "figures", "b1")["share"] == "93.8%"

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
    assert _one(thirds, ARTIST, "figures", "ada")["share"] == "33.3%"
    assert _one(thirds, ARTIST, "figures", "bob")["share"] == "66.7%"
    assert _one(thirds, SONG, "figures", "a1")["share"] == "33.3%"
    assert _one(thirds, SONG, "figures", "b1")["share"] == "66.7%"
    assert _one(thirds, PLAYLIST, "figures", "mine")["share"] == "33.3%"
    assert _one(thirds, PLAYLIST, "figures", "made")["share"] == "66.7%"


# Real builds, with Evidence itself, on crafted warehouses. They need Node and the
# installed packages (`make dashboard-build` installs them), so they run on the laptop and
# are skipped in CI's unit tests, which have neither. CI's `dashboard` job builds the site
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
    assert {
        row["link"].split("?id=")[1]: row["detail"].split(" · ")[0] for row in songs
    } == wanted
    # Each song's own page, in its header.
    assert {song: _one(con, SONG, "figures", song)["album"] for song in wanted} == wanted
    # The Charts page: the two albums with no name are "(no name)" on the Albums tab, and a
    # song with no album is in no row of it.
    albums = _listed(con, CHARTS, "top", "name", "plays", tab="albums")
    assert albums == [(NO_NAME, 5), (NO_NAME, 3), ("Named", 2)]
    # The playlist's page names no album: its songs have their artist beside them.
    for row in _q(con, PLAYLIST, "songs", "mix"):
        assert "album" not in row and NO_ALBUM not in row.values()
    # The song's page, in its list of the artist's other songs.
    for song in wanted:
        assert {row["track_id"]: row["album"] for row in _q(con, SONG, "more", song)} == {
            other: album for other, album in wanted.items() if other != song
        }
    # And "(no album yet)" is written only behind the test of whether the song has one: once on
    # the artist's page, and on the song's page for the song and for the list.
    for page, times in ((ARTIST, 1), (SONG, 2)):
        text = (PAGES / page).read_text()
        assert text.count(NO_ALBUM) == times, page
        assert text.count(f"album_id is null then '{NO_ALBUM}'") == times, page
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
    (OVERVIEW, "last_year"),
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


# The three lists: which column is the ID, which is drawn as the name, and which address
# each goes to. A list of ours takes the columns' names (dashboard/components/RankedList.svelte).
OVERVIEW_LISTS = [
    '<RankedList data={top_songs} title="Top songs" id=track_id name=song link=song_link '
    'detail=artist detailLink=artist_link empty="No plays in this period." />',
    '<RankedList data={top_artists} title="Top artists" id=artist_id name=artist '
    'link=artist_link empty="No plays in this period." />',
    '<RankedList data={top_playlists} title="Top playlists" id=playlist_id name=playlist '
    'link=playlist_link detail=owner empty="No plays from a playlist in this period.">',
]
# The number one's two names and a card's two. The song always has a page. A song with no
# artist yet has no artist link, and its words stay plain text.
NUMBER_ONE_NAMES = (
    "<a href={top_songs[0].song_link}>{top_songs[0].song}</a>",
    "{#if top_songs[0].artist_link}<a href={top_songs[0].artist_link}>{top_songs[0].artist}</a>"
    "{:else}{top_songs[0].artist}{/if}",
)
CARD_NAMES = (
    '<div class="font-medium"><a href={song.song_link}>{song.song}</a></div>\n'
    '<div class="second-line">{#if song.artist_link}<a href={song.artist_link}>{song.artist}</a>'
    "{:else}{song.artist}{/if}</div>\n"
)
# The Charts page's two (tests/test_dashboard_charts.py holds the whole of each).
CHARTS_NAMES = " id=item_id name=name link=name_link detail=detail detailLink=detail_link "
# How the list draws a row's name and its second line: the address of each is its href, and
# either with no address is plain text.
ROW_NAMES = """\
{#if row[link]}
<a class="name" href={row[link]}>{row[name]}</a>
{:else}
<span class="name" class:nothing={!row[id]}>{row[name]}</span>
{/if}
{#if detail && row[detail]}
<span class="second-line">
{#if detailLink && row[detailLink]}
<a href={row[detailLink]}>{row[detail]}</a>
{:else}
{row[detail]}
{/if}
</span>
{/if}
"""


def test_the_overview_and_the_charts_page_draw_each_name_as_a_link_in_its_own_place():
    overview, charts = _page_text(OVERVIEW), _page_text(CHARTS)
    assert re.findall(r"<RankedList [^>]*>", overview) == OVERVIEW_LISTS
    rows = (PAGES.parent / "components" / "RankedList.svelte").read_text(encoding="utf-8")
    rows = "\n".join(line.strip() for line in rows.splitlines()) + "\n"
    assert ROW_NAMES in rows
    assert rows.count("<a ") == 2
    # The banner, the cards and last year's three are written by hand, so their links are
    # too: the only six on the page, each to an address a query made. tests/
    # test_dashboard_pages.py holds last year's two.
    for names in (*NUMBER_ONE_NAMES, CARD_NAMES):
        assert overview.count(names) == 1, names
    assert len(re.findall(r"<a [^>]*>", overview)) == 6
    assert re.findall(r"<a [^>]*>", QUERY_BLOCK.sub("", charts)) == []
    # Each opens in the same tab, so Back returns to the list.
    for text in (overview, charts, rows):
        assert "openInNewTab" not in text and "target=" not in QUERY_BLOCK.sub("", text)
    lists = re.findall(r"<RankedList [^>]*>", charts)
    assert len(lists) == 2 and all(CHARTS_NAMES in one for one in lists)
    assert "<DataTable" not in charts


SLUGS = {ARTIST: "artist", SONG: "song", PLAYLIST: "playlist"}


def _built(build, page):
    """What a built page says, with a quote written as itself, and its HTML as built.

    The text runs from the day in the header to the end of the page's own part: the rows the
    file carries for the browser come after it, and are no part of what the page says.
    """
    text = built_text(build, SLUGS[page]).replace("&#39;", "'").replace("&quot;", '"')
    text = text[text.index("Data to ") :].split('{"status"')[0]
    html = (build / SLUGS[page] / "index.html").read_text(encoding="utf-8")
    return text, html


def _passed(result):
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    # No query of any page failed: the build printed no line that says one did.
    assert QUERY_FAILED not in result.stdout + result.stderr


# What holds a page's figures, as it is built: out of sight.
CLOSED = r'<div class="settled [^"]*\bclosed\b[^"]*"'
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

    # Each name is on its page as the text it is: the heading, the line under it and the
    # cards. The built files hold its `<` and its `&` written out, so it is never a tag.
    artist, artist_html = _built(build, ARTIST)
    assert (
        " B Artist &lt;b>x&lt;/b> 9 plays, all time "
        "First played 1 Mar 2026 Last played 2 Mar 2026 Plays per month"
    ) in artist
    song, song_html = _built(build, SONG)
    assert (
        "Data to 2 March 2026 Song AB Song A &amp; B &lt;b>x&lt;/b> · &lt;i>al&lt;/i> "
        "5 plays, all time First played 1 Mar 2026 Last played 1 Mar 2026 "
    ) in song
    playlist, playlist_html = _built(build, PLAYLIST)
    assert (
        'Data to 2 March 2026 Playlist IT Playlist It\'s "the" one By O\'Neil &amp; "Co" 6 plays '
        "since 1 Mar 2026 First played 1 Mar 2026 Last played 2 Mar 2026 Counted since the first "
        "play that says where it was started from, on 1 Mar 2026."
    ) in playlist
    for page in DETAILS:
        text, html = _built(build, page)
        for tag in ("<b>x</b>", "<i>al</i>"):
            assert tag not in html, f"{page}: {tag}"
        # The figures are in the file and out of sight: what holds them is closed until the
        # browser has read the address.
        assert len(re.findall(CLOSED, html)) == 1, page
        assert "Not found" not in text and "Back to Charts" not in text, page
    # The cover in each header opens its album or playlist, with its name as text and the
    # image's address with its `&` written out. The playlist has no image, and so its initials
    # alone, and it still opens on Spotify.
    background = "background-image: url('https://img.example/al?a=1&amp;b=2')"
    for html, opens in (
        (artist_html, "album/al"), (song_html, "album/al"), (playlist_html, "playlist/quo"),
    ):
        header = html.split('class="stat-cards')[0]
        assert '<a class="cover ' in header, opens
        assert f'href="https://open.spotify.com/{opens}"' in header, opens
        assert (background in header) == (opens == "album/al"), opens
        assert "<img" not in html.split("Data to ")[1].split("Names and covers from")[0], opens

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
    # A built page holds the nav's links, the artist of the song it was built with, and the
    # link of each row of its lists: SvelteKit checks every one of them.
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
        f'<div class="font-medium"><a href="/song/?id={song}">'
        "It's \"the\" one</a></div>"
    ) in plain
    assert f'<a href="/artist/?id={artist}">&lt;b>x&lt;/b></a>' in plain
    assert '<a href="/song/?id=bare">(no name)</a>' in plain
    assert '<div class="second-line">(no artist yet)</div>' in home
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
        # The sentence and the way back, then the list's own empty state. No figure.
        top = f"Data to 2 March 2026 {SLUGS[page].title()} "
        assert f"{top}{sentences[page]} Back to Charts" in text, page
        # Two links to Charts: the header's, and the way back.
        assert html.count('<a href="/charts/"') == 2, page
        end = (
            f"Find {a_kind[page]} No {SLUGS[page]} to list. How this is counted Names and covers "
            "from"
        )
        assert text.rstrip().endswith(end), page
        for title in ("Plays per month", "Rank", "Most played", "Where the plays", "More by"):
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
        "Data to 2 March 2026 Playlist No playlist has a counted play yet. Only the sync records "
        "which playlist a play came from. Back to Charts"
    ) in playlist
    for page in (ARTIST, SONG):
        text, html = _built(build, page)
        # The starting places: the sentence in place of the bars, and never a zero.
        assert (
            "Where the plays start Only the sync records what a play was started from, and "
            "no play here says yet."
        ) in text, page
        assert "No plays to count." not in text and "Not recorded" not in text, page
        # An album with no image: the song's initials in the header still open the album. An
        # artist's cover is picked from the albums that have one, so theirs open nothing.
        header = html.split('class="stat-cards')[0]
        opens = 'href="https://open.spotify.com/album/night"' in header
        assert opens == (page == SONG) and ('title="No cover"' in header) == (page == ARTIST)
        assert 'class="image' not in header and "background-image" not in header, page
    artist, _ = _built(build, ARTIST)
    assert "Data to 2 March 2026 Artist A Artist Ada 3 plays, all time First played 1 Mar" in artist
    assert "Plays 3 Rank #1 The only artist with a play Share 100.0% of all plays" in artist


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
    assert "Data to 2 March 2026 Artist No artist has a counted play yet. Back to Charts" in artist
    # The most played song has no name, no artist and no album: a plain word for each, a
    # tile with no link for its cover, no link for its artist, and no list of the artist's
    # other songs.
    song, song_html = _built(build, SONG)
    assert (
        "Data to 2 March 2026 Song ? Song (no name) (no artist yet) · (no album yet) 2 plays, "
        "all time First played 1 Mar 2026 Last played 2 Mar 2026 "
    ) in song
    assert "Share 66.7% of all plays" in song and "More by this artist" not in song
    header = song_html.split("Data to ")[1].split('class="stat-cards')[0]
    assert re.search(r'<span class="cover [^"]*" title="No cover"', header)
    assert "/artist/" not in header and "open.spotify.com" not in header
    # The playlist the warehouse has no name for.
    playlist, playlist_html = _built(build, PLAYLIST)
    top = "Data to 2 March 2026 Playlist SP Playlist Spotify-made playlist 2 plays since 1 Mar 2026"
    assert f"{top} First played 1 Mar 2026" in playlist
    assert "Share 66.7% of plays since then" in playlist
    assert 'href="https://open.spotify.com/playlist/made"' in playlist_html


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
        "songs": (
            "first_days.day_label as detail,\n    cast(ranked.plays as integer)",
            "ranked.plays",
            "ranked.plays_of_artist",
        ),
        "albums": ("format('{:,}', ranked.songs)", "ranked.songs", "ranked.songs_of_artist"),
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
        "more": ("    ranked.plays,\n    ranked.link", "ranked.plays", "ranked.plays_of_song"),
    },
    PLAYLIST: {
        "songs": (
            "    ranked.artist,\n    '/artist/",
            "ranked.artist",
            "ranked.artist_of_playlist",
        ),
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
        assert text.count("<Value data={chosen} column=") == 2, page
        assert re.search(r"<h2 [^>]*><Value data=\{chosen\} column=\w+ /></h2>", text), page
        assert "<Value data={chosen} column=note />" in text, page
        assert "<BigValue data={figures} value=plays " in text, page
        behind_a_value = set().union(*(_reads_of(page, name) for name in BEHIND_A_VALUE))
        # Every query is one of those, or one the build below plants a mistake in, apart
        # from the warning's query, which the page's first `{#if}` reads: the build that
        # plants a mistake in it on every page is in tests/test_dashboard_pages.py.
        assert set(page_queries(page)) == behind_a_value | set(BEHIND_A_TABLE[page]) | {
            "build_warning",
        }, page
        assert not behind_a_value & set(BEHIND_A_TABLE[page]), page


# One query of each page at a time: five builds plant every query a table shows. When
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
    assert len(ROUNDS) == 5 and ROUNDS[0] == {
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
    # The list of every artist is read by `chosen`, which a Value shows: a mistake in it stops
    # the strict build with no help from the Makefile.
    def plant(page):
        good = "    counted.plays / total.plays as share,"
        assert page.count(good) == 1
        return page.replace(good, good.replace("total.plays", "total.playss"))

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

