-- fct_plays: one row per play.
--
-- This is the fact table at the middle of the star schema: one row for each thing that
-- happened, a play, carrying the IDs that point out at the tables describing it. track_id
-- finds the track in dim_track, album_id the album in dim_album, date_nz the day in
-- dim_date and session_id the session in fct_sessions. The dashboard counts rows of this
-- table and joins out for the names.
--
-- It has exactly the rows of stg_plays, which already holds one row per play, from the
-- API and the export together. This model adds the play's session from int_sessions and
-- says whether the play is counted, and leaves behind the two columns that say where the
-- row came from (fetched_at and source_file).
--
-- Not every row is counted. The export records a play of two seconds and a play that was
-- skipped, and the API lists neither, so a count of rows would jump on the day the
-- export ends. is_counted is true for the plays both sources would list, and every count
-- on the dashboard and in the other marts is a count of those rows (ADR 0032).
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
        source,
        ms_played,
        skipped,
        is_stream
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
    -- not through dim_track (ADR 0007). The export names an album and gives no ID, so a
    -- play only the export has has none.
    plays.album_id,
    sessions.session_id,
    -- Where the play was started from. These two describe the play and have no table of
    -- their own to point at, so they stay on the fact (a degenerate dimension).
    plays.context_type,
    plays.context_uri,
    plays.playlist_id,
    plays.source,
    -- What only the export says: how long the track played, whether it was skipped, and
    -- whether it played for 30 seconds or more. All three are null for a play only the
    -- API has.
    plays.ms_played,
    plays.skipped,
    plays.is_stream,
    -- Whether the play is counted (ADR 0032). A play the export has is counted when it
    -- ran for 30 seconds or more and was not skipped, which is the API's own rule for
    -- listing a play. A play only the API has is counted: the API listed it.
    --
    -- `skipped is not true` is true for false and for null: a record that doesn't say
    -- whether it was skipped is not taken as skipped. coalesce turns a null answer, from
    -- a record with no ms_played, into false, so the column is never null.
    case
        when plays.source = 'api' then true
        else coalesce(plays.is_stream and plays.skipped is not true, false)
    end as is_counted
from plays
-- A left join keeps every play whatever the other side holds, so a play can't drop out
-- here. int_sessions has a row for every play, so session_id is never null, and a
-- not_null test says so.
left join sessions
    on plays.user_id = sessions.user_id
    and plays.played_at = sessions.played_at
    and plays.track_id = sessions.track_id
