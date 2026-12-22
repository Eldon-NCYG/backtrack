-- fct_plays must have exactly the plays of stg_plays, one row for each.
-- Any row returned here is a play the two disagree on, and fails the test: one that is in
-- fct_plays twice, one that is missing from it, or one that staging doesn't have.
--
-- fct_plays joins each play to its session. A join that matches a play to two rows
-- repeats the play, and every key test on the session side still passes, so the plays are
-- counted on both sides here, play by play.
--
-- A full outer join keeps the rows of both sides, matched or not, so a play only one side
-- has still comes back, with a null from the other side, which coalesce turns into a 0.
--
-- This returns the plays that differ and prints no count of plays: dbt's log says only
-- that the test failed.
with staged as (

    select
        user_id,
        played_at,
        track_id,
        count(*) as staged_rows
    from {{ ref('stg_plays') }}
    group by
        user_id,
        played_at,
        track_id

),

fact as (

    select
        user_id,
        played_at,
        track_id,
        count(*) as fact_rows
    from {{ ref('fct_plays') }}
    group by
        user_id,
        played_at,
        track_id

)

select
    coalesce(staged.user_id, fact.user_id) as user_id,
    coalesce(staged.played_at, fact.played_at) as played_at,
    coalesce(staged.track_id, fact.track_id) as track_id,
    coalesce(staged.staged_rows, 0) as staged_rows,
    coalesce(fact.fact_rows, 0) as fact_rows
from staged
full outer join fact
    on staged.user_id = fact.user_id
    and staged.played_at = fact.played_at
    and staged.track_id = fact.track_id
where coalesce(staged.staged_rows, 0) <> coalesce(fact.fact_rows, 0)
