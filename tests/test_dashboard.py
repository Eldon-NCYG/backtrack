"""The Evidence project in dashboard/: what it installs, what it reads and what git keeps out.

Every test here reads files, and reads the SQL in them with Python's DuckDB. None needs
Node or the installed packages, so the suite passes on a checkout where
dashboard/node_modules does not exist: CI's `unit-tests` job never installs them. The
Makefile's two targets are tested in tests/test_dashboard_make.py and the CI job in
tests/test_ci_workflow.py.

The dashboard is built on legacy Evidence at exact versions (ADR 0030). The pins below
are what keep it working, so each one is held here.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "dashboard"
SOURCES = DASHBOARD / "sources"
PAGES = DASHBOARD / "pages"

# The three packages and the versions the trial proved together (ADR 0030).
PACKAGES = {
    "@evidence-dev/evidence": "40.1.8",
    "@evidence-dev/core-components": "5.4.2",
    "@evidence-dev/duckdb": "2.0.1",
}
DUCKDB_NODE = "@duckdb/node-api"


def _package() -> dict:
    return json.loads((DASHBOARD / "package.json").read_text(encoding="utf-8"))


def _lock() -> dict:
    return json.loads((DASHBOARD / "package-lock.json").read_text(encoding="utf-8"))


def _tracked(folder: str) -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "--", folder], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return sorted(listed.stdout.splitlines())


def _ignored(path: str) -> bool:
    return subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 0


# What git keeps out. The source step copies the marts' rows into dashboard/.evidence/ and
# the build copies them into dashboard/build/. On the real warehouse those are real plays.


@pytest.mark.parametrize(
    "path",
    [
        # The three folders end in a slash. The rules that ignore them are for folders, and
        # on a fresh clone none of the three exists yet: git can only tell that a path
        # which isn't there is a folder from the slash.
        "dashboard/node_modules/",
        "dashboard/node_modules/@evidence-dev/evidence/package.json",
        "dashboard/.evidence/",
        "dashboard/.evidence/template/static/data/backtrack/freshness/freshness.parquet",
        "dashboard/.evidence/template/.svelte-kit/output/anything",
        "dashboard/build/",
        "dashboard/build/index.html",
        "dashboard/build/data/backtrack/freshness/freshness.parquet",
        # The warehouse, should anything ever copy it in.
        "dashboard/listening.duckdb",
        "dashboard/sources/backtrack/listening.duckdb",
        # Evidence reads a source's secrets from a file of this name, and settings from .env.
        "dashboard/sources/backtrack/connection.options.yaml",
        "dashboard/.env",
    ],
)
def test_git_ignores_what_the_dashboard_installs_writes_and_builds(path):
    assert _ignored(path), path


@pytest.mark.parametrize(
    "path",
    [
        "dashboard/README.md",
        "dashboard/package.json",
        "dashboard/package-lock.json",
        "dashboard/.npmrc",
        "dashboard/evidence.config.yaml",
        "dashboard/sources/backtrack/connection.yaml",
        "dashboard/sources/backtrack/freshness.sql",
        "dashboard/sources/backtrack/days.sql",
        "dashboard/sources/backtrack/plays.sql",
        "dashboard/sources/backtrack/first_plays.sql",
        "dashboard/sources/backtrack/sessions.sql",
        "dashboard/sources/backtrack/playlists.sql",
        "dashboard/sources/backtrack/albums.sql",
        "dashboard/sources/backtrack/monthly_top.sql",
        "dashboard/sources/backtrack/check_totals.sql",
        "dashboard/sources/backtrack/calendar.sql",
        "dashboard/sources/backtrack/covers.sql",
        "dashboard/components/BackToCharts.svelte",
        "dashboard/components/Card.svelte",
        "dashboard/components/Cover.svelte",
        "dashboard/components/Header.svelte",
        "dashboard/components/PeriodFilter.svelte",
        "dashboard/components/RankedList.svelte",
        "dashboard/components/Settled.svelte",
        "dashboard/components/period.js",
        "dashboard/components/look.css",
        "dashboard/pages/+layout.svelte",
        "dashboard/static/spotify-logo.svg",
        "dashboard/pages/index.md",
        "dashboard/pages/charts.md",
        "dashboard/pages/habits.md",
        "dashboard/pages/data-health.md",
        "dashboard/pages/artist.md",
        "dashboard/pages/song.md",
        "dashboard/pages/playlist.md",
        "dashboard/detail_pages_shape.py",
    ],
)
def test_git_keeps_the_dashboards_own_files_and_the_lock_file_is_committed(path):
    # Exit 1 means "not ignored": a .gitignore that took in all of dashboard/ would give 0.
    assert not _ignored(path), path
    assert path in _tracked("dashboard"), path


def _is_an_env_file(name: str) -> bool:
    return name == ".env" or name.startswith(".env.")


@pytest.mark.parametrize(
    ("name", "is_one"),
    [
        (".env", True),
        (".env.local", True),
        (".env.production", True),
        (".environment.md", False),
        ("env.md", False),
        ("index.md", False),
    ],
)
def test_a_file_named_env_under_any_ending_is_an_env_file(name, is_one):
    assert _is_an_env_file(name) is is_one


# The start of a cover's link, as the Charts page's `items` query writes it and as the
# Cover component does: the one address a page gives.
COVER_LINK = "<a href=\"https://open.spotify.com/' || link_kind || '/' || link_id || '\""
COVER_COMPONENT_LINK = 'href="https://open.spotify.com/{linkKind}/{encodeURIComponent(linkId)}"'
# Spotify's logo is its own file, unaltered, and names the format it is written in, as every
# SVG does. Nothing is fetched from that address.
SVG_FORMAT = 'xmlns="http://www.w3.org/2000/svg"'


def test_nothing_the_dashboard_writes_is_tracked_and_no_template_instructions_came_in():
    tracked = _tracked("dashboard")
    assert tracked
    for path in tracked:
        parts = path.split("/")
        for folder in ("node_modules", ".evidence", "build"):
            assert folder not in parts, path
        # No copy of the warehouse or of its rows, under any name.
        assert not path.endswith((".duckdb", ".duckdb.wal", ".parquet", ".arrow", ".csv")), path
        # A template's instructions for an agent are not this project's (ADR 0030).
        assert parts[-1].lower() not in ("agents.md", "claude.md"), path
        # Evidence reads settings from a .env in its folder. None is kept in git, under any
        # ending: .env, .env.local, .env.production.
        assert not _is_an_env_file(parts[-1]), path
        # Nothing links out: no template's links, no private notes. The lock file is left
        # out (it is package URLs), and the README gives one address, this laptop's own.
        # The Charts page writes one more, once: each cover links to its album or playlist
        # on Spotify, as docs/data-sources.md asks of anything that shows a cover. The
        # three detail pages show covers too, and each writes the same link, once, and so
        # does the component that draws the Overview's covers. Any other address in those
        # files still fails here, and so does that link in any other file: the layout, the
        # other components and the CSS are read here like the pages.
        if path not in ("dashboard/package-lock.json", "dashboard/README.md"):
            text = (ROOT / path).read_text(encoding="utf-8")
            assert _addresses(path, text) == [], path


# The files that write a cover's link, by name, and how each writes it: the Charts page and
# the three detail pages in a query, and the Overview's component.
PAGES_WITH_COVERS = (
    "dashboard/pages/charts.md",
    "dashboard/pages/artist.md",
    "dashboard/pages/song.md",
    "dashboard/pages/playlist.md",
)
COVER_COMPONENT = "dashboard/components/Cover.svelte"
THE_ONE_ADDRESS = {
    **{page: COVER_LINK for page in PAGES_WITH_COVERS},
    COVER_COMPONENT: COVER_COMPONENT_LINK,
    "dashboard/static/spotify-logo.svg": SVG_FORMAT,
}


def _addresses(path: str, text: str) -> list[str]:
    """Every address in a tracked dashboard file but the one the file is allowed, once.

    An address with no scheme ("//example.com/x") is one too: a browser fills it in.
    """
    if path in THE_ONE_ADDRESS:
        assert text.count(THE_ONE_ADDRESS[path]) == 1, path
        text = text.replace(THE_ONE_ADDRESS[path], "")
    return re.findall(r"https?://[^\s\"']*|(?<=[\"'(])//\w[^\s\"')]*", text)


def test_only_the_covers_link_gets_past_the_no_address_rule_and_only_on_the_pages_named():
    cover = f"select {COVER_LINK} as cover"
    for path in PAGES_WITH_COVERS:
        assert _addresses(path, cover) == []
        # The link twice, or not at all, is not what a page with covers holds.
        for wrong in (cover + cover, "select 1"):
            with pytest.raises(AssertionError):
                _addresses(path, wrong)
        # Any other address still fails, on a page with covers too: another site, another
        # part of Spotify, and the plain http form of the same link.
        for other in (
            "https://example.com/x",
            "https://open.spotify.com/track/abc",
            "http://open.spotify.com/",
        ):
            assert _addresses(path, cover + f" -- {other}") == [other], (path, other)
    # The component's link gets past in the component alone, and nothing else does there.
    link = f"<a {COVER_COMPONENT_LINK}>"
    assert _addresses(COVER_COMPONENT, link) == []
    for other in ("https://example.com/x", "https://open.spotify.com/track/abc"):
        assert _addresses(COVER_COMPONENT, f'{link}<img src="{other}">') == [other]
    for wrong in (link + link, cover):
        with pytest.raises(AssertionError):
            _addresses(COVER_COMPONENT, wrong)
    for path in ("dashboard/components/Header.svelte", "dashboard/pages/+layout.svelte"):
        assert _addresses(path, link) == ["https://open.spotify.com/{linkKind}/{encodeURICompon"
                                          "ent(linkId)}"], path
    assert _addresses("dashboard/components/look.css", "url(//fonts.example/x.woff2)") == [
        "//fonts.example/x.woff2"
    ]
    # On every other file the cover's link is an address like any other.
    for path in (
        "dashboard/pages/index.md",
        "dashboard/pages/habits.md",
        "dashboard/pages/data-health.md",
        "dashboard/sources/backtrack/albums.sql",
        "dashboard/pages/artists.md",
    ):
        assert _addresses(path, cover) == ["https://open.spotify.com/"], path
    # The files named are the ones that are there, and each holds its one address.
    for path in THE_ONE_ADDRESS:
        assert _addresses(path, (ROOT / path).read_text(encoding="utf-8")) == [], path


# What the source reads: the marts schema and nothing else.

# The queries are read by DuckDB's own parser, not matched as text: a table can sit after
# a comma, in a subquery or in a second statement, where a pattern for `from <name>` would
# miss it. `json_serialize_sql` parses a query without running it and gives its tree.
#
# Whatever stands where a table can is a node with an `alias` and a `sample`, and its
# `type` says what it is. A table is a BASE_TABLE, with its catalog, schema and name as
# three parts. The parts are kept apart all the way: joined with dots, the one quoted name
# "marts.dim_date" would read the same as the table dim_date in the schema marts.
class Table(NamedTuple):
    catalog: str
    schema: str
    name: str

    def __str__(self) -> str:
        parts = [part for part in self if part]
        return ".".join(part if re.fullmatch(r"\w+", part) else f'"{part}"' for part in parts)


# These hold tables or hold nothing, and are walked into: a join, a subquery, no `from`
# at all, and a list of values. Any other kind is refused by name, whether it is a function
# such as read_parquet, a `describe`, or a kind a later DuckDB adds.
WALKED_INTO = ("JOIN", "SUBQUERY", "EMPTY", "EXPRESSION_LIST")


def _sql_without_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return "\n".join(line.split("--")[0] for line in sql.splitlines())


def _parsed(sql: str) -> tuple[list[dict], str]:
    """(the query's statements as trees, why DuckDB could not read it). One is empty.

    Only a `select` can be read this way, so anything else is refused here: `attach`,
    `copy`, `install` and the like never get as far as the checks on tables.
    """
    (text,) = duckdb.connect().execute("select json_serialize_sql(?)", [sql]).fetchone()
    tree = json.loads(text)
    if tree["error"]:
        return [], tree["error_message"]
    return tree["statements"], ""


def _walk(node, tables: list[Table], refused: list[str], own: frozenset[str]) -> None:
    """Collect every table a tree reads, and whatever else stands where a table would.

    `own` are the CTEs that can be seen from this node, in lower case. A query's CTEs are
    listed on the query's own node, so they are seen by what is below that node and by
    nothing beside it. A name is a CTE only when it comes with no catalog and no schema.
    """
    if isinstance(node, list):
        for item in node:
            _walk(item, tables, refused, own)
        return
    if not isinstance(node, dict):
        return
    if isinstance(node.get("cte_map"), dict):
        own = own | {entry["key"].lower() for entry in node["cte_map"].get("map", [])}
    if "alias" in node and "sample" in node:
        kind = node.get("type")
        if kind == "BASE_TABLE":
            table = Table(node["catalog_name"], node["schema_name"], node["table_name"])
            a_cte = not table.catalog and not table.schema and table.name.lower() in own
            if not a_cte:
                tables.append(table)
        elif kind not in WALKED_INTO:
            refused.append(f"a {kind} where a table would be")
    for value in node.values():
        _walk(value, tables, refused, own)


def _reads(sql: str) -> tuple[list[Table], list[str]]:
    """(every table a query reads apart from its own CTEs, what else it reads from).

    The second list is what no check accepts: a function or a `describe` in a table's
    place, or a query DuckDB can't read at all.
    """
    statements, unreadable = _parsed(sql)
    if unreadable:
        return [], [f"nothing DuckDB can read ({unreadable})"]
    tables: list[Table] = []
    refused: list[str] = []
    _walk(statements, tables, refused, frozenset())
    return tables, refused


def _is_in(table: Table, schema: str) -> bool:
    """A table in this schema of the default catalog, under a plain name.

    Decided on the parts. A name with a dot or a slash in it is refused: DuckDB reads a
    table name it can't find as a file's path.
    """
    return (
        table.catalog == ""
        and table.schema == schema
        and re.fullmatch(r"\w+", table.name) is not None
    )


def _one_select(sql: str) -> list[str]:
    statements, unreadable = _parsed(sql)
    if unreadable:
        return [f"DuckDB can't read it as a select: {unreadable}"]
    return [] if len(statements) == 1 else [f"{len(statements)} statements, not one"]


# The one thing a source query may read that is not a table of `marts` (ADR 0037): dbt's
# results file, read by one source query, with DuckDB's JSON reader. dbt writes how each
# model and test ended into that file and into no table. The exception is this narrow:
# - the query is the file named here, and no other;
# - the function is `read_json`, by that name, with no schema or catalog before it;
# - its first argument is this one path, written out: not a pattern, not a list;
# - its only other argument is `columns`, with exactly the fields below. The reader then
#   leaves the rest of the file unread: dbt's messages, the SQL it ran and its paths;
# - there is one such read in the query. Anything else it reads is a table of `marts`.
RESULTS_QUERY = "build_results.sql"
RESULTS_FILE = "../transform/target/run_results.json"
RESULTS_COLUMNS = {
    "metadata": "struct(generated_at varchar)",
    "results": "struct(unique_id varchar, status varchar)[]",
}
A_FUNCTION_REFUSED = "a TABLE_FUNCTION where a table would be"


def _text_of(expression: dict) -> str | None:
    """A written-out piece of text in a query's tree, or None when it is anything else."""
    if expression.get("class") != "CONSTANT" or expression.get("type") != "VALUE_CONSTANT":
        return None
    literal = expression.get("literal", {})
    return literal.get("text") if literal.get("kind") == "STRING" else None


def _is_the_results_read(node: dict) -> bool:
    """A table function's node that is exactly the one read allowed: no more, no less."""
    function = node.get("function", {})
    if function.get("function_name") != "read_json":
        return False
    if function.get("schema") or function.get("catalog"):
        return False
    arguments = function.get("arguments", [])
    if len(arguments) != 2 or any(argument["name"] for argument in arguments):
        return False
    path, option = (argument["expression"] for argument in arguments)
    if _text_of(path) != RESULTS_FILE:
        return False
    if option.get("type") != "COMPARE_EQUAL":
        return False
    if option["left"].get("column_names") != ["columns"]:
        return False
    fields = option["right"]
    if fields.get("function_name") != "struct_pack":
        return False
    given = {field["name"]: _text_of(field["expression"]) for field in fields["arguments"]}
    return given == RESULTS_COLUMNS and len(fields["arguments"]) == len(RESULTS_COLUMNS)


def _results_reads(node) -> int:
    """How many times a query's tree holds the one read allowed."""
    if isinstance(node, list):
        return sum(_results_reads(item) for item in node)
    if not isinstance(node, dict):
        return 0
    here = node.get("type") == "TABLE_FUNCTION" and _is_the_results_read(node)
    return int(here) + sum(_results_reads(value) for value in node.values())


def _source_query_problems(sql: str, name: str = "") -> list[str]:
    """What stops a source query from being a read of `marts` only. Empty when it is one.

    `name` is the query's file name. The one named RESULTS_QUERY may hold the one read of
    dbt's results file: that read, once, is not held against it, and it may be all the
    query reads. Under any other name, and with no name, nothing but a table of `marts`
    passes, as before, and a query must read one.
    """
    tables, refused = _reads(sql)
    the_results_read = name == RESULTS_QUERY and _results_reads(_parsed(sql)[0]) == 1
    if the_results_read:
        refused.remove(A_FUNCTION_REFUSED)
    problems = _one_select(sql)
    problems += [f"reads {other}" for other in refused]
    problems += [f"{table} is not marts.<table>" for table in tables if not _is_in(table, "marts")]
    if not tables and not the_results_read:
        problems.append("reads no table")
    return problems


@pytest.mark.parametrize(
    ("sql", "tables"),
    [
        # Both sides of a comma, in the order written.
        ("select * from a.b, c.d", [("", "a", "b"), ("", "c", "d")]),
        ("select * from a.b x join c.d y on x.i = y.i", [("", "a", "b"), ("", "c", "d")]),
        # A subquery in the from clause, in the select list and in a filter.
        ("select * from (select * from a.b) s", [("", "a", "b")]),
        (
            "select (select max(i) from a.b) as m from c.d where i in (select i from e.f)",
            [("", "a", "b"), ("", "c", "d"), ("", "e", "f")],
        ),
        # Each arm of a union.
        ("select * from a.b union all select * from c.d", [("", "a", "b"), ("", "c", "d")]),
        # A second statement.
        ("select * from a.b; select * from c.d", [("", "a", "b"), ("", "c", "d")]),
        # All three parts, each kept apart, and a quoted name as the one part it is.
        ("select * from one.two.three", [("one", "two", "three")]),
        ('select * from "a.b"', [("", "", "a.b")]),
        ('select * from a."b.c"', [("", "a", "b.c")]),
        ("select * from b", [("", "", "b")]),
        # A CTE is not a table where it can be seen, and what it reads is.
        ("with x as (select * from a.b) select * from x", [("", "a", "b")]),
        ("with x as (select * from a.b) select * from main.x", [("", "a", "b"), ("", "main", "x")]),
        ('with "a.b" as (select 1) select * from a.b', [("", "a", "b")]),
        ("select * from (with x as (select 1) select * from x) s, x", [("", "", "x")]),
        # No table at all.
        ("select 1", []),
        ("select * from (values (1)) v(i)", []),
    ],
)
def test_every_table_a_query_reads_is_found_as_its_three_parts(sql, tables):
    # The walk itself, on queries whose tables are known. If a DuckDB upgrade renamed the
    # tree's nodes, the checks below would find no table and pass: this would not.
    assert _reads(sql) == ([Table(*parts) for parts in tables], [])


@pytest.mark.parametrize(
    ("sql", "refused"),
    [
        ("select * from read_parquet('x.parquet')", "a TABLE_FUNCTION where a table would be"),
        ("select * from a.b, range(3) t(i)", "a TABLE_FUNCTION where a table would be"),
        ("describe a.b", "a SHOW_REF where a table would be"),
        ("select * frm a.b", "nothing DuckDB can read"),
        ("attach 'x.duckdb' as y", "nothing DuckDB can read"),
    ],
)
def test_what_stands_in_a_tables_place_and_is_not_one_is_refused_by_name(sql, refused):
    _, others = _reads(sql)
    assert len(others) == 1
    assert others[0].startswith(refused)


def _source_queries() -> list[Path]:
    return sorted(SOURCES.rglob("*.sql"))


def test_there_is_one_source_named_backtrack_and_it_holds_no_path():
    # Hidden files are left out: Finder drops a .DS_Store into any folder it has shown.
    listed = sorted(path.name for path in SOURCES.iterdir() if not path.name.startswith("."))
    assert listed == ["backtrack"]
    connection = (SOURCES / "backtrack" / "connection.yaml").read_text(encoding="utf-8")
    settings = [line for line in connection.splitlines() if line and not line.startswith("#")]
    # The warehouse's path is never written here. `make dashboard-build` hands it over in
    # the environment, from the one rule that picks the warehouse (ADR 0023).
    assert settings == ["name: backtrack", "type: duckdb", "options: {}"]
    assert "filename" not in connection.replace("EVIDENCE_SOURCE__backtrack__filename", "")
    # Every source query sits in that one folder.
    queries = _source_queries()
    assert queries
    assert {path.parent for path in queries} == {SOURCES / "backtrack"}


def test_no_source_query_names_a_schema_other_than_marts():
    for path in _source_queries():
        sql = path.read_text(encoding="utf-8")
        # Each query is held to the rule under its own file name: the one exception is
        # by name (RESULTS_QUERY), so no other query can use it.
        assert _source_query_problems(sql, path.name) == [], path.relative_to(ROOT)
        if path.name != RESULTS_QUERY:
            assert _source_query_problems(sql) == [], path.relative_to(ROOT)


# The read of dbt's results file as build_results.sql writes it, and the same query with
# no file read at all.
RESULTS_READ = (
    f"read_json('{RESULTS_FILE}', columns = {{'metadata': 'struct(generated_at varchar)', "
    "'results': 'struct(unique_id varchar, status varchar)[]'})"
)
A_RESULTS_QUERY = f"select * from {RESULTS_READ}, marts.fct_sync_runs"


def test_the_results_query_is_the_one_source_query_that_reads_a_file_and_it_reads_that_one():
    queries = {path.name: path.read_text(encoding="utf-8") for path in _source_queries()}
    assert RESULTS_QUERY in queries
    sql = queries[RESULTS_QUERY]
    # It holds the one read, once, and passes under its own name only.
    assert _results_reads(_parsed(sql)[0]) == 1
    assert _source_query_problems(sql, RESULTS_QUERY) == []
    refused = [f"reads {A_FUNCTION_REFUSED}", "reads no table"]
    assert _source_query_problems(sql) == refused
    assert _source_query_problems(sql, "freshness.sql") == refused
    # The file is all it reads: no table, of `marts` or of anything else. Whether the
    # build followed the last load is not its to say (dashboard/build_results_check.py).
    tables, _ = _reads(sql)
    assert tables == []
    # No other source query holds a read of any file, the allowed one included.
    for name, other in queries.items():
        if name != RESULTS_QUERY:
            assert _results_reads(_parsed(other)[0]) == 0, name
            assert _reads(other)[1] == [], name
    # The path is the file `make build` writes, as seen from dashboard/, where Evidence
    # runs: transform/target/run_results.json at the repo's root, in any checkout.
    assert (DASHBOARD / RESULTS_FILE).resolve() == ROOT / "transform/target/run_results.json"
    # The crafted query the cases below start from passes too, so each case fails for the
    # one thing it changes. It reads a table of `marts` beside the file, which is allowed.
    assert _source_query_problems(A_RESULTS_QUERY, RESULTS_QUERY) == []
    # The read alone passes under that name, and under no other: a query that reads no
    # table is refused everywhere else, and under that name too when the read is not there.
    alone = f"select * from {RESULTS_READ}"
    assert _source_query_problems(alone, RESULTS_QUERY) == []
    assert _source_query_problems(alone) == [f"reads {A_FUNCTION_REFUSED}", "reads no table"]
    assert _source_query_problems(alone, "freshness.sql") == _source_query_problems(alone)
    assert _source_query_problems("select 1 as nothing", RESULTS_QUERY) == ["reads no table"]
    assert "reads no table" in _source_query_problems(
        alone.replace("run_results.json", "manifest.json"), RESULTS_QUERY
    )


@pytest.mark.parametrize(
    "sql",
    [
        # Another file.
        A_RESULTS_QUERY.replace("run_results.json", "manifest.json"),
        A_RESULTS_QUERY.replace("../transform/target/", "../transform/target/../target/"),
        A_RESULTS_QUERY.replace("../transform", "../../backtrack/transform"),
        A_RESULTS_QUERY.replace(f"'{RESULTS_FILE}'", "'../data/listening.duckdb'"),
        A_RESULTS_QUERY.replace(f"'{RESULTS_FILE}'", "'/etc/passwd'"),
        # A pattern, or a list of files, the right one among them.
        A_RESULTS_QUERY.replace("run_results.json", "*.json"),
        A_RESULTS_QUERY.replace("target/run_results.json", "**/run_results.json"),
        A_RESULTS_QUERY.replace(f"'{RESULTS_FILE}'", f"['{RESULTS_FILE}']"),
        A_RESULTS_QUERY.replace(
            f"'{RESULTS_FILE}'", f"['{RESULTS_FILE}', '../transform/target/manifest.json']"
        ),
        # A path that is worked out and not written.
        A_RESULTS_QUERY.replace(f"'{RESULTS_FILE}'", "'../transform/target/' || 'run_results.json'"),  # noqa: E501
        A_RESULTS_QUERY.replace(f"'{RESULTS_FILE}'", "getenv('RESULTS')"),
        # Another reader, of the same file.
        A_RESULTS_QUERY.replace("read_json(", "read_json_auto("),
        A_RESULTS_QUERY.replace("read_json(", "read_json_objects("),
        A_RESULTS_QUERY.replace("read_json(", "read_ndjson("),
        A_RESULTS_QUERY.replace("read_json(", "read_text("),
        A_RESULTS_QUERY.replace("read_json(", "read_csv("),
        A_RESULTS_QUERY.replace("read_json(", "main.read_json("),
        A_RESULTS_QUERY.replace("read_json(", "system.main.read_json("),
        f"select * from read_text('{RESULTS_FILE}'), marts.fct_sync_runs",
        f"select * from '{RESULTS_FILE}', marts.fct_sync_runs",
        # The same reader with more of the file, or with another setting.
        f"select * from read_json('{RESULTS_FILE}'), marts.fct_sync_runs",
        A_RESULTS_QUERY.replace("status varchar", "status varchar, message varchar"),
        A_RESULTS_QUERY.replace(
            "'metadata': 'struct(generated_at varchar)'",
            "'metadata': 'struct(generated_at varchar)', 'args': 'json'",
        ),
        A_RESULTS_QUERY.replace("'})", "'}, filename = true)"),
        A_RESULTS_QUERY.replace("columns = ", "columns := "),
        # The read twice, and the read beside another function or another schema's table.
        f"select * from {RESULTS_READ}, {RESULTS_READ}, marts.fct_sync_runs",
        f"select * from {RESULTS_READ}, read_parquet('plays.parquet'), marts.fct_sync_runs",
        f"select * from {RESULTS_READ}, range(3) t(i), marts.fct_sync_runs",
        f"select * from {RESULTS_READ}, raw.plays_api",
        f"select * from {RESULTS_READ}, staging.stg_plays",
        # A second statement after it.
        f"{A_RESULTS_QUERY}; select * from raw.plays_api",
    ],
)
def test_the_results_query_may_read_that_one_file_with_that_one_function_and_nothing_else(sql):
    assert _source_query_problems(sql, RESULTS_QUERY) != [], sql


@pytest.mark.parametrize(
    "name", ["", "freshness.sql", "plays.sql", "build_results", "BUILD_RESULTS.SQL", "results.sql"]
)
def test_the_same_read_in_another_source_query_is_caught(name):
    assert _source_query_problems(A_RESULTS_QUERY, name) != [], name


@pytest.mark.parametrize(
    "sql",
    [
        "select * from marts.dim_date",
        "select * from marts.fct_sync_runs join marts.dim_date on true",
        "with runs as (select * from marts.fct_sync_runs) select * from runs",
    ],
)
def test_the_results_query_is_still_held_to_marts_for_every_table(sql):
    # Under its name a read of `marts` alone passes, and every case the rule refuses for
    # any query is refused for it too (the next test runs them all under its name).
    assert _source_query_problems(sql, RESULTS_QUERY) == [], sql


@pytest.mark.parametrize(
    "sql",
    [
        "select * from staging.stg_plays",
        "select * from raw.plays_api",
        "select * from main.anything",
        "select * from marts.fct_plays join staging.stg_plays using (played_at)",
        "select * from marts.fct_plays\nJOIN raw.tracks using (track_id)",
        "select * from dim_date",
        "select * from listening.marts.dim_date",
        "select * from information_schema.tables",
        "select * from read_parquet('data/raw/plays.parquet')",
        "select * from 'data/fake/listening.duckdb'",
        "with plays as (select * from staging.stg_plays) select * from plays",
        "select 1 as nothing",
        # A comma join: the second table follows no `from` or `join` of its own.
        "select * from marts.dim_date, staging.stg_plays",
        "select * from marts.dim_date d, staging.stg_plays s",
        "select * from marts.fct_plays f join marts.dim_track t on f.track_id = t.track_id, raw.x",
        # A table read deeper in: in the select list, in a filter, in a second statement.
        "select (select max(played_at) from staging.stg_plays) as newest from marts.dim_date",
        "select * from marts.dim_date where date_day in (select date_nz from raw.plays_api)",
        "select * from marts.dim_date; select * from raw.plays_api",
        "select * from marts.dim_date union all select * from staging.stg_plays",
        # Not a query at all, or not one DuckDB can read.
        "attach 'data/listening.duckdb' as real",
        "copy marts.dim_date to 'days.csv'",
        "select * from range(5) t(i)",
        "select * frm marts.dim_date",
        # A quoted name with a dot in it. A CTE named "raw.x" is not the table raw.x, and
        # the one name "marts.dim_date" is a table in the default schema, not in marts.
        'with "raw.x" as (select 1) select * from raw.x',
        'with "raw.x" as (select 1 as a) select * from marts.dim_date, raw.x',
        'select * from "marts.dim_date"',
        'select * from marts."days.csv"',
        # A CTE is a name only where it can be seen: outside the subquery that made it,
        # `days` is a table in the default schema.
        "select * from (with days as (select 1 from marts.dim_date) select * from days) d, days",
        # Not a table, though it names one.
        "describe marts.dim_date",
    ],
)
def test_a_source_query_that_reads_anything_but_marts_is_caught(sql):
    assert _source_query_problems(sql) != [], sql
    # The query that may read dbt's results file is refused each of these too: its name
    # lets that one read through and nothing else.
    assert _source_query_problems(sql, RESULTS_QUERY) != [], sql


@pytest.mark.parametrize(
    "sql",
    [
        "select max(date_day) as last_day from marts.dim_date",
        "select *\nfrom marts.fct_plays\nleft join marts.dim_track using (track_id)",
        "with days as (\n    select date_day from marts.dim_date\n)\nselect * from days",
        "-- not from staging.stg_plays\nselect * from marts.dim_date /* nor from raw.x */",
        # A CTE read where it can be seen: in both arms of a union, by itself, in a subquery.
        "with days as (select date_day from marts.dim_date)\n"
        "select * from days union all select * from days",
        "with recursive days as (\n    select date_day from marts.dim_date\n"
        "    union all\n    select date_day from days where false\n)\nselect * from days",
        "select * from (with days as (select date_day from marts.dim_date) select * from days) d",
        # Quoted, and still the schema marts and a table in it.
        'select * from "marts"."dim_date"',
    ],
)
def test_a_source_query_that_reads_only_marts_passes(sql):
    assert _source_query_problems(sql) == [], sql


# What a page reads: the one source, through its queries.

# A page's queries are its code blocks. Evidence 40.1.8 runs every fenced block as a
# query, named by the block's first word, or by its second when the first is `sql`, unless
# that name is a language its highlighter knows. So a page keeps to one form, the one read
# here: a line of three backticks, `sql` and a name, at the start of the line. Any other
# fenced block on a page is refused, whether fenced with `~~~`, indented, or named another
# way, since it could be a query nothing here reads.
FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})(.*)")
QUERY_FENCE = re.compile(r"```sql[ \t]+(\w+)[ \t]*")


def _code_blocks(page: str) -> tuple[list[tuple[str, str]], list[str]]:
    """(each query on a page as (name, SQL), the first line of every other code block)."""
    queries = []
    others = []
    lines = iter(page.splitlines())
    for line in lines:
        opened = FENCE.fullmatch(line)
        if not opened:
            continue
        marker = opened.group(1)
        body = []
        for inside in lines:
            closed = FENCE.fullmatch(inside)
            # A block ends at a line of the same mark, at least as long, and nothing else.
            if (
                closed
                and closed.group(1)[0] == marker[0]
                and len(closed.group(1)) >= len(marker)
                and not closed.group(2).strip()
            ):
                break
            body.append(inside)
        named = QUERY_FENCE.fullmatch(line)
        if named:
            queries.append((named.group(1), "\n".join(body)))
        else:
            others.append(line.strip())
    return queries, others


# Evidence fills `${...}` in before a page's query runs. `${days}` stands for another
# query, by name, and reads as a table. Anything longer, such as `${inputs.month.value}`,
# is a value. Each becomes a plain name here, so DuckDB's parser can read the query.
QUERY_REFERENCE = "query_named_"


def _page_sql_problems(sql: str, queries: set[str]) -> list[str]:
    """What stops one query of a page from reading the `backtrack` source only.

    `queries` are the names it may read as well: the other queries beside it.
    """
    readable = re.sub(r"\$\{(\w+)\}", rf"{QUERY_REFERENCE}\1", sql)
    readable = re.sub(r"\$\{[^}]*\}", "a_value", readable)
    tables, refused = _reads(readable)
    problems = _one_select(readable)
    problems += [f"reads {other}" for other in refused]
    may_read = {name.lower() for name in queries}
    may_read |= {f"{QUERY_REFERENCE}{name}".lower() for name in queries}
    for table in tables:
        # Another query beside it is read by its name alone: no catalog and no schema.
        beside = not table.catalog and not table.schema and table.name.lower() in may_read
        if _is_in(table, "backtrack") or beside:
            continue
        problems.append(f"{str(table).replace(QUERY_REFERENCE, '')} is not backtrack.<query>")
    return problems


def _page_problems(page: str) -> list[str]:
    """What stops a page from reading the `backtrack` source only. Empty when it does."""
    queries, others = _code_blocks(page)
    names = {name for name, _ in queries}
    problems = [f"a code block that is not ```sql <name>: {line}" for line in others]
    for _, sql in queries:
        problems += _page_sql_problems(sql, names)
    return problems


def _pages() -> list[Path]:
    return sorted(PAGES.rglob("*.md"))


def _query_files() -> list[Path]:
    """Every .sql file under dashboard/ that is not a source query.

    Evidence lets a page keep its query in a file of its own, so these are page queries.
    The three folders an install or a build writes are not walked.
    """
    found = []
    written = ("node_modules", ".evidence", "build")
    for folder, subfolders, files in os.walk(DASHBOARD):
        subfolders[:] = [
            name
            for name in subfolders
            if (Path(folder) / name) != SOURCES and name not in written
        ]
        found += [Path(folder) / name for name in files if name.endswith(".sql")]
    return sorted(found)


def test_no_page_names_a_source_other_than_backtrack():
    pages = _pages()
    assert PAGES / "index.md" in pages
    queries = {path.stem for path in _source_queries()}
    for path in pages:
        page = path.read_text(encoding="utf-8")
        assert _page_problems(page) == [], path.relative_to(ROOT)
        # Each source query a page names is one that exists.
        for _, sql in _code_blocks(page)[0]:
            for table in _reads(sql)[0]:
                if table.schema == "backtrack":
                    assert table.name in queries, f"{path.relative_to(ROOT)}: {table}"
    # A page's query kept in a file of its own is held to the same rule.
    files = _query_files()
    beside = {path.stem for path in files}
    for path in files:
        sql = path.read_text(encoding="utf-8")
        assert _page_sql_problems(sql, beside) == [], path.relative_to(ROOT)


def test_a_query_file_outside_the_sources_folder_is_found_and_held_to_the_pages_rule(
    tmp_path, monkeypatch
):
    # No such file exists yet, so the walk is tried on a made-up dashboard folder: one
    # query file that reads another source, one that reads the right one, a source query,
    # and a file in each folder that must not be walked.
    dashboard = tmp_path / "dashboard"
    for name, sql in {
        "queries/top_songs.sql": "select * from other.thing",
        "queries/days.sql": "select * from backtrack.freshness, ${top_songs}",
        "sources/backtrack/freshness.sql": "select 1 from marts.dim_date",
        "node_modules/package/schema.sql": "select * from anything",
        ".evidence/template/query.sql": "select * from anything",
        "build/query.sql": "select * from anything",
    }.items():
        (dashboard / name).parent.mkdir(parents=True, exist_ok=True)
        (dashboard / name).write_text(sql)
    monkeypatch.setattr(sys.modules[__name__], "DASHBOARD", dashboard)
    monkeypatch.setattr(sys.modules[__name__], "SOURCES", dashboard / "sources")

    files = _query_files()

    assert [path.relative_to(dashboard).as_posix() for path in files] == [
        "queries/days.sql",
        "queries/top_songs.sql",
    ]
    beside = {path.stem for path in files}
    problems = {path.stem: _page_sql_problems(path.read_text(), beside) for path in files}
    assert problems == {"days": [], "top_songs": ["other.thing is not backtrack.<query>"]}


@pytest.mark.parametrize(
    "block",
    [
        "select * from needful_things.orders",
        "select * from marts.dim_date",
        "select * from backtrack.freshness join other.thing using (day)",
        "select * from freshness",
        "select * from read_parquet('static/data/backtrack/freshness/freshness.parquet')",
        # A file read on a page, dbt's results file included: the one read a source query
        # may make (RESULTS_QUERY) is never a page's, alone or beside the source.
        A_RESULTS_QUERY,
        f"select * from {RESULTS_READ}",
        f"select * from backtrack.build_results, {RESULTS_READ}",
        f"select * from backtrack.freshness where last_day in (select 1 from {RESULTS_READ})",
        f"select * from read_json('{RESULTS_FILE}')",
        f"select * from read_json_auto('{RESULTS_FILE}')",
        f"select * from read_text('{RESULTS_FILE}')",
        f"select * from '{RESULTS_FILE}'",
        "select * from read_csv('static/data/plays.csv')",
        "select * from backtrack.freshness, read_json('https://example.com/rows.json')",
        # A comma join to another source, and a table read deeper in.
        "select * from backtrack.freshness, other.thing",
        "select * from backtrack.freshness f, other.thing t",
        "select (select max(day) from other.thing) as newest from backtrack.freshness",
        # A query of another page, or of no page.
        "select * from ${no_such_query}",
        "select * from backtrack.freshness; select * from other.thing",
        # A quoted name with a dot in it: a CTE named "other.thing" is not the table
        # other.thing, and the one name "backtrack.freshness" is not in the source.
        'with "other.thing" as (select 1 as day) select * from other.thing',
        'with "other.thing" as (select 1 as day) select * from backtrack.freshness, other.thing',
        'select * from "backtrack.freshness"',
        'select * from "other.thing"',
        'select * from backtrack."days.csv"',
        # A CTE outside the subquery that made it.
        "select * from (with days as (select 1 from backtrack.freshness) select * from days) d,"
        " days",
    ],
)
def test_a_page_that_reads_another_source_is_caught(block):
    assert _page_problems(f"# A page\n\n```sql a_query\n{block}\n```\n") != [], block


@pytest.mark.parametrize(
    "page",
    [
        # Evidence 40.1.8 runs every fenced block as a query, named by the block's first
        # word, unless that word is a language its highlighter knows. So each of these is
        # a query the browser would run, or a block the check could not tell from one.
        "~~~sql a_query\nselect * from other.thing\n~~~\n",
        "~~~a_query\nselect * from other.thing\n~~~\n",
        "```a_query\nselect * from other.thing\n```\n",
        "````sql a_query\nselect * from other.thing\n````\n",
        "  ```sql a_query\n  select * from other.thing\n  ```\n",
        "- A list:\n\n    ```sql a_query\n    select * from other.thing\n    ```\n",
        "```SQL a_query\nselect * from other.thing\n```\n",
        "```sql a-query\nselect * from other.thing\n```\n",
        # The query the check reads is fine, and another block beside it is not read.
        "```sql days\nselect * from backtrack.freshness\n```\n\n"
        "~~~sql more\nselect * from other.thing\n~~~\n",
        # A `~~~` block does not end at a line of backticks, so this is all one block.
        "~~~sql a_query\n```\nselect * from other.thing\n~~~\n",
    ],
)
def test_a_page_with_a_code_block_that_is_not_a_named_sql_block_is_caught(page):
    assert _page_problems(f"# A page\n\n{page}") != [], page


def test_a_query_file_named_like_a_table_does_not_let_that_table_through():
    # A query kept in a file is read by its name. A file named `other.thing` makes the one
    # name "other.thing" readable, and never the table `thing` in the schema `other`.
    assert _page_sql_problems("select * from other.thing", {"other.thing"}) != []
    assert _page_sql_problems('select * from "other.thing"', {"other.thing"}) == []


def test_a_page_that_reads_the_source_or_its_own_queries_passes():
    page = (
        "# A page\n\n"
        "```sql days\nselect last_day from backtrack.freshness\n```\n\n"
        "```sql newest\nselect max(last_day) as last_day from ${days}\n```\n\n"
        "```sql again\nselect * from days\n```\n"
    )
    assert _page_problems(page) == []


def test_every_page_says_how_fresh_the_data_is_from_dim_dates_last_day():
    # The header's "Data to", on every page: the last day of dim_date, which is the New Zealand
    # day of the last sync that was loaded. The day is made text in the source query: a
    # DATE reaches the browser as a timestamp at midnight UTC and could show a day out
    # (ADR 0030), and text is shown as it is.
    query = _sql_without_comments((SOURCES / "backtrack" / "freshness.sql").read_text("utf-8"))
    assert _reads(query) == ([Table("", "marts", "dim_date")], [])
    assert re.search(r"strftime\(max\(date_day\), '%Y-%m-%d'\) as last_day\b", query)
    assert re.search(r"strftime\(max\(date_day\), '[^']+'\) as last_day_long\b", query)

    # The layout runs the one query that reads it, and hands the day to the header as it is.
    page = (PAGES / "+layout.svelte").read_text(encoding="utf-8")
    (asked,) = re.findall(r"const FRESHNESS = '([^']+)';", page)
    assert _page_sql_problems(asked, set()) == []
    assert _reads(asked) == ([Table("", "backtrack", "freshness")], [])
    assert page.count("__db.query(") == page.count("__db.query(FRESHNESS, ") == 1
    assert "answer?.[0]?.last_day_long" in page
    # Nothing in it works a day out for itself.
    for worked_out in ("played_at", "current_date", "now()", "today()"):
        assert worked_out not in page, worked_out


FRESHNESS = SOURCES / "backtrack" / "freshness.sql"


def _freshness(sql: str, days: list[str]) -> list[tuple]:
    """Run a freshness query on a made-up `marts.dim_date` holding these days, in memory."""
    warehouse = duckdb.connect()
    warehouse.execute("create schema marts")
    warehouse.execute("create table marts.dim_date (date_day date)")
    for day in days:
        warehouse.execute("insert into marts.dim_date values (?)", [day])
    return warehouse.execute(sql).fetchall()


def test_the_freshness_query_gives_the_last_day_of_dim_date_as_text_both_ways():
    # The file's SQL as it is, run by Python's DuckDB, which is the same DuckDB version as
    # the one Evidence runs it with (a test above holds the two together). The days are
    # not in order and cross a month's end, so the last day is neither the first row, the
    # last row, nor the biggest day of the month.
    sql = FRESHNESS.read_text(encoding="utf-8")
    days = ["2026-12-08", "2026-11-30", "2026-12-09", "2026-12-07"]

    assert _freshness(sql, days) == [("2026-12-09", "9 December 2026")]

    # One row whatever the table holds, and text in both columns: a single-digit day has
    # no leading zero in the long form and keeps it in the short one.
    assert _freshness(sql, ["2027-01-05"]) == [("2027-01-05", "5 January 2027")]
    assert _freshness(sql, ["2026-02-28", "2026-03-01"]) == [("2026-03-01", "1 March 2026")]
    # With no days there is no last day: one row of nulls, not a made-up day.
    assert _freshness(sql, []) == [(None, None)]
    # Whenever the test runs: a filter on today's date, such as `<= current_date`, would
    # leave out a day still to come, and one on a recent stretch a day long gone.
    assert _freshness(sql, ["1999-12-31", "2199-01-02"]) == [("2199-01-02", "2 January 2199")]
    assert _freshness(sql, ["1999-12-30", "1999-12-31"]) == [("1999-12-31", "31 December 1999")]
    # And the query has nothing that could leave a row out or pick one: it is the whole
    # table's last day, in a query with no filter, grouping, sample, order or limit.
    (statement,), _ = _parsed(sql)
    node = statement["node"]
    assert node["where_clause"] is None
    assert (node["group_expressions"], node["modifiers"]) == ([], [])
    assert (node["having"], node["qualify"], node["sample"]) == (None, None, None)

    # The days above tell the right query from a wrong one: the first day in place of the
    # last, or a filter that leaves the last day out, gives another answer.
    assert "max(date_day)" in sql
    first_day = sql.replace("max(date_day)", "min(date_day)")
    assert _freshness(first_day, days) == [("2026-11-30", "30 November 2026")]
    filtered = sql.rstrip().rstrip(";") + "\nwhere date_day < date '2026-12-09'"
    assert _freshness(filtered, days) == [("2026-12-08", "8 December 2026")]


# What is installed: three packages at exact versions, and two pins (ADR 0030).


def test_package_json_names_the_three_packages_at_exact_versions_and_the_two_pins():
    package = _package()
    assert package["dependencies"] == PACKAGES
    # The connector asks for DuckDB 1.4, which refuses the warehouse file.
    assert package["overrides"] == {DUCKDB_NODE: "2.0.1-r.2"}
    # Without TypeScript held at 5 a fresh install fails on a peer conflict.
    assert package["devDependencies"] == {"typescript": "^5"}
    for other in ("optionalDependencies", "peerDependencies", "bundleDependencies"):
        assert other not in package, other
    # Never published, and no script that could send usage statistics or fetch a package:
    # the Makefile runs Evidence, with the statistics off.
    assert package["private"] is True
    assert "scripts" not in package
    # As the template has it, and as the trial ran: the project is an ES module.
    assert package["type"] == "module"
    # Nothing else is set: every key of the file is one a test here reads.
    assert sorted(package) == [
        "dependencies",
        "devDependencies",
        "engines",
        "name",
        "overrides",
        "private",
        "type",
        "version",
    ]
    assert (package["name"], package["version"]) == ("backtrack-dashboard", "0.0.0")


@pytest.mark.parametrize(
    "version", ["^40.1.8", "~40.1.8", "40.1.x", "40", ">=40.1.8", "latest", "*"]
)
def test_a_version_range_on_one_of_the_three_packages_is_caught(version):
    assert not _is_exact(version)


def _is_exact(version: str) -> bool:
    return re.fullmatch(r"\d+\.\d+\.\d+(-[\w.]+)?", version) is not None


def test_every_version_but_typescripts_is_exact():
    package = _package()
    for name, version in {**package["dependencies"], **package["overrides"]}.items():
        assert _is_exact(version), f"{name}: {version}"


def test_the_lock_file_installs_what_package_json_names():
    package, lock = _package(), _lock()
    root = lock["packages"][""]
    assert root["dependencies"] == package["dependencies"]
    assert root["devDependencies"] == package["devDependencies"]
    for name, version in PACKAGES.items():
        assert lock["packages"][f"node_modules/{name}"]["version"] == version, name
    # The override took: one copy of DuckDB's Node package, at the overridden version.
    copies = {
        path: entry["version"]
        for path, entry in lock["packages"].items()
        if path.endswith(f"node_modules/{DUCKDB_NODE}")
    }
    assert copies == {f"node_modules/{DUCKDB_NODE}": package["overrides"][DUCKDB_NODE]}
    typescript = lock["packages"]["node_modules/typescript"]["version"]
    assert typescript.split(".")[0] == "5", typescript
    # Every package comes from the public npm registry, with its hash.
    for path, entry in lock["packages"].items():
        # A package another one ships inside itself has no address of its own.
        if path == "" or entry.get("link") or entry.get("inBundle"):
            continue
        assert entry["resolved"].startswith("https://registry.npmjs.org/"), path
        assert entry["integrity"].startswith("sha512-"), path


def _python_duckdb() -> str:
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    (version,) = re.findall(r'^name = "duckdb"\nversion = "([^"]+)"$', lock, re.MULTILINE)
    return version


def _same_duckdb(python: str, node: str) -> bool:
    """Python's `duckdb` 2.0.1 and Node's `@duckdb/node-api` 2.0.1-r.2 are both DuckDB 2.0.1."""
    return re.fullmatch(rf"{re.escape(python)}(-r\.\d+)?", node) is not None


def test_pythons_duckdb_and_nodes_are_the_same_duckdb_version():
    # The warehouse is written by Python's DuckDB and read by Node's. A file written by a
    # newer DuckDB is refused by an older one, so the two move together or not at all.
    node = _lock()["packages"][f"node_modules/{DUCKDB_NODE}"]["version"]
    assert _same_duckdb(_python_duckdb(), node), f"Python {_python_duckdb()}, Node {node}"
    # The library the package loads is the same version again, on every platform listed.
    bindings = {
        path: entry["version"]
        for path, entry in _lock()["packages"].items()
        if "node_modules/@duckdb/node-bindings" in path
    }
    assert "node_modules/@duckdb/node-bindings-linux-x64" in bindings
    assert "node_modules/@duckdb/node-bindings-darwin-arm64" in bindings
    assert set(bindings.values()) == {node}


@pytest.mark.parametrize(
    ("python", "node"),
    [("2.0.1", "1.4.2-r.1"), ("2.0.1", "2.0.2-r.1"), ("2.1.0", "2.0.1-r.2"), ("2.0.1", "2.0.10")],
)
def test_two_duckdb_versions_that_differ_are_caught(python, node):
    assert not _same_duckdb(python, node)


def test_evidence_is_told_of_two_plugins_only():
    # A datasource that is listed but not installed fails the run (ADR 0030).
    config = (DASHBOARD / "evidence.config.yaml").read_text(encoding="utf-8")
    plugins = config.partition("\nplugins:\n")[2]
    assert re.findall(r'"(@[\w./-]+)"', plugins) == [
        "@evidence-dev/core-components",
        "@evidence-dev/duckdb",
    ]
    assert set(re.findall(r"@evidence-dev/[\w-]+", config)) <= set(PACKAGES)


def test_npmrc_only_quiets_npm():
    # The template's three lines. Nothing that changes where packages come from, lets an
    # install ignore a conflict, or hands npm a token.
    settings = (DASHBOARD / ".npmrc").read_text(encoding="utf-8").split()
    assert settings == ["loglevel=error", "audit=false", "fund=false"]
