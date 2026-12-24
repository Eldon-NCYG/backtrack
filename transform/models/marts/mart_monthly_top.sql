-- mart_monthly_top: one row per track per user per New Zealand month.
--
-- This is a summary mart: a table counted from the star schema ahead of time, in the
-- shape one page of the dashboard reads. The facts and dimensions hold one row per thing
-- and can answer any question. This table answers one, "what did I play most each
-- month?", and holds the answer already counted and ranked. Nothing new is stored here:
-- every number can be counted again from fct_plays.
--
-- Only counted plays are counted: a play of 30 seconds or more that was not skipped, or
-- any play only the API has (ADR 0032, fct_plays.is_counted). Every track with a counted
-- play in a month has a row, not only the top few, and a track whose plays that month
-- were all skipped or short has none. The dashboard picks how many to show with a filter
-- on rank.
--
-- The month is dim_date's year_month, reached through the play's date_nz. So it is the
-- New Zealand month, the one the daily charts use, and it is never worked out from
-- played_at here: a play at five past midnight on 1 February in New Zealand is still on
-- 31 January in UTC.
--
-- There is a user_id: these are one user's plays (ADR 0025).
--
-- Nothing here reads the clock or the session's time zone.

with fact_plays as (

    -- The counted plays. The filter is here, before anything is counted, so every number
    -- below is a number of counted plays.
    select
        user_id,
        date_nz,
        track_id
    from {{ ref('fct_plays') }}
    where is_counted

),

calendar as (

    select
        date_day,
        year_month
    from {{ ref('dim_date') }}

),

counted as (

    -- One row per user, month and track, with how many counted plays it stands for.
    --
    -- The join gives each play its month. It is an inner join, which keeps a play only
    -- when its day is in the calendar. dim_date has every day from the first play to the
    -- last sync, so every play finds its day, and a foreign key test on fct_plays says
    -- so. When that test fails, dbt skips this model, so a whole build never counts a
    -- play that has no day.
    --
    -- A test of its own, assert_mart_monthly_top_plays_add_up_to_fct_plays, adds the
    -- counts back up to the counted plays of fct_plays. It guards this query. If a change
    -- here lost or repeated a play, with a different join or another filter, no test on
    -- this table's own columns would notice, and that one would.
    select
        fact_plays.user_id,
        calendar.year_month,
        fact_plays.track_id,
        -- count(*) is a bigint, and a month never needs one.
        cast(count(*) as integer) as plays
    from fact_plays
    inner join calendar
        on fact_plays.date_nz = calendar.date_day
    group by
        fact_plays.user_id,
        calendar.year_month,
        fact_plays.track_id

)

select
    user_id,
    year_month,
    track_id,
    plays,
    -- The track's place in the user's month, most played first. rank() gives tied tracks
    -- the same number and then skips: plays of 3, 2, 2 and 1 rank 1, 2, 2 and 4. So rank
    -- 4 says three tracks were played more. The other two ways to number rows say less.
    -- row_number() gives 1, 2, 3, 4: it puts one tied track above the other, by chance.
    -- dense_rank() gives 1, 2, 2, 3: it doesn't skip, so its 3 no longer says how many
    -- tracks came before. rank() is a bigint, like count(*), so it is cast.
    cast(rank() over (
        partition by
            user_id,
            year_month
        order by plays desc
    ) as integer) as rank
from counted
