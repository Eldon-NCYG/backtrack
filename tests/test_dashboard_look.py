"""The dashboard's look: the frame round every page, the theme, and the covers.

The frame is `pages/+layout.svelte` and what it draws from `components/`. Most tests here
read those files as text or run `covers.sql` with Python's DuckDB, so they need no Node.
What only a built page shows is checked by the strict builds of the other dashboard tests,
through `frame_problems` in tests/dashboard_pages.py.
"""

import colorsys
import hashlib
import json
import re
import subprocess

import pytest
from dashboard_pages import (
    DASHBOARD,
    PAGES,
    ZONES,
    Play,
    crafted_warehouse,
    frame_problems,
    load_sources,
    needs_only_node,
    picked,
    run_page_query,
)

COMPONENTS = DASHBOARD / "components"
LAYOUT = PAGES / "+layout.svelte"
CONFIG = DASHBOARD / "evidence.config.yaml"
LAST_DAY = "2026-11-08"


def _read(path):
    return path.read_text(encoding="utf-8")


def _markup(path):
    """A component's markup: its script, its styles and its comments left out."""
    text = re.sub(r"<(script|style)\b.*?</\1>", "", _read(path), flags=re.DOTALL)
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)


def _styles(path):
    """The style rules of a stylesheet, or of a component's `<style>`: each its media query
    (empty for none), its selector and its body, on one line each."""
    text = _read(path)
    if path.suffix == ".svelte":
        text = "\n".join(re.findall(r"<style>(.*?)</style>", text, re.DOTALL))
    text = " ".join(re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL).split())
    rules = []
    for media, inside, selector, body in re.findall(
        r"@media (\([^)]*\)) \{((?: ?[^{}]+\{[^{}]*\})+) ?\}|([^{}@]+)\{([^{}]*)\}", text
    ):
        found = re.findall(r"([^{}]+)\{([^{}]*)\}", inside) if media else [(selector, body)]
        rules += [(media, one.strip(), what.strip()) for one, what in found]
    assert len(rules) == text.count("{") - text.count("@media"), path.name
    return rules


def _rule(path, selector, media=""):
    """The body of the one rule with this selector."""
    (body,) = [what for when, one, what in _styles(path) if (when, one) == (media, selector)]
    return body


LOOK = COMPONENTS / "look.css"
# Every file that styles something: the stylesheet, each component, and the layout.
STYLED = [LOOK, *sorted(COMPONENTS.glob("*.svelte")), LAYOUT]


# The covers.

KINDS = {"songs": "song", "artists": "artist", "albums": "album", "playlists": "playlist"}


def _covers(con):
    rows = con.execute(
        "select kind, item_id, link_kind, link_id, image_url from backtrack.covers"
    ).fetchall()
    found = {(kind, item): (link_kind, link, image) for kind, item, link_kind, link, image in rows}
    assert len(found) == len(rows), "an item has two covers"
    return found


# Every way a cover is picked. Ada has an album of her own that is played less than the
# compilation she is on, Bob is only on the compilation, and Cat has two albums played the
# same. Dan's own album has no image, Eve's an empty address, and Fay's song has no album.
# Gus is credited second, and Hal's only play was a skip. Ivy has two albums, and the one
# played more is the one whose name and ID sort last. Jo has five played the same, all of one
# name, so only their IDs tell them apart. Kim is the second artist of Lee's album, and has one
# of their own that is played less.
TWINS = {
    "jo-1": "twin-d",
    "jo-2": "twin-b",
    "jo-3": "twin-e",
    "jo-4": "twin-a",
    "jo-5": "twin-c",
}
COVER_PLAYS = [
    *[Play(LAST_DAY, "ada-hit", playlist="mine")] * 3,
    Play(LAST_DAY, "ada-own", playlist="theirs"),
    *[Play(LAST_DAY, "bob-song", playlist="blank")] * 2,
    Play(LAST_DAY, "cat-one"),
    Play(LAST_DAY, "cat-two"),
    Play(LAST_DAY, "dan-song"),
    Play(LAST_DAY, "eve-song"),
    Play(LAST_DAY, "fay-song"),
    Play(LAST_DAY, "hal-song", counted=False),
    *[Play(LAST_DAY, "ivy-more")] * 2,
    Play(LAST_DAY, "ivy-less"),
    *[Play(LAST_DAY, song) for song in TWINS],
    *[Play(LAST_DAY, "kim-guest")] * 2,
    Play(LAST_DAY, "kim-solo"),
]
COVER_CATALOGUE = {
    "artists": {
        "ada-hit": ["ada", "gus"],
        "ada-own": ["ada"],
        "bob-song": ["bob"],
        "cat-one": ["cat"],
        "cat-two": ["cat"],
        "dan-song": ["dan"],
        "eve-song": ["eve"],
        "fay-song": ["fay"],
        "hal-song": ["hal"],
        "ivy-more": ["ivy"],
        "ivy-less": ["ivy"],
        **{song: ["jo"] for song in TWINS},
        "kim-guest": ["kim"],
        "kim-solo": ["kim"],
    },
    "albums": {
        "ada-hit": "compilation",
        "ada-own": "own",
        "bob-song": "compilation",
        "cat-one": "album-1",
        "cat-two": "album-2",
        "dan-song": "no-image",
        "eve-song": "empty-image",
        "fay-song": None,
        "hal-song": "skipped",
        "ivy-more": "played-more",
        "ivy-less": "played-less",
        **TWINS,
        "kim-guest": "joint",
        "kim-solo": "kims-own",
    },
    # The tie goes to the name that sorts first, which is not the ID that does.
    "album_names": {
        "album-1": "Zeta",
        "album-2": "Beta",
        "played-more": "Zulu",
        "played-less": "Alpha",
        **dict.fromkeys(TWINS.values(), "Twin"),
    },
    "album_artists": {"compilation": ["various"], "joint": ["lee", "kim"]},
    "covers": {
        "no-image": None,
        "empty-image": "",
        "mine": "https://covers.example/mine.jpg?a=1&b=(2)",
        "blank": "",
    },
}


@pytest.mark.parametrize("zone", ZONES[:1])
def test_each_items_cover_is_its_own_and_the_charts_page_draws_that_one(zone):
    con = load_sources(crafted_warehouse(COVER_PLAYS, LAST_DAY, time_zone=zone, **COVER_CATALOGUE))
    covers = _covers(con)

    # The items with no image show their initials, and still open the album or the playlist
    # when there is one. An artist's albums with no image are never picked.
    compared, bare, listed = {}, {}, 0
    for tab, kind in KINDS.items():
        for row in run_page_query(con, "charts.md", "items", picked(tab=tab)):
            _, link_id, image = covers[(kind, row["item_id"])]
            compared[(kind, row["item_id"])] = link_id
            if image is None:
                bare[(kind, row["item_id"])] = link_id
        for row in run_page_query(con, "charts.md", "top", picked("all", tab=tab)):
            shown = (row["cover_kind"], row["cover_id"], row["cover_image"])
            assert shown == covers[(kind, row["item_id"])], (kind, row["item_id"])
            listed += 1
    assert listed > 20
    assert bare == {
        ("song", "dan-song"): "no-image",
        ("song", "eve-song"): "empty-image",
        ("song", "fay-song"): None,
        ("artist", "dan"): None,
        ("artist", "eve"): None,
        ("artist", "fay"): None,
        ("artist", "hal"): None,
        ("album", "no-image"): "no-image",
        ("album", "empty-image"): "empty-image",
        ("playlist", "theirs"): "theirs",
        ("playlist", "blank"): "blank",
    }

    # Which album each artist's cover is, by hand.
    assert compared[("artist", "ada")] == "own"
    assert compared[("artist", "bob")] == "compilation"
    assert compared[("artist", "cat")] == "album-2"
    assert compared[("artist", "ivy")] == "played-more"
    assert compared[("artist", "jo")] == "twin-a"
    assert compared[("artist", "kim")] == "kims-own"
    assert covers[("song", "fay-song")] == ("album", None, None)
    assert covers[("song", "dan-song")] == ("album", "no-image", None)
    assert covers[("album", "empty-image")] == ("album", "empty-image", None)
    assert covers[("playlist", "mine")][2] == "https://covers.example/mine.jpg?a=1&b=(2)"
    assert covers[("playlist", "theirs")] == ("playlist", "theirs", None)
    assert covers[("playlist", "blank")] == ("playlist", "blank", None)
    # One row for every item the warehouse holds, a featured artist and a skipped song too.
    assert covers[("artist", "gus")] == covers[("artist", "hal")] == ("album", None, None)
    assert covers[("song", "hal-song")][1] == "skipped"
    counts = {kind: sum(1 for found, _ in covers if found == kind) for kind in KINDS.values()}
    assert counts == {"song": 18, "artist": 13, "album": 16, "playlist": 3}


def test_a_warehouse_with_nothing_to_show_still_gives_a_row():
    con = load_sources(crafted_warehouse([], LAST_DAY))
    assert _covers(con) == {(None, None): (None, None, None)}
    # No album and no playlist, but a song and its artist.
    con = load_sources(
        crafted_warehouse([Play(LAST_DAY, "solo")], LAST_DAY, albums={"solo": None})
    )
    assert _covers(con) == {
        ("song", "solo"): ("album", None, None),
        ("artist", "solo-artist"): ("album", None, None),
    }


def test_a_cover_is_a_link_with_its_image_over_its_initials_and_no_image_element():
    text = _read(COMPONENTS / "Cover.svelte")
    markup = _markup(COMPONENTS / "Cover.svelte")
    # No image element, so there is nothing a browser could mark as broken: the image is a
    # background, whole and never cropped, laid over the initials. One that does not load
    # is not drawn, which leaves them showing.
    assert "<img" not in markup
    assert text.count("background-image: url('{address}')") == 1
    assert re.search(r"\.image \{[^}]*background: center / contain no-repeat;", text)
    assert markup.index('class="initials"') < markup.index('class="image"')
    # Nothing is drawn after the image, so nothing is on top of it.
    after = markup.split('class="image"', 1)[1]
    assert "<span" not in after.split("</a>", 1)[0]
    # Svelte writes a name as text everywhere but in `@html`.
    assert "@html" not in text
    assert 'target="_blank"' in markup
    assert 'rel="noopener noreferrer"' in markup
    # Every character that could end the address in its style is written as a percent code.
    for code in ("%22", "%27", "%3C", "%3E", "%5C", "%28", "%29", "%20", "%09", "%0A", "%0C"):
        assert f"'{code}'" in text, code
    assert "'%0D'" in text
    assert (
        "address.replace(/[\"'<>\\\\() \\t\\n\\f\\r]/g, (character) => CODES[character]);"
    ) in text
    # The address in the style is the one that went through it, and nothing else is.
    assert "$: address = image ? inAStyle(image) : '';" in text


@needs_only_node
def test_nothing_in_an_images_address_ends_the_style_it_is_put_in(tmp_path):
    # Every character a style reads as something else, in one address: both quotes, the angle
    # and round brackets, the backslash, a space, a tab and the three line breaks. This runs the
    # component's own code. An & is left alone: Svelte writes an attribute's own characters out.
    module = _read(COMPONENTS / "Cover.svelte").split('<script context="module">')[1]
    script = tmp_path / "cover.mjs"
    script.write_text(
        module.split("</script>")[0] + "\nconsole.log(inAStyle(JSON.parse(process.argv[2])));\n",
        encoding="utf-8",
    )
    hostile = "https://img.example/x?a=1&b=\"2\"<3>'4' (5)\\\t6\n7\f8\r9"
    done = subprocess.run(
        ["node", str(script), json.dumps(hostile)], capture_output=True, text=True, check=True
    )
    assert done.stdout == (
        "https://img.example/x?a=1&b=%222%22%3C3%3E%274%27%20%285%29%5C%096%0A7%0C8%0D9\n"
    )


def test_a_cover_is_square_and_has_a_link_only_with_something_to_open():
    file = COMPONENTS / "Cover.svelte"
    text, markup = _read(file), _markup(file)
    # As high as it is wide, so an image is never stretched and the tile is never a strip.
    (box,) = re.findall(r"\$: box = `([^`]*)`;", text)
    assert box.startswith("width: ${size}px; height: ${size}px; ")
    assert markup.count("style={box}") == 2
    # And it stays so beside a long name, which would squeeze it.
    assert "flex: none;" in _rule(file, ".cover")
    # The image is as Spotify gives it: nothing makes it fainter or changes its colours.
    drawn = markup + " ".join(body for *_, body in _styles(file))
    for change in ("opacity", "filter", "blend", "transform"):
        assert change not in drawn, change
    # Both a kind and an ID, or there is no link: a song with no album has a kind alone, and
    # would open a page of Spotify's that is not there.
    linked, plain = re.fullmatch(
        r"\s*\{#if linkKind && linkId\}(.*)\{:else\}(.*?)\{/if\}\s*", markup, re.DOTALL
    ).groups()
    assert linked.count("<a") == 1
    assert 'href="https://open.spotify.com/{linkKind}/{encodeURIComponent(linkId)}"' in linked
    assert "<a" not in plain and "href" not in plain
    assert plain.split("<span", 1)[1].startswith(' class="cover" title="No cover" ')
    # Both show the initials: the first letter or digit of the first two words, and a
    # question mark for no name.
    for part in (linked, plain):
        assert part.count("{initialsOf(name)}") == 1
    (initials,) = re.findall(r"const initialsOf = \(name\) => \{(.*?)\n\t\};", text, re.DOTALL)
    assert [line.strip() for line in initials.strip().splitlines()] == [
        "const text = (name ?? '').trim();",
        "if (text === '' || text === '(no name)') return '?';",
        "const letters = text",
        ".split(/\\s+/)",
        ".map((word) => word.match(/[\\p{L}\\p{N}]/u)?.[0])",
        ".filter(Boolean);",
        "return (letters.length ? letters.slice(0, 2).join('') : Array.from(text)[0])"
        ".toUpperCase();",
    ]


def test_every_cover_is_handed_its_items_own_link_and_image():
    tags = [
        " ".join(tag.split())
        for path in (
            PAGES / "index.md",
            COMPONENTS / "RankedList.svelte",
            *(PAGES / f"{kind}.md" for kind in ("artist", "song", "playlist")),
        )
        for tag in re.findall(r"<Cover\b(.*?)/>", _read(path), re.DOTALL)
    ]

    def props(item, name, key, size=""):
        return (
            f"id={{{item}{key}}} name={{{item}{name}}} linkKind={{{item}.cover_kind}} "
            f"linkId={{{item}.cover_id}} image={{{item}.cover_image}}{size}"
        )

    assert tags == [
        props("top_songs[0]", ".song", ".track_id", " size={200}"),
        props("song", ".song", ".track_id", " size={52}"),
        # Last year's three have a list's cover: 40 px, the component's own size.
        props("item", ".name", ".item_id"),
        props("row", "[name]", "[id]", " {size}"),
        # A detail page's: the ID and the name are the item's, and the cover is joined beside
        # its figures.
        *(
            f"id={{chosen[0].{key}}} name={{chosen[0].{name}}} linkKind={{figures[0]?.cover_kind}} "
            "linkId={figures[0]?.cover_id} image={figures[0]?.cover_image} size={200}"
            for key, name in (
                ("artist_id", "artist_name"), ("track_id", "name"), ("playlist_id", "name"),
            )
        ),
    ]


# The frame and the theme.

# What a built page has of our frame, and what Evidence's own has in its place.
OUR_PAGE = (
    '<html><head><meta name="referrer" content="no-referrer"></head><body>'
    '<header class="site-header svelte-1abc"><a class="home" href="/"><svg></svg>'
    '<span>Backtrack</span></a><nav><a href="/">Overview</a>'
    '<a href="/charts/" aria-current="page">Charts</a><a href="/habits/">Habits</a>'
    '<a href="/data-health/">Data health</a></nav>'
    '<p class="last-day">Data to 8 November 2026</p></header><main>The page</main>'
    '<img src="/spotify-logo.svg" alt="Spotify"></body></html>'
)
STOCK_PAGE = (
    '<html><head></head><body><header class="fixed top-0"><a href="/">Evidence</a></header>'
    '<aside class="w-48"><a href="/charts">Charts</a></aside><main>The page</main>'
    '<div>On this page</div><a href="https://evidence.dev">Built with Evidence</a></body></html>'
)


def test_a_page_in_evidences_own_frame_is_told_from_one_in_ours():
    # The builds that run this check on a real page need Node, so what it can see is held
    # here, where every run of the tests holds it.
    day = "8 November 2026"
    for route in ("charts", "artist", "song", "playlist"):
        assert frame_problems(OUR_PAGE, route, day) == [], route
    no_logo = "Spotify's logo is not under the page once"
    no_tag = "the no-referrer tag is not in the head once"
    theirs = "Evidence's own frame is there: "
    assert frame_problems(STOCK_PAGE, "charts", day) == [
        "0 headers of ours, not one",
        no_tag,
        no_logo,
        f"{theirs}Built with Evidence",
        f"{theirs}On this page",
        f"{theirs}<aside",
        f"{theirs}evidence.dev",
    ]

    def spoiled(old, new, route="charts"):
        assert OUR_PAGE.count(old) == 1, old
        (problem,) = frame_problems(OUR_PAGE.replace(old, new), route, day)
        return problem

    # One fault at a time in our own.
    logo, tag = '<img src="/spotify-logo.svg" alt="Spotify">', '<meta name="referrer"'
    assert spoiled(logo, "") == no_logo
    assert spoiled(logo, logo * 2) == no_logo
    assert spoiled("<head>", f'<head>{tag} content="no-referrer">') == no_tag
    assert spoiled("<main>", f'<main>{tag} content="origin">') == no_tag
    assert spoiled("Data to 8 November 2026", "") == "the header does not say the last day"
    assert spoiled(' aria-current="page"', "").startswith("the header's links are ")
    assert spoiled('<a href="/habits/">Habits</a>', "").startswith("the header's links are ")
    (problem,) = frame_problems(OUR_PAGE, "habits", day)
    assert problem.startswith("the header's links are ")


def test_the_layout_loads_our_styles_after_evidences():
    # Ours count only when they come after: many rules of the two weigh the same. The first
    # two are what the layout in Evidence's template loads.
    assert re.findall(r"^\timport '([^']+\.css)';$", _read(LAYOUT), re.MULTILINE) == [
        "@evidence-dev/tailwind/fonts.css",
        "../app.css",
        "$lib/look.css",
    ]


def test_the_headers_query_reads_a_column_the_freshness_query_gives():
    # tests/test_dashboard_pages.py builds a site with a bad column there and sees it stop.
    text = _read(LAYOUT)
    (query,) = re.findall(r"const FRESHNESS = '([^']+)';", text)
    con = load_sources(crafted_warehouse([Play(LAST_DAY, "one")], LAST_DAY))
    found = con.execute(query)
    (column,) = [description[0] for description in found.description]
    assert found.fetchall() == [("8 November 2026",)]
    # The column is the one the header is handed, from the rows saved under the one name.
    assert f"$: lastDay = answer?.[0]?.{column} ?? '';" in text
    (name,) = re.findall(r"data\.data\?\.(\w+)", text)
    assert text.count(f"data.__db.query(FRESHNESS, {{ query_name: '{name}' }})") == 1


def test_the_header_is_as_wide_as_the_page_whose_content_is_1280_px():
    (width,) = re.findall(r'<EvidenceDefaultLayout\b[^>]* maxWidth="(\d+)"', _read(LAYOUT))
    header = COMPONENTS / "Header.svelte"
    inner = _rule(header, ".inner")
    assert "box-sizing: border-box;" in inner and "margin: 0 auto;" in inner
    assert re.findall(r"max-width: (\d+)px;", inner) == [width]
    # Evidence's own padding on each side of the page, which the header repeats so that the
    # two line up. Both widths hold it.
    (padding,) = re.findall(r"^padding: \d+px (\d+)px;$", _rule(header, ".inner", WIDE))
    assert int(padding) == 48
    assert int(width) - 2 * int(padding) == 1280
    # And nothing of ours narrows the page inside that.
    for file in STYLED:
        for _, selector, body in _styles(file):
            if selector.split(",")[0].split()[-1] in ("#evidence-main-article", "article", "main"):
                assert "width" not in body and "padding" not in body, selector


WIDE = "(min-width: 768px)"


def test_nothing_is_wider_than_a_phone():
    # Only a browser shows that a page does not scroll sideways at 390 px. This holds what
    # keeps it from that: columns that may be narrower than what is in them, rows that wrap,
    # and no part with a width of its own over the 342 px a page has there.
    assert "grid-template-columns: repeat(2, minmax(0, 1fr));" in _rule(
        LOOK, "#evidence-main-article .stat-cards"
    )
    assert "grid-template-columns: repeat(5, minmax(0, 1fr));" == _rule(
        LOOK, "#evidence-main-article .stat-cards", "(min-width: 1024px)"
    )
    # The Habits page's four figures are in one row on a laptop, and its pairs always are.
    assert "grid-template-columns: repeat(4, minmax(0, 1fr));" == _rule(
        LOOK, "#evidence-main-article .stat-cards.four", "(min-width: 1024px)"
    )
    assert "grid-template-columns: repeat(2, minmax(0, 1fr));" in _rule(
        LOOK, "#evidence-main-article .stat-cards.two", "(min-width: 1024px)"
    )
    for file, selector in (
        (LOOK, "#evidence-main-article .tile"),
        (LOOK, "#evidence-main-article .names, #evidence-main-article .number-one"),
        (LOOK, "#evidence-main-article .number-one-chart"),
        (LOOK, "#evidence-main-article .last-year .one"),
        (COMPONENTS / "Card.svelte", ".card"),
        (COMPONENTS / "RankedList.svelte", "li"),
        (COMPONENTS / "RankedList.svelte", ".names"),
        (COMPONENTS / "BarList.svelte", ".names"),
        (COMPONENTS / "StatusList.svelte", ".names"),
    ):
        body = _rule(file, selector)
        assert "min-width: 0;" in body, selector
        if ".names" in selector:
            assert "overflow-wrap: anywhere;" in body, selector
    for file, selector in (
        (COMPONENTS / "Header.svelte", ".inner"),
        (COMPONENTS / "Header.svelte", "nav"),
        (LOOK, "#evidence-main-article [role='group']"),
    ):
        assert "flex-wrap: wrap;" in _rule(file, selector), selector

    overview = _read(PAGES / "index.md")
    # The lists are one column until there is room for three, and the banner's words go under
    # its cover.
    assert re.findall(r'class="([^"]*\bgrid\b[^"]*)"', overview) == [
        "grid grid-cols-1 gap-6 lg:grid-cols-3"
    ]
    # The Charts page's two columns and the Habits page's three are one column on a phone.
    # The Habits page's three are as tall as each other, as the Overview's are.
    for page, columns in (
        ("charts.md", "items-start gap-6 lg:grid-cols-5"),
        ("habits.md", "gap-6 lg:grid-cols-3"),
    ):
        text = _read(PAGES / page)
        assert re.findall(r'class="([^"]*\bgrid\b[^"]*)"', text) == [
            f"grid grid-cols-1 {columns}"
        ]
        assert not re.search(r"\b(min-)?w-\[", text), page
    # A list with a share and a trend has them under the plays and the name on a phone, and in
    # columns of their own when there is room.
    ranked = COMPONENTS / "RankedList.svelte"
    assert _rule(ranked, ".wide li, .wide .titles") == (
        "display: grid; "
        "grid-template: 'rank cover names plays' auto 'rank cover trend share' auto "
        "/ 18px var(--cover) minmax(0, 1fr) auto; gap: 2px 12px; align-items: center;"
    )
    assert _rule(ranked, ".wide li, .wide .titles", "(min-width: 768px)") == (
        "grid-template: 'rank cover names trend plays share' auto "
        "/ 18px var(--cover) minmax(0, 1fr) 90px 44px 44px;"
    )
    assert '<div class="flex flex-wrap items-center gap-6">\n<Cover ' in overview
    widths = [int(size) for size in re.findall(r"size=\{(\d+)\}", overview)]
    assert widths and not re.search(r"\b(min-)?w-\[", overview)
    # The number one's chart takes the room beside the words, and a line of its own when
    # there is too little: a phone has 300 px inside a card.
    assert "flex: 1 1 340px;" in _rule(LOOK, "#evidence-main-article .number-one-chart")
    facts = _rule(LOOK, "#evidence-main-article .facts")
    assert "grid-template-columns: max-content minmax(0, 1fr);" in facts
    for file in STYLED:
        for media, _, body in _styles(file):
            if not media.startswith("(min-width"):
                for name, value in re.findall(r"([\w-]+): ([^;]+);", body):
                    if name in ("width", "min-width", "flex-basis", "flex"):
                        widths += [int(size) for size in re.findall(r"(\d+)px", value)]
        widths += [int(size) for size in re.findall(r'\bwidth="(\d+)"', _markup(file))]
    assert max(widths) <= 342


def test_last_years_card_is_one_row_on_a_laptop_and_stacks_on_a_phone():
    # Its title and days beside the three and not over them, which is what keeps it slim.
    article = "#evidence-main-article"
    laptop = "(min-width: 1024px)"
    card = _rule(LOOK, f"{article} .last-year .card", laptop)
    assert "display: grid;" in card
    assert "grid-template-columns: 160px minmax(0, 1fr);" in card
    body = _rule(LOOK, f"{article} .last-year .card > .body", laptop)
    assert "grid-column: 2;" in body and "grid-row: 1 / span 2;" in body and "margin: 0;" in body
    three = f"{article} .last-year .three"
    assert "grid-template-columns: repeat(3, minmax(0, 1fr));" in _rule(LOOK, three, laptop)
    # One column under that width.
    assert "display: grid;" in _rule(LOOK, three)
    assert "grid-template-columns: minmax(0, 1fr);" in _rule(LOOK, three)
    # A very long name is cut after two lines and an artist's after one, and each is whole in
    # its title, so no name makes the card tall.
    for name, lines in (("two-lines", 2), ("one-line", 1)):
        rule = _rule(LOOK, f"{article} .last-year .{name}")
        assert f"-webkit-line-clamp: {lines};" in rule and "overflow: hidden;" in rule, name
        assert "display: -webkit-box;" in rule and "-webkit-box-orient: vertical;" in rule, name
    # What is cut off at the box's edge would cut the ring round a link too.
    assert "outline-offset: -2px" in _rule(LOOK, f"{article} .last-year .names a:focus-visible")
    # The card's parts are named by the card itself.
    card = _markup(COMPONENTS / "Card.svelte")
    for part in ('class="card"', 'class="title"', 'class="note"', 'class="body"'):
        assert card.count(part) == 1, part


def test_the_lists_numbers_have_a_title_over_them_only_when_there_are_numbers():
    file = COMPONENTS / "RankedList.svelte"
    text = " ".join(_markup(file).split())
    # Inside the block that draws rows, before them: a list with none, or one that failed,
    # has no title over nothing. Each row says "plays" for a screen reader already, and
    # "of the plays" after a share.
    drawn = text.split("let:loaded>", 1)[1].split('slot="empty"', 1)[0]
    assert drawn.index('<div class="titles" aria-hidden="true">') < drawn.index("<ol>")
    titles = drawn.split('<div class="titles" aria-hidden="true">', 1)[1].split("</div>", 1)[0]
    assert titles.strip() == (
        '{#if trend}<span class="trend">Trend</span>{/if} <span class="plays">Plays</span> '
        '{#if share}<span class="share">Share</span>{/if}'
    )
    assert text.count('class="titles"') == 1
    assert '<span class="sr-only">of the plays</span>' in drawn
    # At the right edge of the card, where every row's number ends.
    assert "text-align: right;" in _rule(file, ".plays, .share")
    assert "text-align: right;" in _rule(file, ".titles")
    row = text.split("<li>", 1)[1].split("</li>", 1)[0]
    assert row.rindex('<span class="plays">') > row.rindex('<span class="names">')


def _light(colour):
    """How light a colour is, as the contrast rule (WCAG 2) counts it: 0 for black."""
    parts = [int(colour[place : place + 2], 16) / 255 for place in (1, 3, 5)]
    red, green, blue = (
        part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(one, other):
    lighter, darker = sorted((_light(one), _light(other)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


# The components with no words of their own to colour.
NO_COLOUR = ("BackToCharts.svelte", "Cover.svelte", "Settled.svelte", "StatusTile.svelte")


def test_the_stylesheet_reaches_into_a_component_only_where_it_means_to():
    # Its rules are stronger than a component's own, so a class with the same name by chance
    # would change that component on every page, as "label" once did to the period filter.
    def classes(path):
        return {
            name
            for _, selector, _ in _styles(path)
            for name in re.findall(r"\.([A-Za-z][\w-]*)", selector)
        }

    shared = {path.name: classes(path) & classes(LOOK) for path in STYLED[1:]}
    assert {name: found for name, found in shared.items() if found} == {
        # The parts of a card, which a row of figures and last year's strip lay out their way.
        "Card.svelte": {"card", "title", "body"},
        # A cover's link gets no underline.
        "Cover.svelte": {"cover"},
        # A name and the line under it are the same in every list and in the pages' own rows.
        "BarList.svelte": {"names", "second-line"},
        "RankedList.svelte": {"names", "second-line", "pages"},
        "StatusList.svelte": {"names"},
    }


def test_all_text_stands_out_from_what_is_behind_it():
    # At least 4.5 to 1, the least WCAG asks of small text. What Evidence colours itself, and
    # a colour one of its own rules gives in place of ours, only a browser shows.
    assert round(_contrast("#000000", "#ffffff"), 2) == 21
    theme = dict(re.findall(r'^    ([\w-]+): "(#\w{6})"$', _read(CONFIG), re.MULTILINE))

    def colour_of(value):
        named = re.fullmatch(r"hsl\(var\(--twc-([\w-]+)\)\)", value)
        return theme[named[1]] if named else value

    card = re.search(r"background: (#\w{6});", _rule(COMPONENTS / "Card.svelte", ".card"))[1]
    tile = re.search(r"background: (#\w{6});", _rule(LOOK, "#evidence-main-article .tile"))[1]
    behind = [theme["base"], theme["base-200"], card, tile]
    # The colours the theme gives to words, on anything a page is made of.
    pairs = [
        (f"{name} in the theme", theme[name], ground)
        for name in ("base-heading", "base-content", "base-content-muted", "warning", "negative")
        for ground in behind
    ]
    # Every colour we give to words ourselves. One with no background of its own may be on
    # any of them.
    for file in STYLED:
        for _, selector, body in _styles(file):
            said = dict(re.findall(r"([\w-]+): ([^;]+?)(?: !important)?;", body))
            if "color" not in said or selector == ".initials":
                continue
            ground = said.get("background", "transparent")
            for one in behind if ground == "transparent" else [colour_of(ground)]:
                pairs.append((f"{file.name} {selector}", colour_of(said["color"]), one))
    assert {file for file in STYLED if any(where.startswith(file.name) for where, *_ in pairs)} == {
        *STYLED
    } - {COMPONENTS / name for name in NO_COLOUR}
    # A cover's initials, on the tile of every hue an ID can give.
    cover = _read(COMPONENTS / "Cover.svelte")
    (saturation, lightness) = re.findall(r"return `hsl\(\$\{hash\}, (\d+)%, (\d+)%\)`;", cover)[0]
    assert ") % 360;" in cover and "background-color: ${tileOf(id)}`;" in cover
    letters = re.search(r"color: (#\w{6});", _rule(COMPONENTS / "Cover.svelte", ".initials"))[1]
    for hue in range(360):
        parts = colorsys.hls_to_rgb(hue / 360, int(lightness) / 100, int(saturation) / 100)
        ground = "#" + "".join(f"{round(part * 255):02x}" for part in parts)
        pairs.append((f"a cover of hue {hue}", letters, ground))
    faint = [
        (where, one, other, round(_contrast(one, other), 2))
        for where, one, other in pairs
        if _contrast(one, other) < 4.5
    ]
    assert faint == []


def test_the_site_is_dark_whatever_the_browser_asks_for():
    text = _read(CONFIG)
    assert re.search(r"^appearance:\n  default: dark\n  switcher: false\n", text, re.MULTILINE)
    # One value for each colour is used for both appearances. app.html sets a saved "light"
    # before the page is up, so light has to be the same colours, or it would flash white.
    assert not re.search(r"^\s*(light|dark):", text, re.MULTILINE)
    assert '    base: "#0b0b0b"\n' in text
    palettes, scales = text.split("  colorScales:\n")
    series = re.findall(r'- "(#\w{6})"', palettes)
    assert series == ["#338ced", "#e76624", "#00a888", "#d28e05"]
    ramp = re.findall(r'- "(#\w{6})"', scales)
    assert ramp == [
        "#0e3d7e", "#0f4a96", "#1757ac", "#1b64be", "#2370cd",
        "#257de0", "#338ced", "#519ced", "#6aabf1", "#84b9f3",
    ]  # fmt: skip


def test_one_layout_hides_evidences_frame_and_draws_the_header_on_every_page():
    text = _read(LAYOUT)
    (tag,) = re.findall(r"<EvidenceDefaultLayout\b([^>]*)>", text)
    # 1280 px of content and the 48 px of padding Evidence puts on each side.
    for part in ("hideHeader", "hideSidebar", "hideBreadcrumbs", "hideTOC", 'maxWidth="1376"'):
        assert part in tag.split(), part
    assert text.count("<Header {lastDay} />") == 1
    # One tag, in the head, keeps the site's address out of every cover's request. The whole
    # file has no other, and nothing else on the site writes into the head.
    markup = _markup(LAYOUT)
    (head,) = re.findall(r"<svelte:head>(.*?)</svelte:head>", markup, re.DOTALL)
    assert head.split() == ["<meta", 'name="referrer"', 'content="no-referrer"', "/>"]
    assert text.count("referrer") == 2 and text.count("<meta") == 1
    assert text.count("<svelte:head") == 1
    for component in sorted(COMPONENTS.glob("*.svelte")):
        assert "svelte:head" not in _read(component), component.name
    for page in sorted(PAGES.rglob("*.md")):
        page_text = _read(page)
        assert "svelte:head" not in page_text, page.name
        assert "<meta" not in page_text, page.name
        assert "Data as of" not in page_text, page.name
        assert "backtrack.freshness" not in page_text, page.name
        assert "sidebar_position" not in page_text, page.name


def test_spotifys_logo_is_its_own_file_unaltered_under_every_page():
    # The bytes of Full_Logo_White_RGB.svg in the archive Spotify's design guidelines link to
    # (docs/data-sources.md). The guidelines ask for the white one on a dark background, for
    # no change to it, and for at least 70 px of width.
    file = DASHBOARD / "static" / "spotify-logo.svg"
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    assert digest == "31cdfcdd58d3533a32d287267a1c404f376749b1fc4da99e4baa2233684f053c"
    (image,) = re.findall(r"<img\b[^>]*>", _markup(LAYOUT))
    assert 'src="/spotify-logo.svg"' in image
    assert 'alt="Spotify"' in image
    width, height = (int(re.search(rf'{side}="(\d+)"', image)[1]) for side in ("width", "height"))
    assert width >= 70
    # The file's own shape, so it is not stretched.
    assert abs(width / height - 823.46 / 225.25) < 0.05


def test_the_header_links_the_four_pages_in_order_and_marks_the_current_one():
    text = _read(COMPONENTS / "Header.svelte")
    links = re.findall(r"\{ href: '([^']+)', label: '([^']+)' \}", text)
    assert links == [
        ("/", "Overview"),
        ("/charts/", "Charts"),
        ("/habits/", "Habits"),
        ("/data-health/", "Data health"),
    ]
    # Every other page is a detail page, and is marked under Charts.
    (detail,) = re.findall(r"const DETAIL_PAGES = \[([^\]]*)\]", text)
    files = {f"/{path.stem}/" for path in PAGES.glob("*.md")} - {"/index/"}
    assert set(re.findall(r"'([^']+)'", detail)) == files - {href for href, _ in links}
    # The mark is one a screen reader reads, and more than a colour.
    assert "aria-current={href === current ? 'page' : undefined}" in text
    assert "Data to {lastDay}" in text


def test_links_are_in_the_text_colour_and_underlined_on_hover_and_focus():
    text = _read(LOOK)
    rules = {selector: body for media, selector, body in _styles(LOOK) if not media}
    link = rules["#evidence-main-article a"]
    assert "color: hsl(var(--twc-base-content)) !important;" in link
    # A cover is a link too. One with no image shows letters, and those are not underlined.
    marked = rules[
        "#evidence-main-article a[href]:not(.cover):hover, "
        "#evidence-main-article a[href]:not(.cover):focus-visible"
    ]
    assert "text-decoration: underline !important;" in marked
    assert re.search(r'<a\s+class="cover"', _read(COMPONENTS / "Cover.svelte"))
    underlined = [selector for selector, body in rules.items() if "underline " in body]
    # The third is a link inside a sentence, where no cover is.
    assert len(underlined) == 2 and "p.markdown a.markdown" in underlined[1]
    # The line under a name is smaller and muted, and so is a link in it.
    second = rules["#evidence-main-article .second-line, #evidence-main-article .second-line a"]
    assert second == "color: hsl(var(--twc-base-content-muted)) !important; font-size: 12px;"
    # Nothing is fetched from another server: no font, no image, no other stylesheet.
    assert "@import" not in text
    assert "url(" not in text


def test_a_chart_and_facts_sit_in_a_card_like_a_list():
    # The empty strip under a chart is not there twice, facts at the top of a card start at its
    # top, and "11h 00m" stays on one line in half a phone's width.
    css = LOOK.read_text()
    for rule in (
        ".card > .body > .facts:first-child {\n\tmargin-top: 0;",
        ".card > .body > .chart-container {\n\tmargin-bottom: -12px;",
        "@media (max-width: 1023px) {\n\t#evidence-main-article .stat-cards:is(.four, .two) "
        ":is(.card, .tile) > div > div {\n\t\tfont-size: 26px;",
        "\n\t#evidence-main-article .stat-cards.item :is(.card, .tile) > div > div {\n"
        "\t\tfont-size: 23px;",
    ):
        assert css.count(rule) == 1, rule


def test_a_list_links_only_a_name_with_an_address_and_counts_only_an_item():
    # An album has no page, so its name is text. A month with nothing played has no item: its
    # words are muted, with no cover and no plays beside them.
    markup = " ".join(_markup(COMPONENTS / "RankedList.svelte").split())
    assert (
        '{#if row[link]} <a class="name" href={row[link]}>{row[name]}</a> {:else} '
        '<span class="name" class:nothing={!row[id]}>{row[name]}</span> {/if}'
    ) in markup
    assert (
        "{#if detailLink && row[detailLink]} <a href={row[detailLink]}>{row[detail]}</a> "
        "{:else} {row[detail]} {/if}"
    ) in markup
    assert '<span class="picture"> {#if row[id]} <Cover ' in markup
    assert "<span class=\"plays\"> {#if row[id]} {fmt(row.plays, 'num0')} " in markup
    assert "{@html" not in markup


def test_a_bar_is_as_long_as_its_groups_share_and_in_the_charts_first_blue():
    file = COMPONENTS / "BarList.svelte"
    markup = " ".join(_markup(file).split())
    # The rows are the query's, in its order, and all of them unless the page says how many show
    # at first. A name is text, and a link only with an address.
    each = "{#each loaded.slice(0, rows && !open ? rows : loaded.length) as row (row[key])}"
    assert markup.count("{#each") == markup.count(each) == 1
    assert "\texport let rows = undefined;\n" in _read(file)
    assert (
        "{#if link && row[link]} <a href={row[link]}>{row[name]}</a> {:else} {row[name]} {/if}"
    ) in markup
    # The bar says again what the numbers beside it say, so it is hidden from a screen reader.
    assert (
        '<span class="track" aria-hidden="true"> '
        '<span class="bar" style="width: {100 * row.share}%"></span> </span>'
    ) in markup
    assert "{fmt(row.plays, 'num0')}" in markup and "{fmt(row.share, 'pct1')}" in markup
    (first,) = re.findall(r'- "(#\w{6})"\n      - "#e76624"', _read(CONFIG))
    assert f"background: {first};" in _rule(file, ".bar")
    # A query with no rows says so, and one that failed never says there is nothing.
    assert '<p slot="empty" class="message">{empty}</p>' in markup
    assert '<p slot="error" class="message" role="alert">These figures could' in markup


def test_a_bar_lists_numbers_have_titles_for_the_eye_and_words_for_a_screen_reader():
    markup = " ".join(_markup(COMPONENTS / "BarList.svelte").split())
    # The titles are over the rows, only when there are rows, and hidden from a screen reader,
    # which hears the words after each number.
    drawn = markup.split("let:loaded>", 1)[1].split('slot="empty"', 1)[0]
    assert (
        '<div class="titles row" aria-hidden="true"> <span></span> '
        '<span class="plays">Plays</span> <span class="share">Share</span> </div> <ul>'
    ) in drawn
    assert (
        "<span class=\"plays\"> {fmt(row.plays, 'num0')} "
        '<span class="sr-only">{#if row.plays === 1}play{:else}plays{/if}</span> </span>'
    ) in drawn
    assert (
        "<span class=\"share\"> {fmt(row.share, 'pct1')} "
        '<span class="sr-only">of the plays</span> </span>'
    ) in drawn


def test_a_months_row_has_no_rank_and_a_month_with_nothing_is_muted_and_in_line():
    file = COMPONENTS / "RankedList.svelte"
    markup = " ".join(_markup(file).split())
    # The month stands over the name in place of the rank.
    assert (
        "<li> {#if !above} <span class=\"rank\">{fmt(row.rank, 'num0')}</span> {/if} "
        '<span class="picture">'
    ) in markup
    assert markup.count('class="rank"') == 1
    assert (
        '<span class="names"> {#if above} <span class="second-line">{row[above]}</span> {/if}'
    ) in markup
    # The cover's place is as wide without a cover, so the words line up with the others'.
    assert _rule(file, ".picture") == "grid-area: cover; flex: none; width: var(--cover);"
    assert 'style="--cover: {size}px"' in markup
    # Its words are in the muted colour and not in a name's weight. The rule comes after the
    # name's, which is as strong, so it is the one that holds.
    assert _rule(file, ".nothing") == "color: #9c9c9c; font-weight: 400;"
    selectors = [selector for _, selector, _ in _styles(file)]
    assert selectors.index(".nothing") > selectors.index(".name")


def test_the_button_that_gives_the_rest_shows_the_keyboards_focus():
    # The stylesheet's ring is on every button of a page, and no list's own style changes it.
    ring = _rule(
        LOOK, "#evidence-main-article a:focus-visible, #evidence-main-article button:focus-visible"
    )
    assert ring == "outline: 2px solid #84b9f3; outline-offset: 2px;"
    assert "#evidence-main-article .more" in [selector for _, selector, _ in _styles(LOOK)]
    for name in ("RankedList", "BarList", "StatusList"):
        assert 'class="more"' in _read(COMPONENTS / f"{name}.svelte")
        styles = _styles(COMPONENTS / f"{name}.svelte")
        assert not [selector for _, selector, body in styles if "outline" in body], name


def test_a_list_can_start_with_some_of_its_rows_and_a_button_that_gives_the_rest():
    markup = " ".join(_markup(COMPONENTS / "RankedList.svelte").split())
    # The button says how many there are, is a real one, and tells a screen reader whether
    # the rest are shown. A list told no number shows every row and has no button.
    assert (
        "{#each loaded.slice(start, start + (perPage ?? "
        "(rows && !open ? rows : loaded.length))) as row (row[key])}"
    ) in markup
    # Only a list with pages moves from the first row.
    assert markup.count("go(") == markup.split("{#if perPage && ")[1].count("go(") == 4
    assert (
        "{#if rows && loaded.length > rows} "
        '<button type="button" class="more" aria-expanded={open} '
        "on:click={() => (open = !open)}> "
        "{open ? `Show the first ${rows}` : `Show all ${fmt(loaded.length, 'num0')}`} "
        "</button> {/if}"
    ) in markup
    text = _read(COMPONENTS / "RankedList.svelte")
    assert "\texport let rows = undefined;\n" in text and "\tlet open = false;\n" in text
    # A row is known by its item unless the list says by what else.
    assert "\texport let key = id;\n" in text
    # The starting places have the same button, over the note the page puts under them.
    bars = " ".join(_markup(COMPONENTS / "BarList.svelte").split())
    assert "{#each loaded.slice(0, rows && !open ? rows : loaded.length) as row (row[key])}" in bars
    assert "{#if rows && loaded.length > rows} <button" in bars
    assert bars.index('class="more"') < bars.index("<slot")


def test_a_list_of_thousands_has_pages_and_says_which_rows_show():
    file = COMPONENTS / "RankedList.svelte"
    text = _read(file)
    markup = " ".join(_markup(file).split())
    assert "{#if perPage && loaded.length > perPage} <div class=\"pages\">" in markup
    # Which rows show is said in words, and to a screen reader when a button is pressed.
    assert (
        '<span class="shown" role="status"> {fmt(start + 1, \'num0\')} to '
        "{fmt(Math.min(start + perPage, loaded.length), 'num0')} of {fmt(loaded.length, 'num0')} "
        "</span>"
    ) in markup
    # Another query, as when a name is typed, starts at the top.
    assert "\t$: asked = data?.originalText;\n\t$: asked, (start = 0);\n" in text
    # What a page puts over the rows is there whatever the query gives.
    assert markup.startswith('<Card {title} {note}> <slot name="before" /> <QueryLoad ')
    # A button that leads nowhere is told by its edge and not by colour alone. Its rule is as
    # strong as the one for a button under the mouse and comes after it, so it is the one that
    # holds.
    nowhere = "#evidence-main-article .more[aria-disabled='true']"
    assert _rule(LOOK, nowhere) == (
        "border-color: #333333; border-style: dashed; color: #9c9c9c; cursor: default;"
    )
    selectors = [selector for _, selector, _ in _styles(LOOK)]
    assert selectors.index(nowhere) > selectors.index("#evidence-main-article .more:hover")


def _pressed(component, count, presses, **props):
    """What a list of `count` rows shows when it opens and after each press of a button.

    Node runs the component's own script, the rows its `{#each}` takes and its buttons'
    handlers, with no Svelte: the `$:` lines, which are for another query, are left out.
    Each step is the first and last row shown, and each button's words with its state.
    """
    text = _read(COMPONENTS / f"{component}.svelte")
    script = re.search(r"<script>(.*?)</script>", text, re.DOTALL)[1]
    script = re.sub(r"^\s*(import|\$:) .*$", "", script, flags=re.MULTILINE)
    script = script.replace("export let", "let")
    markup = " ".join(_markup(COMPONENTS / f"{component}.svelte").split())
    (rows,) = re.findall(r"\{#each (loaded\..*?) as row\b", markup)
    buttons = []
    for state, press, words in re.findall(
        r'<button type="button" class="more" aria-\w+=\{(.*?)\} on:click=\{(\(\) => .*?)\}\s?>'
        r" ?(.*?) ?</button",
        markup,
    ):
        words = words[1:-1] if words.startswith("{") else json.dumps(words)
        buttons.append(f"{{ words: {words}, state: {state}, press: {press} }}")
    # Every button is one of these, so none is `disabled`, which would lose the focus.
    assert len(buttons) == markup.count("<button")
    given = "".join(f"{name} = {json.dumps(value)};" for name, value in props.items())
    program = f"""
        const fmt = (value) => String(value);
        const loaded = Array.from({{ length: {count} }}, (_, index) => index + 1);
        {script}
        {given}
        const look = () => {{
            const shown = {rows};
            const buttons = [{", ".join(buttons)}];
            return {{ shown: [shown[0], shown.at(-1)], buttons }};
        }};
        const steps = [look()];
        for (const words of {json.dumps(presses)}) {{
            steps.at(-1).buttons.find((button) => button.words === words).press();
            steps.push(look());
        }}
        console.log(JSON.stringify(steps));
    """
    done = subprocess.run(
        ["node", "--input-type=module", "-e", program], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    return [
        (step["shown"], {button["words"]: button["state"] for button in step["buttons"]})
        for step in json.loads(done.stdout)
    ]


@needs_only_node
def test_a_list_opens_closed_and_its_button_gives_the_rest_and_takes_it_back():
    for component in ("RankedList", "BarList", "StatusList"):
        steps = _pressed(component, 23, ["Show all 23", "Show the first 8"], rows=8)
        shown = [(rows, list(buttons.items())[0]) for rows, buttons in steps]
        assert shown == [
            ([1, 8], ("Show all 23", False)),
            ([1, 23], ("Show the first 8", True)),
            ([1, 8], ("Show all 23", False)),
        ], component
        # A list told no number opens with every row.
        assert _pressed(component, 23, [])[0][0] == [1, 23], component


@needs_only_node
def test_a_list_with_pages_opens_on_the_first_and_its_buttons_stop_at_the_ends():
    presses = [
        "First", "Previous", "Next", "Previous", "Next", "Next", "Next", "Last", "Previous",
        "Last", "First",
    ]
    steps = _pressed("RankedList", 120, presses, perPage=50)
    one, two, three = [1, 50], [51, 100], [101, 120]
    assert [rows for rows, _ in steps] == [
        one, one, one, two, one, two, three, three, three, two, three, one,
    ]
    # The two that lead back say they are off on the first page, and the two that lead on
    # say so on the last. Pressed there, they stay where they are and move nothing.
    for rows, buttons in steps:
        states = [buttons[words] for words in ("First", "Previous", "Next", "Last")]
        assert states == [rows == one, rows == one, rows == three, rows == three]
    # A list that ends with a full page has no empty one after it.
    steps = _pressed("RankedList", 100, ["Last", "Next"], perPage=50)
    assert [rows for rows, _ in steps] == [one, two, two]
    assert (steps[0][1]["Next"], steps[1][1]["Next"], steps[1][1]["Last"]) == (False, True, True)


def test_a_lists_trend_is_evidences_own_small_line_and_shows_no_date():
    markup = " ".join(_markup(COMPONENTS / "RankedList.svelte").split())
    # Still, so it has no tooltip: that would show the made-up days its parts are put on.
    assert (
        "<Sparkline data={[...row[trend]]} dateCol=\"part\" valueCol=\"plays\" width={90} "
        "height={19} interactive={false} />"
    ) in markup
    assert markup.count("<Sparkline") == 1


@needs_only_node
def test_a_status_is_an_icon_and_its_words_and_each_mark_has_a_shape_of_its_own():
    file = COMPONENTS / "Status.svelte"
    text, markup = _read(file), " ".join(_markup(file).split())
    # The marks a query writes, each its own kind.
    kinds = dict(re.findall(r"^\t\t'(.)': '(\w+)',?$", text, re.MULTILINE))
    assert kinds == {
        "✓": "good",
        "✗": "bad",
        "⚠": "warning",
        "▲": "short",
        "–": "none",
        "ℹ": "information",
    }
    # The Data health page writes no other mark in front of a word, and uses each.
    page = _read(PAGES / "data-health.md").split("{#if", 1)[0]
    used = set(re.findall(r"'([^a-zA-Z0-9\s'%,.;:()_-]) ", page))
    assert used == set(kinds)
    # Each is drawn in a shape of its own, so none is told by its colour alone, and the
    # words stand beside it. The drawing says nothing the words don't, so it is hidden.
    drawn = re.findall(r"\{(?:#|:else )if kind === '(\w+)'\} (.*?)(?= \{(?::else|/if))", markup)
    assert sorted(kind for kind, _ in drawn) == sorted(kinds.values())
    assert len({shape for _, shape in drawn}) == len(kinds)
    # Every kind has one, and no style takes it away or leaves it no size.
    assert (
        '<span class="status"> {#if kind} '
        '<svg class="icon {kind}" viewBox="0 0 16 16" aria-hidden="true"> {#if kind === '
    ) in markup
    assert markup.count("<svg") == 1
    assert "{/if} </svg> {/if} <span>{words}</span> </span>" in markup
    assert _rule(file, ".icon") == (
        "flex: none; width: 1em; height: 1lh; fill: none; stroke: currentColor; "
        "stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round;"
    )
    for _, selector, body in _styles(file) + _styles(LOOK):
        if re.search(r"\bsvg\b|\.(icon|status)\b", selector):
            assert not re.search(r"display: none|visibility|opacity|clip", body), selector
    # A long name with no space breaks, where it would push a phone's page sideways.
    assert _rule(file, ".status").endswith("min-width: 0; overflow-wrap: anywhere;")
    # The words a mark leaves, and the kind it is, as the component's own code has them. Only a
    # tile, which always has an icon, gives the dash to words with no mark.
    script = re.search(r"<script>(.*?)</script>", text, re.DOTALL)[1]
    script = re.sub(r"^\s*import .*$", "", script, flags=re.MULTILINE)
    script = script.replace("export let", "let").replace("$: ", "let ")
    for given, always, wanted in (
        ("✓ Passed", False, ["good", "Passed"]),
        ("✗ Late", False, ["bad", "Late"]),
        ("– Skipped", True, ["none", "Skipped"]),
        ("Nothing to judge", True, ["none", "Nothing to judge"]),
        ("some_test_name", False, ["", "some_test_name"]),
        (None, False, ["", ""]),
    ):
        said = script.replace("let text = '';", f"let text = {json.dumps(given)};")
        said = said.replace("let always = false;", f"let always = {json.dumps(always)};")
        done = subprocess.run(
            ["node", "-e", said + "console.log(JSON.stringify([kind, words]))"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, done.stderr
        assert json.loads(done.stdout) == wanted, given
    # A drawing of our own, in the page: no file, no letters, and no name as markup.
    for fetched in ("<img", "href=", "url(", "{@html", "<text"):
        assert fetched not in text, fetched
    # Each kind has a colour, which stands out from a card and a tile as text has to.
    for kind in kinds.values():
        (colour,) = re.findall(r"^color: (#\w{6});$", _rule(file, f".{kind}"))
        assert _contrast(colour, "#191919") >= 4.5, kind
    # A query that failed says so, and never nothing.
    assert '<span slot="error" role="alert">This could not be read.</span>' in markup


def test_a_tile_has_its_title_its_mark_its_figure_its_word_and_one_muted_line():
    markup = " ".join(_markup(COMPONENTS / "StatusTile.svelte").split())
    # In a card like every figure's, with the same three parts as Evidence's BigValue, so the
    # stylesheet's rules for a row of figures reach it.
    assert markup.startswith("<Card> <QueryLoad {data} height={80} let:loaded>")
    assert "<div> <p>{title}</p> <div class=\"figure\">" in markup
    # With a word of its own the mark is there, and else it is the figure's.
    assert "{@const figure = written(loaded[0]?.[value])}" in markup
    assert (
        "{#if state} <span>{figure}</span> "
        '<span class="tag"><Status text={loaded[0]?.[state]} always /></span> '
        "{:else} <Status text={figure} always /> {/if}"
    ) in markup
    # A time that is missing leaves the line empty, and never reads "null".
    assert "<p>{loaded[0]?.[note] ?? ''}</p>" in markup
    # The word goes under its figure where a phone has no room beside it.
    figure = _rule(COMPONENTS / "StatusTile.svelte", ".figure")
    assert figure.startswith("display: flex; flex-wrap: wrap;")
    assert '<p slot="error" role="alert">' in markup and "{@html" not in markup
    # One with no mark, as when there is nothing to judge, has the dash: never no icon.
    status = _read(COMPONENTS / "Status.svelte")
    assert "$: kind = KINDS[mark] ?? (always ? 'none' : '');" in status
    # Three in a row on a laptop, two on a tablet and one on a phone, where "No day to judge"
    # needs the width.
    six = "#evidence-main-article .stat-cards.six"
    assert _rule(LOOK, six) == "grid-template-columns: minmax(0, 1fr);"
    for media, columns in (("(min-width: 640px)", 2), ("(min-width: 1024px)", 3)):
        assert _rule(LOOK, six, media) == (
            f"grid-template-columns: repeat({columns}, minmax(0, 1fr));"
        )
    # There the word can stand under its figure, in line with it.
    assert _rule(LOOK, "#evidence-main-article .stat-cards .tag") == "margin-left: 0;"
    assert _read(PAGES / "data-health.md").count('<div class="stat-cards six">') == 1


def test_a_status_list_says_its_figures_in_words_and_when_it_has_none():
    markup = " ".join(_markup(COMPONENTS / "StatusList.svelte").split())
    # What the page puts inside stands over the rows, whatever the query gives.
    assert markup.startswith(
        '<Card {title}> {#if $$slots.default} <div class="over"><slot /></div> {/if} <QueryLoad '
    )
    # A name, a kind and a message are text, and the mark in front of one is its icon.
    assert '<div class="name"><Status text={row[name]} /></div>' in markup
    # The line under it and the status at the end are there when the page names their column,
    # and for a screen reader too.
    assert '{#if detail} <div class="second-line">{row[detail]}</div> {/if} </div>' in markup
    assert '{#if status} <div class="end"><Status text={row[status]} /></div> {/if}' in markup
    assert markup.count("aria-hidden") == 1
    assert "{@html" not in markup
    assert "{label} <b>{written(row[column])}</b>" in markup
    # The count's title is for the eye, over the numbers, and a screen reader hears it after
    # each number.
    assert '<div class="titles" aria-hidden="true">{countTitle}</div>' in markup
    assert (
        "{#if count} <div class=\"end\"> {fmt(row[count], 'num0')} "
        '<span class="sr-only" >{row[count] === 1 ? countOne : countTitle.toLowerCase()}</span >'
    ) in markup
    # The button says how many there are, and a list told no number shows every row.
    assert "{#each loaded.slice(0, rows && !open ? rows : loaded.length) as row}" in markup
    assert (
        '{#if rows && loaded.length > rows} <button type="button" class="more" '
        "aria-expanded={open} on:click={() => (open = !open)}> "
        "{open ? `Show the first ${rows}` : `Show all ${fmt(loaded.length, 'num0')}`} "
        "</button> {/if}"
    ) in markup
    # Nothing to list and a query that failed are told apart.
    assert '<p slot="empty" class="message">{empty}</p>' in markup
    assert '<p slot="error" class="message" role="alert">These rows could not be read.' in markup
