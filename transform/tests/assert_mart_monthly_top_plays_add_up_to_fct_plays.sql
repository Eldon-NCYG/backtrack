-- The plays in mart_monthly_top must add up to the rows of fct_plays, user by user.
-- Any row returned here is a user whose two totals differ, and fails the test.
--
-- The mart counts each play once, in the month its day falls in. So its `plays`, summed
-- over a user's months and tracks, is that user's row count in fct_plays. The mart finds
-- the month by joining each play to dim_date, and a join can lose a play, when its day is
-- not in the calendar, or repeat one, when a day is there twice. The mart's own key and
-- not_null tests pass either way. This is the test that notices.
--
-- It compares user by user, as the mart counts: one user's lost play and another's
-- repeated play would cancel out in one total for everyone.
--
-- A full outer join keeps the users of both sides, so a user only one side has still
-- comes back, with a null from the other side, which coalesce turns into a 0.
--
-- This returns the users that differ and prints no count of plays: dbt's log says only
-- that the test failed.
with fact as (

    select
        user_id,
        count(*) as fact_rows
    from {{ ref('fct_plays') }}
    group by user_id

),

mart as (

    select
        user_id,
        sum(plays) as mart_plays
    from {{ ref('mart_monthly_top') }}
    group by user_id

)

select
    coalesce(fact.user_id, mart.user_id) as user_id,
    coalesce(fact.fact_rows, 0) as fact_rows,
    coalesce(mart.mart_plays, 0) as mart_plays
from fact
full outer join mart
    on fact.user_id = mart.user_id
where coalesce(fact.fact_rows, 0) <> coalesce(mart.mart_plays, 0)
