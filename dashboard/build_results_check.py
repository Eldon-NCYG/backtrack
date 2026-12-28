"""One question before the site is built: can it say how the last dbt build went?

The Data health page shows the last dbt build's results, and every page warns when that
build failed. Both come from the file dbt writes when a run ends,
transform/target/run_results.json, read by one source query
(dashboard/sources/backtrack/build_results.sql, ADR 0037). A site built on a file that
isn't a whole build's results could say a build passed when nothing knows that. So
`make dashboard-build` asks this first, and builds nothing when the answer is no.

The file must be:

- there, and whole JSON: not missing, empty or half written;
- dbt's results file, by the schema it names, with the time it was written;
- the results of a whole `dbt build`, the command `make build` runs, with nothing picked
  out and nothing left out. `dbt compile` and `dbt test` write the same file, and so does
  a build of one model: none of them says whether every model and test passed;
- a list of at least one result, each with the ID and the status the source query reads.

It prints nothing when the file will do, and exits 0. Otherwise it prints one fixed line
on stderr that says to run `make build`, and exits 1. It never prints anything from the
file: a result's message can quote a value from a row.

It takes no argument and has no setting. The file is found from this script's own place,
so it is the same file whatever folder the script is run from:

    .venv/bin/python dashboard/build_results_check.py
"""

import json
import sys
from datetime import datetime
from pathlib import Path

# The path as the docs and the messages write it, from the repo's root.
NAMED = "transform/target/run_results.json"
RESULTS_FILE = Path(__file__).resolve().parent.parent / NAMED

# What dbt's results file names as its schema, whatever the version.
SCHEMA = "/dbt/run-results/"
# The settings that make a build less than the whole project. Each is empty, or absent,
# in the file `make build` leaves.
NARROWED_BY = ("select", "exclude", "selector", "resource_types", "exclude_resource_types")

WHAT_TO_DO = "Run `make build`, then build the dashboard again. No site was written."
MISSING = f"Build stopped: there is no {NAMED}, so nothing says how the last dbt build went."
NOT_WHOLE = (
    f"Build stopped: {NAMED} is not dbt's results file, or not a whole one: it is empty, "
    "half written or something else's."
)
NOT_A_BUILD = (
    f"Build stopped: {NAMED} holds the results of another dbt command, or of part of the "
    "project, not of a whole `dbt build`."
)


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


def problem(path: Path = RESULTS_FILE) -> str:
    """Why this file can't say how the last build went. Empty when it can."""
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
    return ""


def main() -> int:
    found = problem()
    if found:
        print(f"{found} {WHAT_TO_DO}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
