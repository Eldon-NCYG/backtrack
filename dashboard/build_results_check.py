"""One question before the site is built: can it say how the last dbt build went?

The Data health page shows the last dbt build's results, and every page warns when that
build failed. Both come from the file dbt writes when a run ends,
transform/target/run_results.json, read by one source query
(dashboard/sources/backtrack/build_results.sql, ADR 0037). A site built on a file that
isn't a whole build's results, or on results of rows the warehouse no longer holds, could
say a build passed when nothing knows that. So `make dashboard-build` asks this first,
and builds nothing when the answer is no.

The file must be:

- there, and whole JSON: not missing, empty or half written;
- dbt's results file, by the schema it names, with the time it was written;
- a list of at least one result, each with the ID and the status the source query reads;
- the results of a whole `dbt build`, the command `make build` runs, with nothing picked
  out and nothing left out. `dbt compile` and `dbt test` write the same file, and so does
  a build of one model: none of them says whether every model and test passed;
- the results of a build that ran to its end. dbt stopped with Ctrl-C still writes the
  file, with a result for each model and test that had finished and nothing for the
  rest: a file of passes that says nothing about most of the project. So the file is
  held against the manifest, transform/target/manifest.json, which dbt writes at the
  start of every run and which lists every model and test of the project. The manifest
  must be of the same run, by the run's ID in both files, and every model, test, seed,
  snapshot and unit test it lists must have a result. One that is disabled is left out:
  dbt marks it so, and a build never runs it.

And the build must have finished after the warehouse was last loaded. `make load`
rebuilds the raw tables and stamps every row with the time, `loaded_at`. The marts, and
dbt's results, are of the rows before that load until `make build` runs again. The marts
can't say so: they only change when a build runs. So the newest `loaded_at` in the raw
tables is read from the warehouse itself, opened read-only, and held against the time the
results file was written. A load at that instant or after it stops the site build. So
does a warehouse with no load time to read.

What this can't see: one results file serves the fake warehouse and the real one. A build
of the other warehouse that finished after this one's last load is taken for this one's.

It prints nothing when the answer is yes, and exits 0. Otherwise it prints one fixed line
on stderr that says what to run, and exits 1. It never prints anything from either file
or from the warehouse: a result's message can quote a value from a row.

It takes one argument, the warehouse's path, which `make dashboard-build` hands it from
the same rule that picks the warehouse for `make load` and `make build`. The two files
are found from this script's own place, so they are the same files whatever folder the
script is run from:

    .venv/bin/python dashboard/build_results_check.py data/fake/listening.duckdb
"""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

# The paths as the docs and the messages write them, from the repo's root.
NAMED = "transform/target/run_results.json"
MANIFEST_NAMED = "transform/target/manifest.json"
RESULTS_FILE = Path(__file__).resolve().parent.parent / NAMED
MANIFEST_FILE = Path(__file__).resolve().parent.parent / MANIFEST_NAMED

# What dbt's two files name as their schemas, whatever the version.
SCHEMA = "/dbt/run-results/"
MANIFEST_SCHEMA = "/dbt/manifest/"
# The settings that make a build less than the whole project, or a build of no rows. Each
# is empty, false or absent in the file `make build` leaves.
NARROWED_BY = (
    "select",
    "exclude",
    "selector",
    "resource_types",
    "exclude_resource_types",
    "empty",
)
# What `dbt build` runs. The manifest lists the first four under `nodes`, beside what a
# build never runs (an analysis, a hook), and unit tests on their own.
RUN_BY_A_BUILD = ("model", "test", "seed", "snapshot", "unit_test")

WHAT_TO_DO = "Run `make build`, then build the dashboard again. No site was written."
LOAD_FIRST = "Run `make all`, then build the dashboard again. No site was written."
MISSING = f"Build stopped: there is no {NAMED}, so nothing says how the last dbt build went."
NOT_WHOLE = (
    f"Build stopped: {NAMED} is not dbt's results file, or not a whole one: it is empty, "
    "half written or something else's."
)
NOT_A_BUILD = (
    f"Build stopped: {NAMED} holds the results of another dbt command, or of part of the "
    "project, not of a whole `dbt build`."
)
NO_MANIFEST = (
    f"Build stopped: nothing says the build behind {NAMED} ran every model and test: "
    f"{MANIFEST_NAMED} is missing, unreadable or another dbt run's."
)
STOPPED = (
    f"Build stopped: {NAMED} has no result for one or more of the project's models and "
    "tests: the last dbt build was stopped before it finished."
)
LOADED_SINCE = (
    "Build stopped: the warehouse was loaded after the last dbt build finished, so the "
    f"models and the results in {NAMED} are of the rows before that load."
)
NO_LOAD = (
    "Build stopped: nothing says when the warehouse was last loaded, so nothing says the "
    f"results in {NAMED} are of its rows: it can't be opened, or its raw tables hold no "
    "load time."
)

# The raw tables that carry a load time, by name, and one's newest, as microseconds since
# 1970 in UTC: a whole number, so no time zone and no rounding is in the comparison.
STAMPED_TABLES = (
    "select table_name from information_schema.columns "
    "where table_schema = 'raw' and column_name = 'loaded_at' order by table_name"
)
NEWEST_LOAD = "select epoch_us(max(loaded_at)) from raw.{table}"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _is_a_time(text: object) -> bool:
    if not isinstance(text, str):
        return False
    try:
        return datetime.fromisoformat(text).tzinfo is not None
    except ValueError:
        return False


def _is_a_result(result: object) -> bool:
    """A result the source query can read: an ID of three parts or more, and a status."""
    if not isinstance(result, dict):
        return False
    unique_id = result.get("unique_id")
    status = result.get("status")
    if not isinstance(unique_id, str) or not isinstance(status, str):
        return False
    return len(unique_id.split(".")) >= 3 and bool(status)


def _is_to_run(name: str, node: object) -> bool:
    """Whether a build runs this node of the manifest, so that it must have a result.

    The kind is the first part of its ID. Only a node that says it is disabled is left
    out: one that says nothing, or isn't in dbt's shape, counts as one to run.
    """
    if name.split(".")[0] not in RUN_BY_A_BUILD:
        return False
    config = node.get("config") if isinstance(node, dict) else None
    return not (isinstance(config, dict) and config.get("enabled") is False)


def _unfinished(found: dict, manifest_path: Path) -> str:
    """Why the manifest can't say the build ran every model and test. Empty when it can."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return NO_MANIFEST
    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    if not isinstance(metadata, dict):
        return NO_MANIFEST
    schema = metadata.get("dbt_schema_version")
    if not isinstance(schema, str) or MANIFEST_SCHEMA not in schema:
        return NO_MANIFEST
    run = metadata.get("invocation_id")
    if not isinstance(run, str) or not run or run != found["metadata"].get("invocation_id"):
        return NO_MANIFEST
    nodes = manifest.get("nodes")
    unit_tests = manifest.get("unit_tests", {})
    if not isinstance(nodes, dict) or not nodes or not isinstance(unit_tests, dict):
        return NO_MANIFEST
    to_run = {name for name, node in (nodes | unit_tests).items() if _is_to_run(name, node)}
    finished = {result["unique_id"] for result in found["results"]}
    return "" if to_run <= finished else STOPPED


def problem(path: Path = RESULTS_FILE, manifest: Path = MANIFEST_FILE) -> str:
    """Why these two files can't say how the last build went. Empty when they can."""
    if not path.is_file():
        return MISSING
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return NOT_WHOLE
    if not isinstance(found, dict):
        return NOT_WHOLE
    metadata = found.get("metadata")
    results = found.get("results")
    args = found.get("args")
    if not isinstance(metadata, dict) or not isinstance(results, list):
        return NOT_WHOLE
    schema = metadata.get("dbt_schema_version")
    if not isinstance(schema, str) or SCHEMA not in schema:
        return NOT_WHOLE
    if not _is_a_time(metadata.get("generated_at")):
        return NOT_WHOLE
    if not results or not all(_is_a_result(result) for result in results):
        return NOT_WHOLE
    if not isinstance(args, dict) or args.get("which") != "build":
        return NOT_A_BUILD
    if any(args.get(setting) for setting in NARROWED_BY):
        return NOT_A_BUILD
    return _unfinished(found, manifest)


def _last_load(warehouse: Path | None) -> int | None:
    """The newest load time in the warehouse's raw tables, in microseconds. None with none."""
    if warehouse is None or not warehouse.is_file():
        return None
    try:
        con = duckdb.connect(str(warehouse), read_only=True)
    except duckdb.Error:
        return None
    try:
        tables = [name for (name,) in con.execute(STAMPED_TABLES).fetchall()]
        loads = [
            con.execute(NEWEST_LOAD.format(table='"' + name.replace('"', '""') + '"')).fetchone()[0]
            for name in tables
        ]
    except duckdb.Error:
        return None
    finally:
        con.close()
    return max((load for load in loads if load is not None), default=None)


def stale(path: Path, warehouse: Path | None) -> str:
    """Why this file's results aren't of the rows the warehouse holds. Empty when they are.

    `path` is a results file `problem` has nothing to say about, so its time can be read.
    """
    written = json.loads(path.read_text(encoding="utf-8"))["metadata"]["generated_at"]
    finished = (datetime.fromisoformat(written) - EPOCH) // timedelta(microseconds=1)
    loaded = _last_load(warehouse)
    if loaded is None:
        return NO_LOAD
    return LOADED_SINCE if loaded >= finished else ""


def look(path: Path, manifest: Path, warehouse: Path | None) -> str:
    """Why the site can't say how the last build went. Empty when it can."""
    return problem(path, manifest) or stale(path, warehouse)


def main() -> int:
    warehouse = Path(sys.argv[1]) if len(sys.argv) == 2 else None
    found = look(RESULTS_FILE, MANIFEST_FILE, warehouse)
    if found:
        print(f"{found} {LOAD_FIRST if found == NO_LOAD else WHAT_TO_DO}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
