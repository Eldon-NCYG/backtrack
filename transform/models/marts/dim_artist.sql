-- dim_artist: one row per artist.
--
-- An artist has no staging model of its own. It is only an ID and a name on a credit, in
-- stg_track_artists or stg_album_artists. This model is where those credits become one
-- row per artist: everyone credited on a track or on an album, once (ADR 0009). The
-- album's list matters: a compilation's "Various Artists" is on no track.
--
-- An artist is on many credits, and the name can differ between them, since each credit
-- was fetched at its own time. The name kept is the one on the credit fetched last.
--
-- A credit read from a track lookup's answer has no fetch time (ADR 0033). It comes after
-- every credit that has one, so the API's name for an artist wins over a lookup's, as the
-- API's copy of a track does. `nulls last` says so: without it the order of a null would
-- be DuckDB's default, which a setting can change.
--
-- Credits tie on fetched_at all the time: one play credits an artist on the track and on
-- its album, in the same response. With nothing to break the tie, DuckDB could pick
-- either row, and the name could change from one build to the next. So the order below
-- goes on until only one credit can come first:
--
--   1. the credit fetched last, and any credit with a fetch time before one without
--   2. a track's credit before an album's
--   3. the credit on the track, or the album, with the highest ID
--   4. the highest name
--
-- Steps 1 to 3 already leave one credit, because an artist is on a track or an album
-- once (staging's key tests). Step 4 is there so the answer never depends on row order
-- even if that test has failed.
--
-- There is no user_id: an artist is the same artist whoever listens (ADR 0025).

with track_credits as (

    select
        artist_id,
        artist_name,
        fetched_at,
        -- Which list the credit is from, as a number to sort on: a track's credit beats
        -- an album's.
        2 as list_rank,
        track_id as parent_id
    from {{ ref('stg_track_artists') }}

),

album_credits as (

    select
        artist_id,
        artist_name,
        fetched_at,
        1 as list_rank,
        album_id as parent_id
    from {{ ref('stg_album_artists') }}

),

credits as (

    -- union all stacks the two lists into one. Plain union would also remove rows that
    -- are the same in every column, which is extra work for no gain here.
    select
        artist_id,
        artist_name,
        fetched_at,
        list_rank,
        parent_id
    from track_credits

    union all

    select
        artist_id,
        artist_name,
        fetched_at,
        list_rank,
        parent_id
    from album_credits

),

newest as (

    -- row_number() numbers each artist's credits in the order above, and qualify keeps
    -- number 1: the same pattern as the keep_newest_copy macro in staging, with this
    -- model's own tie-breaks. The macro's are source_file and position, which a credit
    -- doesn't carry.
    select
        artist_id,
        artist_name
    from credits
    qualify row_number() over (
        partition by
            artist_id
        order by
            fetched_at desc nulls last,
            list_rank desc,
            parent_id desc,
            artist_name desc
    ) = 1

)

select
    artist_id,
    artist_name
from newest
