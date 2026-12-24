"""Print how the two sources compare where they overlap: `make compare`.

The API's plays and the export's are one table since the union (ADR 0032), and a count on
the dashboard is only right if the two sources count the same plays (ADR 0011). This
checks that on the plays themselves, in the window both sources cover: from the first play
the API has to the last play the export has. Before that window there is only the export,
and after it only the sync.

Inside the window a play is one of three kinds, read from `stg_plays`:

- both sources have it: an `export` row that kept the API's fetch time.
- only the API has it: an `api` row. The export should hold every play, so these are
  plays the match missed, or plays the export left out.
- only the export has it: an `export` row with no fetch time. One that is counted (30
  seconds or more, not skipped) is a play the API would have listed, so the sync missed
  it. One that is not counted is a skip or a short play, which the API never lists.

`is_counted` is read from `fct_plays`, which is where it is worked out. `stg_plays` is a
view and `fct_plays` a table, so after a `make load` with no `make build` the view has
plays the table lacks. A play in the window with no row in `fct_plays` stops the
comparison, with no numbers: a count that is short would look like an answer.

It reads the models `make build` built, in the warehouse `make load` picks, fake or real:
the path printer is asked, as `make build` asks it, so there is no second rule. The
warehouse is opened read-only and only queried. No file is written and no table changes.

It prints counts and shares and nothing else: no track, artist, album or playlist, no ID,
no date and no path. On my real plays the counts are mine, so this is for my terminal and
is never run in CI, where only fake data exists.

A failure is one line on stderr and exit 1, with nothing on stdout. With no overlap it
says so and exits 0: that is an answer, not a failure.
"""

import sys
from dataclasses import dataclass
from pathlib import Path

import duckdb

from ingestion import load_api
from ingestion.warehouse_path import warehouse_path

LOCKED = "The warehouse is open in another program. Close it, then run `make compare` again."
NOT_BUILT = "The models are not built yet. Run `make build` first."
STALE = (
    "The marts are older than the load: a play in the overlap is not in fct_plays. "
    "Run `make build`, then `make compare` again."
)
NO_API_PLAYS = "No overlap to compare: the warehouse has no play the API has."
NO_EXPORT_PLAYS = "No overlap to compare: the warehouse has no play the export has."
NO_OVERLAP = "No overlap to compare: the export's last play is earlier than the API's first."

# The window, as two instants. epoch_us is the instant as a whole number of microseconds,
# so nothing here depends on the session's time zone. A play the API has keeps the API's
# fetch time in stg_plays, with an export record or without.
WINDOW = """
    select
        epoch_us(min(played_at) filter (where fetched_at is not null)) as starts,
        epoch_us(max(played_at) filter (where source = 'export')) as ends
    from staging.stg_plays
"""

# The plays inside the window, by kind. Both ends are included: each is a play.
#
# A left join keeps every play of stg_plays whatever fct_plays holds, so a play the table
# lacks is counted in `not_in_the_fact` and not dropped. An inner join would leave it
# out of every count without a word.
COUNTS = """
    with plays as (

        select
            staged.source,
            staged.fetched_at is not null as api_has_it,
            fact.is_counted,
            fact.track_id is null as not_in_the_fact
        from staging.stg_plays as staged
        left join marts.fct_plays as fact
            on staged.user_id = fact.user_id
            and staged.played_at = fact.played_at
            and staged.track_id = fact.track_id
        where epoch_us(staged.played_at) between ? and ?

    )

    select
        count(*) filter (where source = 'export' and api_has_it) as both,
        count(*) filter (where source = 'api') as api_only,
        count(*) filter (where source = 'export' and not api_has_it and is_counted)
            as export_counted,
        count(*) filter (where source = 'export' and not api_has_it and not is_counted)
            as export_not_counted,
        count(*) filter (where not_in_the_fact) as not_in_the_fact
    from plays
"""


class CompareError(Exception):
    """A failed comparison, with a reason short enough to print on one line."""


@dataclass(frozen=True)
class Overlap:
    """How many plays of each kind the window holds."""

    both: int
    api_only: int
    export_counted: int
    export_not_counted: int

    @property
    def export_only(self) -> int:
        return self.export_counted + self.export_not_counted

    @property
    def total(self) -> int:
        return self.both + self.api_only + self.export_only


def read_overlap(warehouse: Path) -> Overlap | str:
    """The counts for the window, or the line that says why there is no window.

    The warehouse is opened read-only, so DuckDB itself refuses anything that writes.
    """
    try:
        con = duckdb.connect(str(warehouse), read_only=True)
    except duckdb.IOException as problem:
        # DuckDB allows one writer at a time (ADR 0002), and a reader none beside it.
        if "lock" in str(problem).lower():
            raise CompareError(LOCKED) from None
        raise CompareError(f"Could not open the warehouse ({type(problem).__name__}).") from None
    try:
        starts, ends = con.execute(WINDOW).fetchone()
        if starts is None:
            return NO_API_PLAYS
        if ends is None:
            return NO_EXPORT_PLAYS
        if ends < starts:
            return NO_OVERLAP
        *counts, not_in_the_fact = con.execute(COUNTS, [starts, ends]).fetchone()
        if not_in_the_fact:
            # `make load` ran since the last `make build`. No count is given.
            raise CompareError(STALE)
        return Overlap(*counts)
    except duckdb.CatalogException:
        # `make load` builds the raw tables. The two relations read here are dbt's.
        raise CompareError(NOT_BUILT) from None
    finally:
        con.close()


def with_share(part: int, whole: int, of: str = "") -> str:
    """A count and its share of a whole, to one decimal place. No share of nothing."""
    if not whole:
        return str(part)
    return f"{part} ({part * 100 / whole:.1f}%{of})"


def report(overlap: Overlap) -> list[str]:
    """The lines to print: counts and shares only."""
    return [
        "The two sources where they overlap: from the first play the API has to the last "
        "play the export has.",
        f"Plays in the overlap: {overlap.total}",
        f"Both sources have: {with_share(overlap.both, overlap.total)}",
        f"Only the API has: {with_share(overlap.api_only, overlap.total)}",
        f"Only the export has: {with_share(overlap.export_only, overlap.total)}",
        f"  counted: {with_share(overlap.export_counted, overlap.export_only, ' of them')}",
        "  not counted: "
        f"{with_share(overlap.export_not_counted, overlap.export_only, ' of them')}",
        "A counted play ran 30 seconds or more and was not skipped.",
    ]


def main() -> None:
    try:
        found = read_overlap(warehouse_path())
    except (CompareError, load_api.LoadError) as problem:
        print(f"Compare stopped: {problem}", file=sys.stderr)
        sys.exit(1)
    except Exception as problem:
        # The kind of error only: its message could hold a path or a row.
        print(f"Compare stopped: unexpected {type(problem).__name__}.", file=sys.stderr)
        sys.exit(1)
    lines = [found] if isinstance(found, str) else report(found)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
