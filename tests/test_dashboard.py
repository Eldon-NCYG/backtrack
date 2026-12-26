"""The Evidence project in dashboard/: what it installs, what it reads and what git keeps out.

Every test here reads files, and reads the SQL in them with Python's DuckDB. None needs
Node or the installed packages, so the suite passes on a checkout where
dashboard/node_modules does not exist: CI's `test` job never installs them. The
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
        "dashboard/pages/index.md",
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
        if path not in ("dashboard/package-lock.json", "dashboard/README.md"):
            text = (ROOT / path).read_text(encoding="utf-8")
            assert "http://" not in text and "https://" not in text, path


# What the source reads: the marts schema and nothing else.

# The queries are read by DuckDB's own parser, not matched as text: a table can sit after
# a comma, in a subquery or in a second statement, where a pattern for `from <name>` would
# miss it. `json_serialize_sql` parses a query without running it and gives its tree. A
# table is a node of type BASE_TABLE with its catalog, schema and name. A function that
# stands where a table would, such as read_parquet, is a TABLE_FUNCTION.
TABLE_FUNCTION = "a table function"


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


def _walk(node, tables: list[str], own: set[str]) -> None:
    """Collect every table a tree reads, and the names of the query's own CTEs."""
    if isinstance(node, list):
        for item in node:
            _walk(item, tables, own)
        return
    if not isinstance(node, dict):
        return
    if node.get("type") == "BASE_TABLE":
        parts = (node["catalog_name"], node["schema_name"], node["table_name"])
        tables.append(".".join(part for part in parts if part))
    elif node.get("type") == "TABLE_FUNCTION":
        tables.append(TABLE_FUNCTION)
    if isinstance(node.get("cte_map"), dict):
        own.update(entry["key"].lower() for entry in node["cte_map"].get("map", []))
    for value in node.values():
        _walk(value, tables, own)


def _tables_read(sql: str) -> list[str]:
    """Every table a query reads, wherever it is named, apart from the query's own CTEs.

    A query DuckDB can't read gives one entry that says so, which no check accepts.
    """
    statements, unreadable = _parsed(sql)
    if unreadable:
        return [f"nothing DuckDB can read ({unreadable})"]
    tables: list[str] = []
    own: set[str] = set()
    _walk(statements, tables, own)
    return [name for name in tables if name.lower() not in own]


def _one_select(sql: str) -> list[str]:
    statements, unreadable = _parsed(sql)
    if unreadable:
        return [f"DuckDB can't read it as a select: {unreadable}"]
    return [] if len(statements) == 1 else [f"{len(statements)} statements, not one"]


def _source_query_problems(sql: str) -> list[str]:
    """What stops a source query from being a read of `marts` only. Empty when it is one."""
    problems = _one_select(sql)
    problems += [
        f"{name} is not marts.<table>"
        for name in _tables_read(sql)
        if not re.fullmatch(r"marts\.\w+", name)
    ]
    if not _tables_read(sql):
        problems.append("reads no table")
    return problems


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
        assert _source_query_problems(sql) == [], path.relative_to(ROOT)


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
    ],
)
def test_a_source_query_that_reads_anything_but_marts_is_caught(sql):
    assert _source_query_problems(sql) != [], sql


@pytest.mark.parametrize(
    "sql",
    [
        "select max(date_day) as last_day from marts.dim_date",
        "select *\nfrom marts.fct_plays\nleft join marts.dim_track using (track_id)",
        "with days as (\n    select date_day from marts.dim_date\n)\nselect * from days",
        "-- not from staging.stg_plays\nselect * from marts.dim_date /* nor from raw.x */",
    ],
)
def test_a_source_query_that_reads_only_marts_passes(sql):
    assert _source_query_problems(sql) == [], sql


# What a page reads: the one source, through its queries.

SQL_BLOCK = re.compile(r"^```sql[^\n]*\n(.*?)^```", re.DOTALL | re.MULTILINE)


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
    problems = _one_select(readable)
    may_read = {name.lower() for name in queries}
    may_read |= {f"{QUERY_REFERENCE}{name}".lower() for name in queries}
    for name in _tables_read(readable):
        if re.fullmatch(r"backtrack\.\w+", name) or name.lower() in may_read:
            continue
        problems.append(f"{name.removeprefix(QUERY_REFERENCE)} is not backtrack.<query>")
    return problems


def _page_problems(page: str) -> list[str]:
    """What stops a page from reading the `backtrack` source only. Empty when it does."""
    names = set(re.findall(r"^```sql\s+(\w+)", page, re.MULTILINE))
    return [
        problem for block in SQL_BLOCK.findall(page) for problem in _page_sql_problems(block, names)
    ]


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
        for query in re.findall(r"\bbacktrack\.(\w+)", "\n".join(SQL_BLOCK.findall(page))):
            assert query in queries, f"{path.relative_to(ROOT)}: backtrack.{query}"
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
        # A comma join to another source, and a table read deeper in.
        "select * from backtrack.freshness, other.thing",
        "select * from backtrack.freshness f, other.thing t",
        "select (select max(day) from other.thing) as newest from backtrack.freshness",
        # A query of another page, or of no page.
        "select * from ${no_such_query}",
        "select * from backtrack.freshness; select * from other.thing",
    ],
)
def test_a_page_that_reads_another_source_is_caught(block):
    assert _page_problems(f"# A page\n\n```sql a_query\n{block}\n```\n") != [], block


def test_a_page_that_reads_the_source_or_its_own_queries_passes():
    page = (
        "# A page\n\n"
        "```sql days\nselect last_day from backtrack.freshness\n```\n\n"
        "```sql newest\nselect max(last_day) as last_day from ${days}\n```\n\n"
        "```sql again\nselect * from days\n```\n"
    )
    assert _page_problems(page) == []


def test_the_first_page_shows_how_fresh_the_data_is_from_dim_dates_last_day():
    # The freshness line: "data as of" the last day of dim_date, which is the New Zealand
    # day of the last sync that was loaded. The day is made text in the source query: a
    # DATE reaches the browser as a timestamp at midnight UTC and could show a day out
    # (ADR 0030), and text is shown as it is.
    query = _sql_without_comments((SOURCES / "backtrack" / "freshness.sql").read_text("utf-8"))
    assert _tables_read(query) == ["marts.dim_date"]
    assert re.search(r"strftime\(max\(date_day\), '%Y-%m-%d'\) as last_day\b", query)
    assert re.search(r"strftime\(max\(date_day\), '[^']+'\) as last_day_long\b", query)

    page = (PAGES / "index.md").read_text(encoding="utf-8")
    assert "backtrack.freshness" in page
    assert re.search(r"^Data as of <Value data=\{freshness\} column=last_day_long\s*/>", page, re.M)
    # Nothing on the page works a day out for itself.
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
