-- dim_playlist: one row per playlist played from.
--
-- A dimension describes the things a fact points at. fct_plays carries a playlist_id for
-- every play that was started from a playlist, and this table says what that playlist
-- is: its name, its owner, its cover.
--
-- The rows come from the plays and the details from the answers (ADR 0010). Most
-- dimensions here take their rows from what describes the thing: dim_track has the rows
-- of stg_tracks. This one takes them from the fact's side, every playlist_id in
-- stg_plays, because the describing side has gaps: a playlist made by Spotify can't be
-- read, so the sync never saves an answer for it. Built from the answers, the table
-- would lack that playlist and its plays would point at nothing. Built from the plays,
-- every playlist a play names has a row, and one with no answer has a row of nulls.
--
-- It is a type 1 dimension: the latest answer overwrites the details, and no history is
-- kept. A renamed playlist shows its new name on every play, old and new. The other
-- kind, type 2, keeps a row for each version with the dates it held. The raw zone has
-- every answer, so that can still be built later.
--
-- There is no user_id: a playlist is the same playlist whoever plays from it (ADR 0025).

with plays as (

    select playlist_id
    from {{ ref('stg_plays') }}

),

played_from as (

    -- Every playlist a play was started from, once. `distinct` drops the repeats: a
    -- playlist played from fifty times is one row. Most plays weren't started from a
    -- playlist and have a null here, and they are left out.
    select distinct playlist_id
    from plays
    where playlist_id is not null

),

answers as (

    select
        user_id,
        playlist_id,
        playlist_name,
        description,
        owner_name,
        is_public,
        is_collaborative,
        image_url,
        last_fetched_at,
        last_fetched_at_nz
    from {{ ref('stg_playlists') }}

),

latest_answers as (

    -- stg_playlists has one row per user and playlist, and this table has one per
    -- playlist. So when two users each have an answer for the same playlist, one is kept:
    -- the one fetched last, and of two fetched at the same instant the lower user_id's.
    -- Without this step the join below would give that playlist two rows.
    --
    -- row_number() and qualify work as they do in macros/keep_newest_copy.sql.
    select
        playlist_id,
        playlist_name,
        description,
        owner_name,
        is_public,
        is_collaborative,
        image_url,
        last_fetched_at,
        last_fetched_at_nz
    from answers
    qualify row_number() over (
        partition by playlist_id
        order by
            last_fetched_at desc,
            user_id
    ) = 1

)

select
    played_from.playlist_id,
    latest_answers.playlist_name,
    -- As delivered: an empty string stays empty and a null stays null. A null is also
    -- what a playlist with no answer has, here and in every column below.
    latest_answers.description,
    latest_answers.owner_name,
    latest_answers.is_public,
    latest_answers.is_collaborative,
    latest_answers.image_url,
    -- When the details were last fetched. Null says the playlist never got an answer.
    latest_answers.last_fetched_at,
    -- The same instant as New Zealand time, in text, as stg_playlists wrote it out. It is
    -- carried, not worked out again: this model names no time zone.
    latest_answers.last_fetched_at_nz
from played_from
-- A left join keeps every row of the left side, matched or not. So a playlist with no
-- answer keeps its row, with nulls where the details would be. An inner join would drop
-- it. A playlist with an answer and no play is on the right side only, and has no row.
left join latest_answers
    on played_from.playlist_id = latest_answers.playlist_id
