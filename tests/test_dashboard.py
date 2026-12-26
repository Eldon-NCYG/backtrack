"""The Evidence project in dashboard/: what it installs, what it reads and what git keeps out.

Every test here reads files. None needs Node or the installed packages, so the suite
passes on a checkout where dashboard/node_modules does not exist: CI's `test` job never
installs them. The Makefile's two targets are tested in tests/test_dashboard_make.py and
the CI job in tests/test_ci_workflow.py.

The dashboard is built on legacy Evidence at exact versions (ADR 0030). The pins below
are what keep it working, so each one is held here.
"""

import json
import re
import subprocess
from pathlib import Path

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
        # Nothing links out: no template's links, no private notes. The lock file is left
        # out (it is package URLs), and the README gives one address, this laptop's own.
        if path not in ("dashboard/package-lock.json", "dashboard/README.md"):
            text = (ROOT / path).read_text(encoding="utf-8")
            assert "http://" not in text and "https://" not in text, path


# What the source reads: the marts schema and nothing else.

FROM_OR_JOIN = re.compile(r"\b(?:from|join)\s+([^\s,;()]+)", re.IGNORECASE)
CTE = re.compile(r"(?:\bwith|,)\s+(\w+)\s+as\s*\(", re.IGNORECASE)
READS_A_FILE = re.compile(
    r"\b(?:read_\w+|\w+_scan|attach|copy|install|load|glob)\b|['\"][^'\"]*\.(?:parquet|csv|json|duckdb)",
    re.IGNORECASE,
)


def _sql_without_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return "\n".join(line.split("--")[0] for line in sql.splitlines())


def _tables_read(sql: str) -> list[str]:
    """Every name after `from` or `join`, apart from the query's own CTEs."""
    code = _sql_without_comments(sql)
    own = {name.lower() for name in CTE.findall(code)}
    return [name for name in FROM_OR_JOIN.findall(code) if name.lower() not in own]


def _source_query_problems(sql: str) -> list[str]:
    """What stops a source query from being a read of `marts` only. Empty when it is one."""
    problems = [
        f"{name} is not marts.<table>"
        for name in _tables_read(sql)
        if not re.fullmatch(r"marts\.\w+", name)
    ]
    if not _tables_read(sql):
        problems.append("reads no table")
    reads_a_file = READS_A_FILE.search(_sql_without_comments(sql))
    if reads_a_file:
        problems.append(f"reads outside the warehouse's tables: {reads_a_file.group(0)}")
    return problems


def _source_queries() -> list[Path]:
    return sorted(SOURCES.rglob("*.sql"))


def test_there_is_one_source_named_backtrack_and_it_holds_no_path():
    assert sorted(path.name for path in SOURCES.iterdir()) == ["backtrack"]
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


def _page_problems(page: str) -> list[str]:
    """What stops a page from reading the `backtrack` source only. Empty when it does."""
    names = {name for name in re.findall(r"^```sql\s+(\w+)", page, re.MULTILINE)}
    problems = []
    for block in SQL_BLOCK.findall(page):
        for name in _tables_read(block):
            # A page's query may read the source, or another query of the same page.
            if re.fullmatch(r"backtrack\.\w+", name) or re.fullmatch(r"\$\{\w+\}", name):
                continue
            if name in names:
                continue
            problems.append(f"{name} is not backtrack.<query>")
        reads_a_file = READS_A_FILE.search(_sql_without_comments(block))
        if reads_a_file:
            problems.append(f"reads outside the source: {reads_a_file.group(0)}")
    return problems


def _pages() -> list[Path]:
    return sorted(PAGES.rglob("*.md"))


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


@pytest.mark.parametrize(
    "block",
    [
        "select * from needful_things.orders",
        "select * from marts.dim_date",
        "select * from backtrack.freshness join other.thing using (day)",
        "select * from freshness",
        "select * from read_parquet('static/data/backtrack/freshness/freshness.parquet')",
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
