-- The last dbt build's results: one row for each model and each test dbt ran, with how
-- it ended. The Data health page counts them, names the ones that failed or warned, and
-- says when the build finished. Every page reads them to warn when the build failed.
--
-- This is the one source query that reads something other than the marts (ADR 0037).
-- dbt writes how each model and test ended into a file, transform/target/run_results.json,
-- when a run finishes, and into no table. So the file itself is read here, with DuckDB's
-- own JSON reader, when the site is built. The path is written from dashboard/, the
-- folder Evidence runs in. A test holds this query to that one file and that one
-- function, and every other source query to the marts alone.
--
-- Only three things are taken from the file: when it was written, and each result's ID
-- and status. `columns` names them, and the reader leaves everything else unread. So
-- dbt's messages, the SQL it ran and the paths it wrote never reach the site: a message
-- can quote a value from a row.
--
-- A result's ID is like `test.backtrack.not_null_fct_plays_track_id.1a2b3c`: what it is,
-- the project, its name, and for some tests a hash. The first part is kept as `kind` and
-- the third as `name`.
--
-- `outcome` puts dbt's statuses in four groups. `success` (a model) and `pass` (a test)
-- passed. `warn` warned, and `skipped` was skipped because something before it failed.
-- Anything else failed: `error`, `fail`, and any status this query doesn't know, so a
-- new word from a later dbt is never counted as a pass.
--
-- It is also the one source query that turns an instant into New Zealand time. Every
-- other time on the page was made text by dbt staging. The file's time is in no table,
-- so it is made text here, the same way: the zone is named, and the text is what a New
-- Zealand clock showed.
--
-- is_older_than_load says the file was written before the warehouse was last loaded: the
-- results are of an earlier build, not of one on the rows the site shows. It is true
-- too when either time is missing, since then nothing says the results belong here. The
-- two instants are compared as they are, with no time zone in it.
with results_file as (
    select
        cast(metadata.generated_at as timestamptz) as finished_at,
        unnest(results) as result
    from read_json(
        '../transform/target/run_results.json',
        columns = {
            'metadata': 'struct(generated_at varchar)',
            'results': 'struct(unique_id varchar, status varchar)[]'
        }
    )
),

last_load as (
    select max(loaded_at) as loaded_at
    from marts.fct_sync_runs
),

named as (
    select
        split_part(result.unique_id, '.', 1) as kind,
        split_part(result.unique_id, '.', 3) as name,
        result.status as status,
        finished_at
    from results_file
)

select
    named.kind,
    named.name,
    named.status,
    case
        when named.status in ('success', 'pass') then 'passed'
        when named.status = 'warn' then 'warned'
        when named.status = 'skipped' then 'skipped'
        else 'failed'
    end as outcome,
    strftime(named.finished_at at time zone 'Pacific/Auckland', '%-d %B %Y, %H:%M')
        as finished_at_nz,
    coalesce(named.finished_at < last_load.loaded_at, true) as is_older_than_load
from named
cross join last_load
