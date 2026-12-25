# 0030: Legacy Evidence, pinned

- **Status:** accepted
- **Date:** 2026-12-23

## Context

The dashboard is an Evidence site that reads the warehouse, a DuckDB file on my laptop. Evidence has split in two (checked 2026-12-03):

- **Legacy Evidence** reads a local DuckDB file and builds a static site. It is the version being replaced.
- **Evidence Core**, the current version, runs each query live against a warehouse through a server. Its docs list a MotherDuck connector but none for a local DuckDB file.

The phase 4 spec left the question open: which Evidence? It asked for a trial against the fake warehouse before deciding. I ran one on 2026-12-23, with legacy Evidence, in a scratch folder outside the repo.

## Decision

- **Legacy Evidence, at exact versions.** `@evidence-dev/evidence` 40.1.8, `@evidence-dev/core-components` 5.4.2 and `@evidence-dev/duckdb` 2.0.1, each written without a range, with the lock file committed.
- **Started from the last legacy template.** `evidence-dev/template` at commit `4b13d42e`, of 6 February 2026. The template's newest commit is Evidence Core, and its scripts only print that they are deprecated.
- **DuckDB's Node package is overridden.** `@duckdb/node-api` is held at `2.0.1-r.2` by an npm override. The connector asks for DuckDB 1.4, which refuses the warehouse file.
- **TypeScript is held at `^5`.** Without that a fresh install fails on a peer conflict.
- **Only two plugins are listed.** `evidence.config.yaml` names `@evidence-dev/core-components` and `@evidence-dev/duckdb` and nothing else. A datasource that is listed but not installed fails the run.
- **Usage statistics are off.** Legacy sends anonymous usage statistics by default. Every Evidence command runs with `SEND_ANONYMOUS_USAGE_STATS=no`.
- **Frozen.** The versions move only in a change of their own, never as a side effect of another.

## Why

I picked this on 2026-12-23. I took the recommendation and gave no reason of my own. The recommendation's reasons:

- The trial worked. With the two pins, a fresh install needed no `--force`, the source step read the fake warehouse, and `evidence build` wrote a static site of three pages in about 20 seconds. The pages drew in a browser: a date picker, a button group, total cards with a comparison, a line chart, a heatmap, tabs, a table with bars and links, a page per artist and a calendar heatmap.
- It reads the DuckDB file where it is. The warehouse stays on my laptop, so the dashboard needs no server and no cloud warehouse.
- Evidence Core can't do that. By its docs it has no connector for a local DuckDB file and no static build. I didn't try it.

## Alternatives considered

- **Evidence Core:** the version that is maintained. Step 1 would need the warehouse on MotherDuck first, or another way to read the file, and the site would be a server, not a static site.

## Consequences

- The phase 4 spec's question on which Evidence is answered.
- Legacy Evidence is the version being replaced, so the pins are what keep it working. If an install ever needs `--force` or `--legacy-peer-deps`, or the override stops working, the work stops there and I decide.
- There is a fallback the trial proved. Parquet written from the marts by DuckDB 2.0.1 was read by DuckDB 1.4.2 with its types intact. Using it adds an export step, so it is a stop and a report, not a quiet switch.
- Python's `duckdb` and Node's `@duckdb/node-api` must stay on the same version. A test holds them together once the Evidence project is in `dashboard/`.
- A fresh install is 842 packages and 684 MB under `dashboard/node_modules/`, which is never committed.
- The source step copies the marts' rows into `dashboard/.evidence/`, and the build copies them into `dashboard/build/`. On the real warehouse those are real plays, so both folders are ignored by git before the first run.
- What the trial found, for whoever builds the pages:
  - The warehouse's path is read as relative to the source's folder. An absolute path fails.
  - Without `--strict`, a source whose every query failed still exits 0, and a source with no path opens an empty in-memory database. So the source step always runs with `--strict`.
  - A page per artist is built only if a link to it exists at build time. A link made by a query that uses an input is not seen.
  - The date picker is a day out with the browser in New Zealand time, so its start and end are not used as they come.
  - Types change on the way to the browser: a `DATE` arrives as a `TIMESTAMP` at midnight, and a `TIMESTAMPTZ` as a `TIMESTAMP` in UTC with the zone gone. So no page works out a day or an hour from `played_at`: both come from dbt.
  - A heatmap draws its axes in the order the rows arrive, and skips a cell with no row.
  - `evidence preview` downloads a package when run, so the built site is served another way.
- Not tried: the live-reload server, the site at a phone's width, any real data, and Evidence Core.
