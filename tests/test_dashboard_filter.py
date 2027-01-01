"""The period filter of the Overview, the Charts and the Habits pages (ADR 0039).

The address holds the period. components/period.js reads it and says what a click does, and
the pages' `period` query works the days out. The first part here runs that query, with no
Node, on addresses in every form and in none. It has to be right whatever text reaches it.
The second part runs period.js itself with node, and holds the two to the same answers. The
last part reads the markup.
"""

import json
import re
import subprocess

import pytest
from dashboard_pages import (
    DASHBOARD,
    PAGES,
    PERIOD_ADDRESS,
    QUERY_BLOCK,
    ZONES,
    Play,
    crafted_warehouse,
    load_sources,
    needs_only_node,
    page_queries,
    picked,
    run_page_query,
)

FILTERED = ["index.md", "charts.md", "habits.md"]
COMPONENTS = DASHBOARD / "components"
LAST_DAY = "2026-11-08"
FIRST_DAY = "2024-03-10"


@pytest.fixture(params=ZONES)
def zone(request):
    return request.param


def _site(first_day=FIRST_DAY, last_day=LAST_DAY, plays=(), time_zone="UTC"):
    return load_sources(
        crafted_warehouse(list(plays), last_day, first_day=first_day, time_zone=time_zone)
    )


def _period(con, period, **more):
    (row,) = run_page_query(con, "index.md", "period", picked(period, **more))
    return row


def _days(con, period):
    row = _period(con, period)
    return row["kind"], row["start_day"], row["end_day"]


def _compared(con, period):
    row = _period(con, period)
    return row["previous_start_day"], row["previous_end_day"], row["compared_with"]


# What the query does with an address's text.


def test_each_form_of_the_address_gives_its_own_days(zone):
    con = _site(time_zone=zone)
    assert {
        period: _days(con, period)
        for period in (
            "2025", "2025-06", "2025-01_2025-06", "7d", "30d", "12m", "all",
            "custom&from=2025-11&to=2026-02", "custom&from=&to=2024", "custom&from=&to=",
        )
    } == {
        "2025": ("year", "2025-01-01", "2025-12-31"),
        "2025-06": ("months", "2025-06-01", "2025-06-30"),
        "2025-01_2025-06": ("months", "2025-01-01", "2025-06-30"),
        "7d": ("7d", "2026-11-02", LAST_DAY),
        "30d": ("30d", "2026-10-10", LAST_DAY),
        "12m": ("12m", "2025-11-09", LAST_DAY),
        "all": ("all", FIRST_DAY, LAST_DAY),
        "custom&from=2025-11&to=2026-02": ("custom", "2025-11-01", "2026-02-28"),
        "custom&from=&to=2024": ("custom", FIRST_DAY, "2024-12-31"),
        "custom&from=&to=": ("custom", FIRST_DAY, LAST_DAY),
    }  # fmt: skip


CURRENT = ("months", "2026-11-01", LAST_DAY)
# None of these is a period: each has to give the month of the last day held.
NO_PERIOD = [
    "", "2025-13", "2025-00", "2025-6", "25", "20255", "2025-06-01", "2025-06 ", " 2025",
    "2025-06_2025-01", "2025-06_2025-06", "2025-11_2026-02", "2025-01_2025-13", "2025-01_",
    "2025-01_2025-03_2025-06", "2025_2026", "7D", "7d;", "month", "null", "ALL",
    "2025-06'", "' or 1=1 --", "2025-06\n", "\n2025", "2025-06\0", "\0", "x" * 5000, "%", "_",
    "２０２５", "2025-06' union select 1 --", "${period}", "custom&from=2025-11",
    "custom&from=2025-13&to=", "custom&from=&to=2025-1", "custom&from=2025&to=2024",
    "custom&from=2025-06-10&to=2025-06-09", "custom&from='&to='", "custom&from=2025&to=2026\n",
    "custom&from=2025&to=2025&to=2026", "custom&to=2025&from=2025",
    # Well formed, and no day of it is held.
    "2023", "2027", "2026-12", "2024-02", "2024-01_2024-02", "custom&from=1999&to=1999",
    "custom&from=2027&to=", "custom&from=2026-02-30&to=2026-02-31",
]  # fmt: skip


def test_any_other_text_gives_the_month_of_the_last_day_held():
    con = _site()
    # Python's DuckDB takes a NUL inside a text, and so says what the query makes of one.
    assert {text: _days(con, text) for text in NO_PERIOD} == dict.fromkeys(NO_PERIOD, CURRENT)
    # And it is that month whole, comparison and all.
    explicit = _period(con, "2026-11")
    assert all(_period(con, text) == explicit for text in ("", "2025-13", "2027"))


def test_months_not_held_are_cut_from_a_range_and_its_comparison_follows():
    con = _site()
    # December 2026 is not held: the range is September to November, and stops on the 8th.
    assert _period(con, "2026-09_2026-12") == _period(con, "2026-09_2026-11")
    assert _days(con, "2026-09_2026-12") == ("months", "2026-09-01", LAST_DAY)
    assert _period(con, "2026-11_2026-12") == _period(con, "2026-11")
    assert _days(con, "2024-01_2024-04") == ("months", FIRST_DAY, "2024-04-30")


def test_whole_periods_compare_with_the_month_the_year_or_the_months_before(zone):
    con = _site(time_zone=zone, first_day="2024-01-01")
    assert _compared(con, "2026-03") == ("2026-02-01", "2026-02-28", "February 2026")
    assert _compared(con, "2025-01") == ("2024-12-01", "2024-12-31", "December 2024")
    assert _compared(con, "2025") == ("2024-01-01", "2024-12-31", "2024")
    assert _compared(con, "2026-04_2026-06") == (
        "2026-01-01", "2026-03-31", "January to March 2026",
    )  # fmt: skip
    assert _compared(con, "2025-02_2025-04") == (
        "2024-11-01", "2025-01-31", "November 2024 to January 2025",
    )  # fmt: skip
    # The recent periods and a custom range keep their own rules.
    assert _compared(con, "7d")[2] == "the 7 days before"
    assert _compared(con, "custom&from=2026-10&to=2026-10") == (
        "2026-08-31", "2026-09-30", "the 31 days before",
    )  # fmt: skip
    assert _compared(con, "all") == (None, None, None)


def test_an_unfinished_period_compares_with_as_many_days_of_the_one_before(zone):
    con = _site(time_zone=zone, first_day="2024-01-01")
    assert _compared(con, "2026-11") == ("2026-10-01", "2026-10-08", "1 to 8 Oct 2026")
    # 1 January to 8 November is 312 days in both years.
    assert _compared(con, "2026") == ("2025-01-01", "2025-11-08", "1 Jan to 8 Nov 2025")
    # 1 September to 8 November is 69 days, from 1 June.
    assert _compared(con, "2026-09_2026-11") == ("2026-06-01", "2026-08-08", "1 Jun to 8 Aug 2026")


@pytest.mark.parametrize(
    ("last_day", "period", "before"),
    [
        # The 1st of a month: one day against one day.
        ("2026-11-01", "", ("2026-10-01", "2026-10-01", "1 Oct 2026")),
        # The month's own last day: it is over, so the whole month before.
        ("2026-04-30", "", ("2026-03-01", "2026-03-31", "March 2026")),
        ("2026-03-31", "", ("2026-02-01", "2026-02-28", "February 2026")),
        ("2026-12-31", "2026", ("2025-01-01", "2025-12-31", "2025")),
        # 30 days of March against a February of 28: it stops at February's end.
        ("2026-03-30", "", ("2026-02-01", "2026-02-28", "1 to 28 Feb 2026")),
        # 29 February ends its month. The year so far is 60 days: 1 March the year before.
        ("2024-02-29", "", ("2024-01-01", "2024-01-31", "January 2024")),
        ("2024-02-29", "2024", ("2023-01-01", "2023-03-01", "1 Jan to 1 Mar 2023")),
        # A day in January: the month is set against December, the year against January.
        ("2026-01-05", "", ("2025-12-01", "2025-12-05", "1 to 5 Dec 2025")),
        ("2026-01-05", "2026", ("2025-01-01", "2025-01-05", "1 to 5 Jan 2025")),
        # An unfinished range across New Year.
        ("2026-02-10", "2026-01_2026-02", ("2025-11-01", "2025-12-11", "1 Nov to 11 Dec 2025")),
        # One set against days that cross New Year themselves: both years are said.
        (
            "2026-04-20",
            "2026-02_2026-04",
            ("2025-11-01", "2026-01-18", "1 Nov 2025 to 18 Jan 2026"),
        ),
        # A whole leap year against 365 days, and a year less one day of it: it stops too.
        ("2024-12-30", "2024", ("2023-01-01", "2023-12-31", "1 Jan to 31 Dec 2023")),
    ],
)
def test_the_last_day_held_decides_what_an_unfinished_period_compares_with(
    last_day, period, before
):
    con = _site(first_day="2022-01-01", last_day=last_day)
    assert _compared(con, period) == before
    assert _period(con, period)["end_day"] == last_day


def test_data_that_starts_mid_year_has_no_comparison_until_a_whole_period_is_held():
    # From 10 March 2024.
    con = _site()
    for first in ("2024", "2024-03", "2024-04", "2024-03_2024-05", "2024-04_2024-05", "2025"):
        row = _period(con, first)
        assert (row["has_comparison"], row["compared_with"]) == (False, None), first
        assert (row["previous_start_day"], row["previous_end_day"]) == (None, None), first
    assert _period(con, "2024-05")["compared_with"] == "April 2024"
    assert _period(con, "2024-06_2024-07")["compared_with"] == "April to May 2024"
    # An unfinished month needs only the days it is set against, and every one of them.
    for first_day, held in (("2026-10-01", True), ("2026-10-02", False)):
        assert _period(_site(first_day=first_day), "")["has_comparison"] is held


def test_the_comparison_counts_only_the_days_it_names():
    plays = [Play("2026-10-08")] * 2 + [Play("2026-10-09")] * 7 + [Play("2026-11-08")] * 3
    con = _site(plays=plays)
    (totals,) = run_page_query(con, "index.md", "totals", picked(""))
    assert (totals["plays"], totals["plays_change"]) == (3, "▲ 50% vs 1 to 8 Oct 2026")


def test_up_to_92_days_draw_by_day_and_longer_by_month():
    con = _site()
    grains = {
        "2026-07_2026-09": (92, "day"),
        "custom&from=2026-07-01&to=2026-10-01": (93, "month"),
        "2026-02_2026-05": (120, "month"),
        "7d": (7, "day"),
        "12m": (365, "month"),
        "": (8, "day"),
    }
    for period, wanted in grains.items():
        row = _period(con, period)
        assert (row["days"], row["grain"]) == wanted, period
        drawn = run_page_query(con, "index.md", "number_one_over_time", picked(period))
        length = 10 if wanted[1] == "day" else 7
        assert {len(point["bucket"]) for point in drawn} == {length}, period
    for period, bars in {"2026-07_2026-09": 92, "2026-02_2026-05": 4}.items():
        drawn = run_page_query(con, "index.md", "number_one_over_time", picked(period))
        assert len(drawn) == bars, period


def test_the_same_period_gives_the_same_plays_on_the_three_pages():
    plays = [Play("2026-09-03", "a"), Play("2026-10-31", "b"), Play("2026-11-01", "b")]
    plays += [Play("2026-11-08", "a", counted=False, skipped=True)]
    con = _site(plays=plays)
    for period, wanted in {"": 1, "2026": 3, "2026-09_2026-10": 2, "all": 3, "30d": 2}.items():
        inputs = picked(period)
        (totals,) = run_page_query(con, "index.md", "totals", inputs)
        songs = run_page_query(con, "charts.md", "top", inputs)
        clock = run_page_query(con, "habits.md", "listening_clock", inputs)
        assert totals["plays"] == wanted, period
        assert sum(row["plays"] for row in songs) == wanted, period
        assert sum(row["plays"] for row in clock) == wanted, period


# period.js itself: the clicks and the address.

HELD = [
    {"month": f"{year}-{month:02d}", "first_day": f"{year}-{month:02d}-01",
     "last_day": f"{year}-{month:02d}-28"}
    for year, months in ((2024, range(3, 13)), (2025, range(1, 13)), (2026, range(1, 12)))
    for month in months
]  # fmt: skip


def _node(script, **given):
    """What a script that has period.js as `p` and `given` as `g` returns."""
    module = (COMPONENTS / "period.js").as_uri()
    code = (
        f"import * as p from {json.dumps(module)};\n"
        "import { readFileSync } from 'node:fs';\n"
        "const g = JSON.parse(readFileSync(0, 'utf8'));\n"
        "const read = (text) => p.readAddress(new URLSearchParams(text));\n"
        f"console.log(JSON.stringify((() => {{ {script} }})()));\n"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", code],
        input=json.dumps({"held": HELD, **given}),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _clicks(start, *clicks):
    """The address after these clicks, from an address: "Jun" is a month, "2025" a year."""
    return _node(
        """
        let choice = p.resolve(read('period=' + g.start), g.held);
        for (const click of g.clicks) {
            const month = p.MONTH_NAMES.find(({ label }) => label === click);
            choice = month
                ? p.clickMonth(choice, `${p.yearOf(choice)}-${month.number}`, g.held)
                : p.clickYear(choice, click, g.held);
        }
        return p.stampOf(choice).replace('period=', '');
        """,
        start=start,
        clicks=clicks,
    )


@needs_only_node
@pytest.mark.parametrize(
    ("start", "clicks", "ends"),
    [
        # From a whole year, a month. A second month makes the range, either way round, and
        # a third click starts again, on a month in the range too.
        ("2025", ["Jun"], "2025-06"),
        ("2025", ["Mar", "Jun"], "2025-03_2025-06"),
        ("2025", ["Jun", "Mar"], "2025-03_2025-06"),
        ("2025", ["Mar", "Jun", "Apr"], "2025-04"),
        ("2025", ["Mar", "Jun", "Mar"], "2025-03"),
        ("2025", ["Mar", "Jun", "Apr", "May"], "2025-04_2025-05"),
        # The same month changes nothing.
        ("2025", ["Jun", "Jun"], "2025-06"),
        # The page opens on the current month, which is a month like any.
        ("", ["Sep"], "2026-09_2026-11"),
        # Another year keeps the months, cuts those it doesn't hold, and is whole when none
        # is left. The same year changes nothing.
        ("2026-06", ["2025"], "2025-06"),
        ("2026-01_2026-06", ["2025"], "2025-01_2025-06"),
        ("2025-01_2025-06", ["2024"], "2024-03_2024-06"),
        ("2025-01_2025-03", ["2024"], "2024-03"),
        ("2025-10_2025-12", ["2026"], "2026-10_2026-11"),
        ("2025-12", ["2026"], "2026"),
        ("2025-01_2025-02", ["2024"], "2024"),
        ("2025-06", ["2025"], "2025-06"),
        ("2025", ["2024"], "2024"),
        # From anything that is no year, a year is the whole year.
        ("all", ["2025"], "2025"),
        ("30d", ["2025"], "2025"),
        ("custom&from=2025-01&to=2025-03", ["2024"], "2024"),
        # A month not held can't be picked.
        ("2026", ["Dec"], "2026"),
        ("2024-05", ["Jan"], "2024-05"),
    ],
)
def test_what_a_click_picks(start, clicks, ends):
    assert _clicks(start, *clicks) == ends


@needs_only_node
def test_only_an_exact_form_comes_out_of_an_address():
    forms = ["2025", "2025-06", "2025-01_2025-06", "7d", "30d", "12m", "all"]
    forms += ["custom&from=2025-11&to=2026-02", "custom&from=&to=2025-06-09", "custom&from=&to="]
    stamps = _node(
        """
        const page = (search, state = {}) => ({ url: new URL('http://x/' + search), state });
        const encoded = (text) => page('?period=' + encodeURIComponent(text));
        const custom = (from, to) =>
            page('?' + new URLSearchParams({ period: 'custom', from, to }));
        return {
            forms: g.forms.map((form) => p.stampAt(page('?period=' + form))),
            bad: g.bad.map((text) => p.stampAt(encoded(text))),
            boxes: g.boxes.map((text) => p.stampAt(custom(text, '')) + p.stampAt(custom('', text))),
            reversed: p.stampAt(custom('2026-03', '2026-02')),
            inside: p.stampAt(custom('2026-03-10', '2026-03')),
            none: p.stampAt(page('')),
            half: p.stampAt(page('?period=custom')),
            state: p.stampAt(page('?period=2025', { period: 'period=2024' })),
            badState: p.stampAt(page('?period=2025', { period: "period='" })),
        };
        """,
        forms=forms,
        bad=[text for text in NO_PERIOD if text[:4] not in ("2023", "2027")
             and text not in ("2026-12", "2024-02", "2024-01_2024-02")],
        boxes=["'", "2025-13", "2025-6", "2025\n", "\0", "x" * 5000, "2025-01-32", "~"],
    )  # fmt: skip
    assert stamps["forms"] == [f"period={form}" for form in forms]
    assert set(stamps["bad"]) == {""}
    assert set(stamps["boxes"]) == {""}
    assert (stamps["reversed"], stamps["none"]) == ("", "")
    assert stamps["inside"] == "period=custom&from=2026-03-10&to=2026-03"
    # A box left out is an empty box.
    assert stamps["half"] == "period=custom&from=&to="
    # A click's own text comes before the address the page was opened by, and is checked too.
    assert (stamps["state"], stamps["badState"]) == ("period=2024", "")


@needs_only_node
def test_the_buttons_and_the_query_agree_on_what_an_address_picks():
    # The filter marks its buttons by period.js and the figures follow the query. Each reads
    # the address for itself, so every address has to mean one thing to both.
    con = _site()
    months = run_page_query(con, "index.md", "months")
    addresses = [f"period={text}" for text in NO_PERIOD if "\0" not in text and "\n" not in text]
    # The query reads the ends in period.js's own order, both of them there.
    addresses = [a for a in addresses if "custom" not in a or re.search("from=[^&]*&to=[^&]*$", a)]
    addresses += [
        f"period={year}-{a:02d}_{year}-{b:02d}"
        for year in (2024, 2026) for a in range(1, 13) for b in range(a + 1, 13)
    ]  # fmt: skip
    addresses += [f"period={y}-{m:02d}" for y in range(2023, 2028) for m in range(1, 13)]
    addresses += [f"period={text}" for text in ("2024", "2026", "7d", "30d", "12m", "all")]
    ends = ["", "2023", "2024", "2024-03", "2024-03-09", "2026-02-30", "2026-02-31", "2026-11-08"]
    addresses += [f"period=custom&from={a}&to={b}" for a in ends for b in ends]
    held = [
        {"month": m["year_month"], "first_day": m["first_day"], "last_day": m["last_day"]}
        for m in reversed(months)
    ]
    choices = _node(
        "return g.addresses.map((a) => p.resolve(read(a), g.held));",
        addresses=[a.replace("%", "%25") for a in addresses],
        held=held,
    )
    for address, choice in zip(addresses, choices, strict=True):
        row = _period(con, address.removeprefix("period="))
        assert row["kind"] == choice["kind"], address
        if choice["kind"] == "months":
            assert (row["start_day"][:7], row["end_day"][:7]) == (
                choice["first"],
                choice["last"],
            ), address
        if choice["kind"] == "year":
            assert row["start_day"][:4] == row["end_day"][:4] == choice["year"], address


@needs_only_node
def test_a_typed_range_that_cannot_be_shown_says_why():
    assert _node(
        "return g.ranges.map(([from, to]) => p.customProblem(from, to, g.held));",
        ranges=[["2025", ""], ["2025-6", ""], ["", "'"], ["2026", "2025"], ["2027", ""]],
    ) == [
        "",
        '"2025-6" is not a day, a month or a year.',
        '"\'" is not a day, a month or a year.',
        "The first day is after the last.",
        "The data holds no day in that range.",
    ]


@needs_only_node
def test_the_years_offered_are_the_ones_held_newest_first():
    assert _node("return p.yearsOf(g.held);") == ["2026", "2025", "2024"]
    assert _node("return p.RECENT;") == [
        {"kind": "7d", "label": "Last 7 days"},
        {"kind": "30d", "label": "Last 30 days"},
        {"kind": "12m", "label": "Last 12 months"},
    ]


@needs_only_node
def test_the_visits_last_period_is_checked_when_it_is_read_back():
    assert _node(
        """
        const store = (kept) => ({ kept, getItem() { return this.kept; },
            setItem(name, text) { this.kept = text; } });
        const refuses = () => { throw new Error('no storage'); };
        const one = store(null);
        const first = p.recall(() => one);
        p.remember('period=2025-06', () => one);
        p.remember('period=2025', refuses);
        return [first, p.recall(() => one), p.recall(() => store("period=2025' or 1")),
            p.recall(() => store('period=all#x')), p.recall(refuses)];
        """
    ) == ["", "period=2025-06", "", "", ""]


# What the three pages' text holds.


def _markup(page):
    return QUERY_BLOCK.sub("", (PAGES / page).read_text(encoding="utf-8"))


def _reads_the_period(queries, name):
    return name == "period" or any(
        _reads_the_period(queries, other) for other in re.findall(r"\$\{(\w+)\}", queries[name])
    )


def test_the_three_pages_hold_the_same_filter_and_no_other_picker():
    copies = {
        name: {page_queries(page)[name] for page in FILTERED}
        for name in ("months", "asked", "period")
    }
    assert {name: len(texts) for name, texts in copies.items()} == dict.fromkeys(copies, 1)
    for page in FILTERED:
        text = (PAGES / page).read_text(encoding="utf-8")
        assert text.count("<PeriodFilter {months} {period} />\n") == 1, page
        assert text.count("import ") == text.count("import { stampAt } from '$lib/period.js';") == 1
        # The address is read in one place, by the one function that lets a period through.
        assert text.count(PERIOD_ADDRESS) == text.count("$page") == 1, page
        assert set(re.findall(r"\binputs\.(\w+)", text)) <= {"tab"}, page
        for gone in ("Dropdown", "TextInput", "name=period", "Group by", "name=grain"):
            assert gone not in text, (page, gone)
    for page in ("artist.md", "song.md", "playlist.md", "data-health.md"):
        assert "PeriodFilter" not in (PAGES / page).read_text(encoding="utf-8"), page


@pytest.mark.parametrize("page", FILTERED)
def test_every_figure_of_the_period_is_held_until_all_of_them_have_answered(page):
    # A figure drawn outside, or from a query left off the list, would change on its own and
    # stand for a moment beside another period's figures.
    queries, markup = page_queries(page), _markup(page)
    ((names, lets, inside),) = re.findall(
        r"^<Settled queries=\{\{([\w, ]+)\}\}(?: tab=\{inputs\.tab\})?((?: let:\w+)+)>\n"
        r"(.*?)^</Settled>\n",
        markup,
        re.MULTILINE | re.DOTALL,
    )
    held = names.split(", ")
    assert re.findall(r"let:(\w+)", lets) == held
    follows = {name for name in queries if _reads_the_period(queries, name)}
    drawn = {name for name in follows if re.search(rf"\b{name}\b", inside)}
    # The Charts page's number ones don't read the period, and are held for the tab's sake:
    # their rows would change before the sentence over them.
    assert set(held) == drawn | ({"number_ones"} if page == "charts.md" else set())
    if page == "charts.md":
        assert "number_ones" not in follows and " as stamp" not in _whole(queries, "number_ones")
    outside = markup.replace(inside, "").replace("<PeriodFilter {months} {period} />", "")
    outside = re.sub(r"<Settled [^>]*>", "", outside)
    assert [name for name in follows if re.search(rf"[{{=]{name}\b", outside)] == []
    # The line that names the period is one of them.
    assert "Showing **<Value data={period} column=range_label />**" in inside


def _whole(queries, name):
    """A query's text with the queries it reads written inside it, as Evidence sends it."""
    return re.sub(r"\$\{(\w+)\}", lambda inner: _whole(queries, inner[1]), queries[name])


def test_every_query_of_a_tab_says_which_tab_its_rows_are_of():
    # Settled looks for this text in each query it holds, with the queries it reads inside it.
    queries = page_queries("charts.md")

    def whole(name):
        return _whole(queries, name)

    page = _markup("charts.md")
    held = re.search(r"<Settled queries=\{\{([\w, ]+)\}\} tab=\{inputs\.tab\} let:", page)[1]
    reads_the_tab = [name for name in held.split(", ") if "${inputs.tab}" in whole(name)]
    assert reads_the_tab == ["top", "notes", "top_over_time", "number_ones"]
    for name in reads_the_tab:
        assert "'${inputs.tab}' as tab," in whole(name), name
    # A query whose rows come through another holds that one's mark as well.
    for source in ("item_plays", "items", "notes"):
        assert "'${inputs.tab}' as tab," in queries[source], source


def test_the_filter_and_the_holding_component_keep_the_rules_the_browser_check_proved():
    filters = (COMPONENTS / "PeriodFilter.svelte").read_text(encoding="utf-8")
    # Real buttons, each saying whether it is picked, and a month not held is disabled.
    buttons = re.findall(r"<button\b(.*?)on:click", filters, re.DOTALL)
    assert len(buttons) == 6
    assert all('type="button"' in one and "aria-pressed={" in one for one in buttons)
    assert "disabled={!heldMonths.has(`${year}-${number}`)}" in filters
    assert ">Click another month to make a range</p>" in filters
    assert "class:unseen={!isOneMonth(choice)}" in filters
    # Which rule each button follows, and when it says it is picked.
    for one, picked_when, click in (
        ("All time", "choice?.kind === 'all'", "pick({ kind: 'all' })"),
        ("{one}", "year === one", "pick(clickYear(choice, one, held))"),
        ("Whole year", "choice.kind === 'year'", "pick({ kind: 'year', year })"),
        (
            "{label}",
            "isPicked(`${year}-${number}`, choice)",
            "pick(clickMonth(choice, `${year}-${number}`, held))",
        ),
        ("{label}", "choice?.kind === kind", "pick({ kind })"),
    ):
        assert re.search(
            rf"<button\s+type=\"button\"\s+aria-pressed=\{{{re.escape(picked_when)}\}}\s+"
            rf"(?:disabled=\{{[^\n]+\}}\s+)?on:click=\{{\(\) => {re.escape(click)}\}}>"
            rf"{re.escape(one)}</button\s*>",
            filters,
        ), one
    assert "aria-pressed={choice?.kind === 'custom'} on:click={startCustom}" in filters
    assert "month >= picked.first && month <= picked.last;" in filters
    # The years held, newest first, and the months in the order period.js takes them.
    assert "{#each yearsOf(held) as one (one)}" in filters
    assert ".sort((a, b) => (a.month < b.month ? -1 : 1));" in filters
    # A range that can't be shown is not picked, and Custom waits for a recent period's days.
    assert "if (!problem) pick({ kind: 'custom', from, to });" in filters
    assert "if (period[0]?.kind !== choice.kind) return;" in filters
    # Picked shows by a bar under the word too, and the hint goes with a second month. On a
    # phone a row scrolls inside itself.
    for rule in (
        r"button\[aria-pressed='true'\]::after \{\n\t\tcontent: '';",
        r"\.unseen \{\n\t\tvisibility: hidden;",
        r"\.row \{[^}]*\n\t\toverflow-x: auto;",
    ):
        assert re.search(rf"\n\t{rule}", filters), rule
    # A click replaces the entry, and is no move to another page: Evidence takes the page
    # away during a move, and with it the keyboard's focus.
    assert "replaceState(`?${period}`, { period })" in filters
    for path in COMPONENTS.glob("*.*"):
        text = path.read_text(encoding="utf-8")
        assert "goto(" not in text and "new Date" not in text and "Date.now" not in text, path
        # Nothing reads an address but the file with the period's patterns, and the one that
        # reads a detail page's item.
        assert ("searchParams" in text) == (path.name in ("period.js", "item.js")), path
    # The last list of months stays while its query runs again.
    assert "if (months?.length > 0) {\n\t\theld = months" in filters
    settled = (COMPONENTS / "Settled.svelte").read_text(encoding="utf-8")
    assert "$: if (answered) {\n\t\tshown = queries;\n\t\topen = true;\n\t}" in settled
    # A query has answered when it is of this address and all its rows are there, or it failed.
    # Until all of them have, the page stays on the last figures, or shut when it has none.
    for line in (
        "const isOf = (text, asked) => text.includes(asked) || !/'[^']*' as stamp\\b/.test(text);",
        "Boolean(query?.originalText) &&\n",
        "isOf(query.originalText, asked) &&\n",
        "\t\tBoolean(query.error || (query.dataLoaded && query.lengthLoaded));",
        "[...query.originalText.matchAll(/'([^']*)' as tab\\b/g)]"
        ".every(([, one]) => one === tab) &&",
        "$: answered =\n\t\tmounted && Object.values(queries)"
        ".every((query) => hasAnswered(query, asked, `${tab}`));",
        "let open = false;",
        'class:closed={!open} class:waiting={!answered} aria-busy={!answered}>',
        "<slot {...shown} />",
        ".closed {\n\t\tdisplay: none;\n\t}",
    ):
        assert settled.count(line) == 1, line
    # The text it looks for is the one the pages' queries hold: a period's, unless the page
    # says how else its address is read.
    assert "as stamp`" in settled
    assert "\timport { stampAt as periodAt } from '$lib/period.js';\n" in settled
    assert "\texport let stampAt = periodAt;\n" in settled
    for page in FILTERED:
        assert page_queries(page)["asked"].endswith(f"select '{PERIOD_ADDRESS}' as stamp")


def test_the_header_carries_the_period_between_the_pages_that_have_one():
    header = (COMPONENTS / "Header.svelte").read_text(encoding="utf-8")
    assert "const WITH_A_PERIOD = ['/', '/charts/', '/habits/'];" in header
    assert "$: stamp = !mounted ? '' : hasPeriod ? stampAt($page) : recall();" in header
    assert "$: if (mounted && hasPeriod) remember(stamp);" in header
    assert "<a href={withPeriod(href, stamp)}" in header
    assert "<a class=\"home\" href={withPeriod('/', stamp)}>" in header
    assert "carried && WITH_A_PERIOD.includes(href) ? `${href}?${carried}` : href;" in header
    # The one other link to a page with a period, on a detail page with nothing to show.
    back = (COMPONENTS / "BackToCharts.svelte").read_text(encoding="utf-8")
    assert "onMount(() => (stamp = recall()));" in back
    assert "<a href={stamp ? `/charts/?${stamp}` : '/charts/'}>Back to Charts</a>" in back
    plain = re.compile(r"""\]\(/(?:charts/|habits/)?\)|href=["']/(?:charts/|habits/)?["']""")
    for page in PAGES.glob("*.md"):
        assert not plain.search(page.read_text(encoding="utf-8")), page
