"""The dashboard's look: the frame round every page, the theme, and the covers.

The frame is `pages/+layout.svelte` and what it draws from `components/`. Most tests here
read those files as text or run `covers.sql` with Python's DuckDB, so they need no Node.
What only a built page shows is checked by the strict builds of the other dashboard tests,
through `frame_problems` in tests/dashboard_pages.py.
"""

import hashlib
import html
import re
import urllib.parse

import pytest
from dashboard_pages import (
    DASHBOARD,
    PAGES,
    ZONES,
    Play,
    crafted_warehouse,
    load_sources,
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
# Gus is credited second, and Hal's only play was a skip.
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
    },
    # The tie goes to the name that sorts first, which is not the ID that does.
    "album_names": {"album-1": "Zeta", "album-2": "Beta"},
    "album_artists": {"compilation": ["various"]},
    "covers": {
        "no-image": None,
        "empty-image": "",
        "mine": "https://covers.example/mine.jpg?a=1&b=(2)",
        "blank": "",
    },
}


@pytest.mark.parametrize("zone", ZONES[:1])
def test_each_items_cover_is_the_one_the_charts_page_picks(zone):
    con = load_sources(crafted_warehouse(COVER_PLAYS, LAST_DAY, time_zone=zone, **COVER_CATALOGUE))
    covers = _covers(con)

    compared = {}
    for tab, kind in KINDS.items():
        for row in run_page_query(con, "charts.md", "items", picked(tab=tab)):
            link_kind, link_id, image = covers[(kind, row["item_id"])]
            compared[(kind, row["item_id"])] = link_id
            drawn = html.unescape(row["cover"])
            if image is None:
                assert drawn.startswith("<span"), row["item_id"]
                continue
            (page_link,) = re.findall(r'href="https://open\.spotify\.com/([^"]*)"', drawn)
            (page_image,) = re.findall(r"url\('([^']*)'\)", drawn)
            assert page_link == f"{link_kind}/{link_id}", row["item_id"]
            assert urllib.parse.unquote(page_image) == image, row["item_id"]

    # And by hand, so the two can't be wrong together.
    assert compared[("artist", "ada")] == "own"
    assert compared[("artist", "bob")] == "compilation"
    assert compared[("artist", "cat")] == "album-2"
    assert compared[("artist", "dan")] is None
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
    assert counts == {"song": 9, "artist": 9, "album": 7, "playlist": 3}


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


# The frame and the theme.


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
    # One tag, in the head, keeps the site's address out of every cover's request.
    head = _markup(LAYOUT).split("<svelte:head>", 1)[1].split("</svelte:head>", 1)[0]
    assert head.split() == ["<meta", 'name="referrer"', 'content="no-referrer"', "/>"]
    for page in sorted(PAGES.glob("*.md")):
        page_text = _read(page)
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
    text = re.sub(r"/\*.*?\*/", "", _read(COMPONENTS / "look.css"), flags=re.DOTALL)
    rules = {
        " ".join(selector.split()): " ".join(body.split())
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text)
    }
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
    # Nothing is fetched from another server: no font, no image, no other stylesheet.
    assert "@import" not in text
    assert "url(" not in text
