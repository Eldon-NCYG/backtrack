# 0023: One rule picks the warehouse, and dbt asks the loader for it

- **Status:** accepted
- **Date:** 2026-12-20

## Context

Two tools now open the warehouse: the loader writes `raw.plays_api` and `raw.playlists_api`, and dbt reads them and builds on top. Only the loader knew which DuckDB file to use. Fake data has a warehouse of its own, `data/fake/listening.duckdb`, and real plays go to the file `WAREHOUSE` names (the phase 2 spec's load step and [architecture](../architecture.md) describe the split; no earlier ADR states it). The loader's rule, `choose_zone()` in `ingestion/load_api.py`, picks between them and refuses a path that isn't inside `data/`.

dbt needs to be told the file too. A **profile** is dbt's connection file: it says which database to open. A profile has one or more **targets**, named sets of connection settings, and a run uses one of them. For DuckDB the profile holds a file path and no secret ([dbt docs](https://docs.getdbt.com/docs/local/profiles.yml)).

The question: how do you keep test data out of production tables when two tools write to them?

## Decision

dbt asks the loader. `python -m ingestion.warehouse_path` runs the loader's own rule and prints the one file it picks, as an absolute path. `make build` runs it first, hands the answer to dbt in `DBT_DUCKDB_PATH`, then runs `dbt build --project-dir transform --profiles-dir transform`. `dbt build` runs every model and every test in dependency order: today, with no models yet, that is the tests on the two raw tables.

- **One rule.** The fake-or-real choice is written once, in Python. The printer applies the loader's guards too, so a refused `WAREHOUSE` stops the build before dbt starts.
- **One target.** `transform/profiles.yml` has one target, `warehouse`, and its `path` reads `DBT_DUCKDB_PATH`.
- **No default.** With the variable unset dbt fails instead of creating a stray database, so a bare `dbt build` outside make stops by design.
- **Absolute.** A relative `path` is resolved against the folder dbt is started from (checked on dbt-core 1.12.7 and dbt-duckdb 1.11.1, with the project, the profile and the working directory in three different folders; dbt-duckdb's README says the profile's folder). The printer hands dbt an absolute path, so the question doesn't arise.
- **The profile is committed.** It holds a path and no secret. A profile in `~/.dbt/` would break a fresh clone and CI.
- **Built first.** If the file doesn't exist, the printer stops with one line and make stops. With fake data the line is "No fake warehouse yet. Run `make fake`, then `make load FAKE=1`, first." and with a real one it is "No warehouse at WAREHOUSE yet. Run `make load` first." dbt-duckdb would otherwise create an empty database file.
- **Assign, then `&&`.** The Makefile sets the path in its own step and chains dbt with `&&`. `VAR="$(cmd)" program` runs the program even when `cmd` fails.
- **Quiet by default.** Anonymous usage stats are off in `dbt_project.yml`, and `store_failures` stays off so a failed test never writes rows into a table.

The raw tables are declared as **sources**, which is how dbt is told about tables it didn't build ([dbt docs](https://docs.getdbt.com/docs/build/sources)). Each has `not_null` tests on the columns the loader always fills, and a key test. A **data test** is a query that returns the rows that break a rule, and passes when it returns none. A generic test, such as `not_null`, is a ready-made one you attach to a column in YAML. A singular test is a `.sql` file in `transform/tests/` ([dbt docs](https://docs.getdbt.com/docs/build/data-tests)). The plays key is two columns (`source_file` and `position`), which the built-in `unique` test can't check, so it is a singular test. The playlist key is one column (`source_file`) and has a singular test of the same shape, so the two read alike.

## Why

I picked "dbt asks the loader" from three options on 2026-12-20. I took the recommendation and gave no reason of my own. The recommendation's reason: the rule that keeps fake data out of real tables exists once, and the loader's guards run for dbt too.

## Alternatives considered

- **Two dbt targets, `fake` and `real`:** the usual dbt idiom, and the profile shows both files. But the fake-or-real rule would be written twice, in Python and in make, and the loader's guards on the real path would not run for dbt. If the two copies drift, dbt builds in the wrong warehouse.
- **Run dbt from a Python wrapper:** dbt's Python API gives one rule too. But it is more code to keep, and `make build` would stop being a plain `dbt build` that can be explained in a line.

## Consequences

- About a second of Python start-up before each dbt run, for the printer.
- The profile alone doesn't show which file is used. You read the printer, or run it.
- A bare `dbt build` fails by design. Run `make build`.
- `make build` before any load is refused, and says what to run first.
- The warehouse file stays the loader's and dbt's shared meeting point, and there is still one writer at a time ([ADR 0002](0002-duckdb-as-warehouse.md)).
- Revisit when the MotherDuck target arrives at the end of phase 4: a cloud warehouse has no local file to ask for, and a second target may then earn its place.
- No model exists yet. `stg_plays` comes in step 3 of phase 2, and `make docs` comes with the first models.
