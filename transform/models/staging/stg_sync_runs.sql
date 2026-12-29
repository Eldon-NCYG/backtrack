-- stg_sync_runs: one row per saved response of the sync.
--
-- Every run of the sync saves what Spotify answered as one file, even when the answer
-- held no plays. raw.responses_api has a row for each of those files, so this model has
-- one row for each time the sync ran and saved something. A run that failed saved
-- nothing and has no row: only AWS knows about it.
--
-- raw.plays_api can't say this. It has a row per play, and a run is not a fact about a
-- play. A run with nothing new gets the last 50 plays again and is in it 50 times, and an
-- empty response, which an account with no recent plays gets, is not in it at all.
--
-- This model adds the New Zealand reading of two instants, and nothing else:
--
-- - date_nz, the New Zealand day the response was fetched on, made the way stg_plays
--   makes a play's day, and loaded_date_nz, the day of the load, made the same way.
-- - fetched_at_nz and loaded_at_nz, the fetch and the load as text, for the dashboard to
--   show as they are (macros/nz_text.sql). A page never turns an instant into a day or
--   an hour itself.
--
-- There is a user_id: these are one user's sync runs (ADR 0025).

with source as (

    select
        user_id,
        fetched_at,
        source_file,
        plays,
        loaded_at
    from {{ source('raw', 'responses_api') }}

)

select
    user_id,
    source_file,
    -- When the sync fetched the response. An instant, unchanged from raw.
    fetched_at,
    -- `at time zone` names the zone the day is read in. A plain cast(fetched_at as date)
    -- would use the session's time zone, which is UTC in CI and Auckland on the laptop.
    cast(fetched_at at time zone 'Pacific/Auckland' as date) as date_nz,
    {{ nz_text('fetched_at') }} as fetched_at_nz,
    -- How many plays the response held. 0 for an empty one.
    plays,
    -- When `make load` built the raw row: the same instant on every row of one load.
    loaded_at,
    {{ nz_text('loaded_at') }} as loaded_at_nz,
    -- The load's New Zealand day, which mart_sync_days ends on.
    cast(loaded_at at time zone 'Pacific/Auckland' as date) as loaded_date_nz
from source
