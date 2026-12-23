# 0029: The dashboard starts beside phase 3

- **Status:** accepted
- **Date:** 2026-12-23
- **Changes:** [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md) and [ADR 0020](0020-duckdb-and-dbt-before-the-export.md). Both said the dashboard comes after the export. Phase 4's step 1, the dashboard's pages, is now built beside phase 3. The five phases, their order on the roadmap and what each one holds stand.

## Context

[ADR 0019](0019-five-phases-each-ending-in-something-that-works.md) put the dashboard in phase 4, after the export, so that it would be built once, on the whole history. [ADR 0020](0020-duckdb-and-dbt-before-the-export.md) swapped phases 2 and 3 and kept that: the dashboard still came after the export.

Two things are different now:

- Phase 2 is finished. Every mart the dashboard reads is built and tested, on the API plays.
- Phase 3 is under way, and its last steps are the ones the dashboard was waiting for: the export's load, the union in `stg_plays`, the track lookups and the marts rebuilt on the whole history.

Does the dashboard still wait for all of that?

## Decision

- **The dashboard starts now.** Phase 4's step 1, the pages in [the dashboard plan](../../dashboard/README.md), is built beside phase 3, on the marts phase 2 built.
- **Phase 3 goes first.** Whenever a piece of phase 3 and a piece of the dashboard both wait on me, phase 3's is dealt with first.
- **One dashboard pull request at a time.** At most one is open, so the dashboard never has two changes waiting while phase 3 has one.
- **The current phase is still phase 3.** The roadmap keeps its five rows in the same order, and phase 4 is not the current phase until phase 3 is done.
- **Only step 1.** Phase 4's steps 2 to 5 are not started by this.

## Why

I picked this on 2026-12-23. I took the recommendation and gave no reason of my own. The recommendation's reasons:

- The export adds rows and columns to the marts the pages read. No table, grain or key changes, which is the reason [ADR 0020](0020-duckdb-and-dbt-before-the-export.md) gave for building the marts before the export. So a page built now reads the whole history once phase 3 rebuilds the marts, without being rewritten.
- Phase 3 has waits in it: steps that only I can check on real data, and track lookups that run under Spotify's rate limits. The pages can be built in those waits.

## Alternatives considered

- **Wait for phase 3 to finish:** the order ADRs 0019 and 0020 set. No page would ever show a history that stops at the first sync. But nothing of the dashboard could start while phase 3 waits, and a page needs nothing from phase 3 to be built.

## Consequences

- [ADR 0019](0019-five-phases-each-ending-in-something-that-works.md) and [ADR 0020](0020-duckdb-and-dbt-before-the-export.md) each gain a `Changed by` pointer to this ADR, and are otherwise left as written.
- Until phase 3's step 8 rebuilds the marts, the pages on my real plays show three limits: nothing before the first sync, every song as new to me, and no skips. Each is the data's limit, not a page's.
- ADR 0020 said the dashboard's pages would never see a first play that is only the first since the sync started. They do now, until step 8.
- When step 8 is done, the pages are checked again on the whole history: the skips, the first plays, and the period picker back to my first play.
- The pages are built and tested on fake data, as the marts are.
- Two lines of work now edit the same docs and take ADR numbers. Whichever merges second rebases onto `main` and takes the next free numbers.
- `CLAUDE.md` says in its `docs/phases/` bullet that step 1 is built beside phase 3. Phase 4's extras and phase 5 stay parked there.
