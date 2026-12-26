-- Each row of mart_track_first_play must be the first counted play of its user and track
-- in fct_plays, and every user and track with a counted play must have a row. Any row
-- returned here is a pair that differs, and fails the test.
--
-- A song's first play is its first counted play (ADR 0035): a play that is not counted, a
-- skipped or a short one, is a row of fct_plays and is never a first play (ADR 0032).
--
-- The mart finds the first play by grouping: min(played_at), and arg_min for its day. This
-- test finds it another way, so the two don't share a mistake. It numbers each pair's
-- counted plays in time order and keeps the row numbered 1, whole: its played_at and its
-- date_nz together. Then it compares pair by pair.
--
-- It fails when the mart holds a pair's last play, or its first row of any kind, or a day
-- that is not the first play's own, when a pair with a counted play has no row, and when
-- a pair with no counted play has one. The mart's key and not_null tests pass in each of
-- those cases.
--
-- A full outer join keeps the pairs of both sides, so a pair only one side has still comes
-- back, with nulls from the other side. `is distinct from` is `<>` that treats a null as a
-- value: a null on one side and a time on the other differ.
--
-- This returns the pairs that differ. dbt's log says only that the test failed and how
-- many pairs it returned: no track and no time is printed.
--
-- Nothing here reads the clock or the session's time zone: two instants are compared as
-- they are, and two days as they are.
with numbered as (

    -- row_number() numbers the rows of each window from 1, in the window's order: here
    -- each user's counted plays of one track, oldest first.
    select
        user_id,
        track_id,
        played_at,
        date_nz,
        row_number() over (
            partition by
                user_id,
                track_id
            order by played_at
        ) as play_number
    from {{ ref('fct_plays') }}
    where is_counted

),

fact as (

    select
        user_id,
        track_id,
        played_at as first_played_at,
        date_nz as first_played_date_nz
    from numbered
    where play_number = 1

),

mart as (

    select
        user_id,
        track_id,
        first_played_at,
        first_played_date_nz
    from {{ ref('mart_track_first_play') }}

)

select
    coalesce(fact.user_id, mart.user_id) as user_id,
    coalesce(fact.track_id, mart.track_id) as track_id,
    fact.first_played_at as fact_first_played_at,
    mart.first_played_at as mart_first_played_at,
    fact.first_played_date_nz as fact_first_played_date_nz,
    mart.first_played_date_nz as mart_first_played_date_nz
from fact
full outer join mart
    on fact.user_id = mart.user_id
    and fact.track_id = mart.track_id
where fact.first_played_at is distinct from mart.first_played_at
    or fact.first_played_date_nz is distinct from mart.first_played_date_nz
