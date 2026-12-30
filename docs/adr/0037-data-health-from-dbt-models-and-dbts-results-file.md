# 0037: The sync's runs and gaps are dbt models, and the dashboard reads dbt's results file

- **Status:** accepted
- **Date:** 2026-12-28

## Context

The Data health page has to answer four questions ([dashboard plan](../../dashboard/README.md)): did the sync keep up, could plays have been lost, are playlist answers still being saved, and did the last dbt build pass. Until now the page held one check, of the site's rows against the marts.

Nothing in the warehouse could answer the first two:

- **The sync's runs were not counted anywhere.** `raw.plays_api` has one row per play in a response, and a run is not a fact about a play. A quiet evening does fill it: every run asks for the last 50 plays ([ADR 0006](0006-sync-keeps-no-cursor.md)), so a run with nothing new gets the same 50 again. But a response with no plays, which an account with no recent plays gets, has no row there at all. Only a table with one row per response counts a run whatever it held, an empty one included.
- **The possible gaps were only printed.** `make load` works them out in Python (`possible_gaps` in `ingestion/api/load_api.py`) and prints them. No table holds them, so no page could list them.

The fourth had a different problem. dbt writes how each model and test ended into a file, `transform/target/run_results.json`, when a run finishes. It writes them into no table. And every source query of the dashboard reads the `marts` schema and nothing else: a test holds them to it.

Two rules were in the way of the times the page shows. Timestamps become New Zealand time in dbt staging only, and a page never works a day or an hour out of an instant: a browser in another time zone would get it wrong.

## Decision

**1. A new raw table, `raw.responses_api`, with one row per saved plays response.** `make load` builds it beside `raw.plays_api`, from the same files, in the same run: the user, the fetch time, the file, how many plays the response held, and the load time. An empty response is a row with zero plays. Like the other raw tables it is rebuilt whole on every load, and it carries `user_id`. `raw.plays_api` is not changed: its rows, its key and its columns are as they were.

**2. The runs, the gaps and the days are dbt models.**

- `stg_sync_runs` (staging): one row per saved response, with its New Zealand day and its times as New Zealand text.
- `stg_response_plays` (staging): one row per play in a response, every copy, for the gap rule to read.
- `fct_sync_runs` (marts): one row per run.
- `fct_possible_gaps` (marts): one row per possible gap, with the run before it, the run that found it, and whether the export fills it.
- `mart_sync_days` (marts): one row per user per day, from the first day of `dim_date` to the New Zealand day of the last load, with the runs that day, the runs expected and whether the day is short.
- `mart_playlist_answers` (marts): one row per user, with whether the playlist answers have kept up with the plays.

`mart_sync_days` counts its own days, because `dim_date` ends on the day of the last sync that held a play. When the sync stops, no later day is in `dim_date`, and those are the days with no run. So this table ends on the day of the load, and the days since the last run are in it, each with a zero, and each but the load's is short. `dim_date` is not changed.

The gap rule in `fct_possible_gaps` is the loader's rule, written again in SQL: a run that is not the first, brought back a full page of plays, and had seen none of them before. A test runs both on the same crafted syncs and on the fake warehouse and fails when they differ. `make load` still prints its lines. A gap is filled by the export when the export's last play is at or after the run that found it.

A playlist a user has an answer for is behind when that answer is older than the user's last play from it. `mart_playlist_answers` compares the two instants, and hands the page the verdict, the answer's time as staging's text and the play's New Zealand day and hour.

All six carry `user_id`, as the tables about my listening do ([ADR 0025](0025-listening-tables-carry-user-id.md)): a run is something one user's sync did.

**3. The schedule's numbers are dbt vars, in `transform/dbt_project.yml`.** A whole day has 36 runs ([ADR 0018](0018-sync-pauses-from-2-to-8-am.md)), counted from 2026-12-16, the first whole day under that schedule. A day before it shows its count and gets no verdict. The day of the load gets none either: it was not over. Every day between is judged, the day the sync stopped included. The page size the gap rule needs, 50, is a var too, and a test holds it equal to the loader's.

**4. One source query reads dbt's results file, and it is the only one that reads anything but `marts`.** `dashboard/sources/backtrack/build_results.sql` reads `transform/target/run_results.json` with DuckDB's own JSON reader, `read_json`. It names the three fields it takes: when the file was written, and each result's ID and status. The reader leaves the rest unread, so dbt's messages, the SQL it ran and its paths never reach the site. A message can quote a value from a row.

The test that holds source queries to `marts` allows exactly this: that one query, by its file name, reading that one path with that one function and those fields, once. Another file, a pattern, a list, another reader, the same read in another query, or any file read on a page still fails it.

**5. The site never says a build passed when it can't know.** Before it builds, `make dashboard-build` looks at the file (`dashboard/build_results_check.py`). When it is missing, empty, half written, not dbt's, or the results of anything but a whole `dbt build`, the build stops, says to run `make build`, and leaves no site. It stops the same way when the build was stopped part way. dbt stopped with Ctrl-C still writes the file, with a result for each model and test that had finished and nothing for the rest: every result in it a pass. So the look holds the file against the manifest, `transform/target/manifest.json`, which dbt writes at the start of every run and which lists every model and test of the project. The two must be of one run, and every model and test the manifest lists must have a result. A file from a build that failed is a whole file: the site is built and says the build failed.

A build that dbt could not start stops it as well. When a model doesn't compile, dbt stops before it runs anything and writes no results, so the file of the build before is still there, whole and all passes. So `make build` removes that one file just before it starts dbt, and the look then finds none. When `make build` stops earlier, because there is no warehouse to build, nothing was built and the file stays.

A load that no build followed stops it too. `make load` stamps every raw row with the time it was loaded, and the marts and dbt's results are of the rows before that load until `make build` runs. The marts can't say so: they only change when a build runs. So the look, which is Python and not a source query, opens the warehouse read-only, reads the newest load time in the raw tables, and stops when that is not before the time the results file was written. The page judges none of this. By the time there is a site, the build behind it was a whole one that finished after the last load.

**6. New Zealand text is made in dbt staging, with one exception.** A macro, `nz_text`, writes an instant as text on a New Zealand clock, such as `5 December 2026, 08:17`. Staging uses it for a run's fetch time, the load time, and a playlist's last answer (`last_fetched_at_nz`, one new column on `stg_playlists` and `dim_playlist`, with their rows and keys unchanged). The results file's time is in no table, so staging can't reach it. Its source query makes the text itself, the same way, with the zone named. It is the single exception, and a test fails if any other source query names a time zone.

## Why

- **The warehouse should be able to say what the sync did.** An empty response records that the sync ran and found nothing ([ADR 0006](0006-sync-keeps-no-cursor.md) keeps it for that reason). A table of responses makes that countable without changing what a row of `raw.plays_api` is.
- **Logic belongs in dbt, where it is tested and where the time zone is handled once.** The gap rule compares each run with the one before it and with every earlier copy of a play. That is logic across rows, so it is a mart and not a page's query, and its times are made text in staging like every other.
- **dbt's results can't be in a table that the same build made.** dbt finishes writing the file after its last test. Whatever puts the results in the warehouse has to run after dbt, outside it. Reading the file where the site is built is the shortest way, and it needs no new package: the DuckDB that Evidence already uses reads JSON.
- **A narrow exception is safer than a loose rule.** The marts-only rule is what keeps raw rows off the site. So the exception is one file, one function and three fields, held by the same test.
- **A missing answer should stop the build, not read as good news.** With no file the page would have nothing to show, and "no failed test" would look like a pass.

## Alternatives considered

- **Count runs from `raw.plays_api`.** No new table, and the count would be right as long as every response held a play. But an empty response has no row there, so that run would go missing, and every count of runs would have to be dug out of rows about plays.
- **A row of nulls in `raw.plays_api` for an empty response.** It would change what one row of that table is, and its key. Every model that reads it would have to filter the row out.
- **Ask AWS how often the function ran.** It would count failed runs too. But the build would need cloud credentials, and the warehouse would no longer be built from the raw zone alone.
- **The loader writes a table of gaps.** The rule would stay in one place, in Python. But a raw table should hold what was delivered, not a judgement about it, and the run times would still need dbt to become New Zealand text.
- **An intermediate model for the gap rule.** Only one mart reads it, so it would be a second name for the same rows.
- **A seed for the schedule's numbers.** A seed is a table for values a query joins to. Three numbers that models and a test read fit a var better.
- **Evidence's JavaScript source for the results file.** A fourth package at an exact version, for what one function of the installed DuckDB already does.
- **Load the results into a raw table after `make build`.** The marts would have to be built again to model them, and that build would write new results.
- **A dbt `on-run-end` hook that writes the results to a table.** dbt would stay the only writer. But a build that stops before the hook leaves the last build's rows, with nothing to say they are stale, and the hook is more to maintain than one source query.
- **Compare a playlist's answer with its last play in a source query.** No model more. But the query would read a play's own instant, which no source query does, and comparing by the hour from the play's day and hour would miss an answer saved in the same hour, before the play.
- **End the days where `dim_date` ends.** The first version did. But a sync that has stopped then hides every day since: the runs tile read as whole and no day was short, in the one case the page is for.
- **Make `dim_date` run on to the day of the load.** One calendar for all. But every page counts its periods back from the last day of `dim_date`, so every period on every page would move.
- **The page says when the results are older than the last load.** The first version did, from the load time in `marts.fct_sync_runs`. But that table only changes when a build runs, so it never saw a load no build followed, which was the case it was for. The check moved to the look, which reads the raw tables.
- **Count the results, or trust dbt's exit status.** A stopped build's count is only wrong against a list of what should have run, and that list is the manifest. dbt's exit status is gone by the time the site is built.
- **Have the look compile the project again.** It would find a model that doesn't compile. But it would take dbt's own start-up time on every site build, to learn what `make build` already knew.
- **Convert the results file's time on the page.** The browser would do it in its own time zone.
- **A results file for each warehouse.** Fake and real builds share `transform/target/`. Keeping two would change where dbt writes, for a limit one sentence covers: after a fake build, run `make build` again before building the real site.

## Consequences

- `make load` prints two more lines: the new table's row count and its fetch-time range. It prints nothing more about plays.
- The build is 24 models and 183 tests: `PASS=207`. It was 18 models and 130 tests.
- `stg_playlists` and `dim_playlist` each have one more column, `last_fetched_at_nz`.
- No source query reads a play's own instant, and that rule stands: the playlist check's comparison is in dbt, and its source query reads one mart.
- The lists of tables that carry `user_id`, in `CLAUDE.md`, the data model and ADR 0025, gain the six new models.
- The sync is judged "as of the last load": nothing on a static site knows the time now. The fake data is weeks old when it is loaded, so on a fake build the sync reads as late. Its last 30 days show no run either. That is the rule working, not a fault.
- A run that failed saved nothing, so it is not counted. A short day says a run is missing, not why.
- Fake and real builds share one results file, and nothing tells the two apart. A build of the other warehouse that finished after this one's last load is taken for this one's. So after a fake build, run `make build` again before building the real site. This limit is stated, not caught.
- After `make load`, `make dashboard-build` stops until `make build` has run. `make all` runs both, and so does `make dashboard REFRESH=1`.
- Only `make build` removes the old results file. dbt run by hand, without `make`, leaves it there when a model doesn't compile, and nothing catches that.
- `dbt compile`, `dbt test` and a build of part of the project write the same file, and every dbt command writes the manifest again under its own run. After any of them `make dashboard-build` stops until `make build` has run.
- If dbt renames a status, the query counts the new word as a failure, never as a pass.
- Every page reads the results, not only Data health: each shows a warning when the last build had a failure, and links to Data health.
