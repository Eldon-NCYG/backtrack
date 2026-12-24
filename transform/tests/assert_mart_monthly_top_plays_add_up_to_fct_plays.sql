-- The plays in mart_monthly_top must add up to the counted plays of fct_plays, user by
-- user. Any row returned here is a user whose two totals differ, and fails the test.
--
-- The mart counts each counted play once, in the month its day falls in (ADR 0032: a
-- play that is not counted, a skipped or a short one, is in fct_plays and in no count).
-- So its `plays`, summed over a user's months and tracks, is the number of that user's
-- rows in fct_plays where is_counted is true. The mart finds the month by joining each
-- play to dim_date, and a join can lose a play, when its day is not in the calendar, or
-- repeat one, when a day is there twice. The mart's own key and not_null tests pass
-- either way.
--
-- In a whole `dbt build`, this is not the test that catches those two. A play whose day
-- is missing from dim_date fails the relationships test from fct_plays.date_nz first. A
-- day that is in dim_date twice fails dim_date's unique test first. Either way dbt then
-- skips mart_monthly_top and every test on it, this one included.
--
-- This test fails by itself in two cases. One is when the mart is built alone, with
-- `dbt build --select mart_monthly_top`, which runs none of those other tests. The other
-- is when the mart's own query changes so that it loses or repeats a play, with a
-- different join or a filter, while the tables it reads are fine. On a build that
-- passes, this test passing is the proof that the totals hold.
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

    -- `filter (where ...)` counts the counted rows only, and still gives a user whose
    -- plays are all uncounted a row, with 0.
    select
        user_id,
        count(*) filter (where is_counted) as fact_rows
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
