-- fct_plays: one row per play.
--
-- This is the fact table at the middle of the star schema: one row for each thing that
-- happened, a play, carrying the IDs that point out at the tables describing it. track_id
-- finds the track in dim_track, album_id the album in dim_album, date_nz the day in
-- dim_date and session_id the session in fct_sessions. The dashboard counts rows of this
-- table and joins out for the names.
--
-- It has exactly the rows of stg_plays, which already holds one row per play. This model
-- adds the play's session from int_sessions and leaves behind the two columns that say
-- where the row came from (fetched_at and source_file).
--
-- A join can repeat a row without any key test on the other side noticing: two session
-- rows for one play would make two rows here. So a test of its own,
-- assert_fct_plays_has_the_rows_of_stg_plays, compares this table with stg_plays play by
-- play.
--
-- There is no play_id. The key is the play's own three columns, as in stg_plays, because
-- nothing joins to a play by its key.
--
-- Nothing here reads the clock or the session's time zone.

with plays as (

    select
        user_id,
        played_at,
        date_nz,
        track_id,
        album_id,
        context_type,
        context_uri,
        playlist_id,
        source
    from {{ ref('stg_plays') }}

),

sessions as (

    select
        user_id,
        played_at,
        track_id,
        session_id
    from {{ ref('int_sessions') }}

)

select
    plays.user_id,
    plays.played_at,
    plays.date_nz,
    plays.track_id,
    -- The album the play was on, as the play itself says. It joins straight to dim_album,
    -- not through dim_track (ADR 0007).
    plays.album_id,
    sessions.session_id,
    -- Where the play was started from. These two describe the play and have no table of
    -- their own to point at, so they stay on the fact (a degenerate dimension).
    plays.context_type,
    plays.context_uri,
    plays.playlist_id,
    plays.source
from plays
-- A left join keeps every play whatever the other side holds, so a play can't drop out
-- here. int_sessions has a row for every play, so session_id is never null, and a
-- not_null test says so.
left join sessions
    on plays.user_id = sessions.user_id
    and plays.played_at = sessions.played_at
    and plays.track_id = sessions.track_id
