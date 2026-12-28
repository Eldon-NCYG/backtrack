-- mart_playlist_answers: one row per user, whether the playlist answers have kept up.
--
-- Each run of the sync asks Spotify for the details of every playlist its plays were
-- started from, and saves each answer. stg_playlists keeps when a user's latest answer
-- for a playlist was fetched (last_fetched_at). So a playlist that has an answer should
-- have one at least as new as the user's last play from it: the run that brought that
-- play asked again. An answer older than that play says the answers stopped being saved.
--
-- Only a playlist the user has an answer for is judged. A playlist Spotify made never
-- gets one, so a play from it says nothing about whether answers are still being saved.
-- An answer saved for another user is not this user's: each user's sync asks for itself.
--
-- The answer and the play are compared as the two instants they are, here, where both
-- are at hand. Any play counts, a skipped or a short one too: the sync asks about its
-- playlist all the same. The dashboard's Data health page shows the verdict and the two
-- times beside it. It is handed the answer's time as the New Zealand text staging made
-- and the play's as the New Zealand day and hour fct_plays carries, so no instant is
-- turned into a day or an hour after staging, and this model names no time zone.
--
-- Every user with a play has a row. One with no judged playlist has two zeros, and
-- nulls where the verdict and the times would be.
--
-- There is a user_id: these are one user's answers and plays (ADR 0025).

with plays as (

    select
        user_id,
        playlist_id,
        played_at,
        date_nz,
        hour_nz
    from {{ ref('fct_plays') }}

),

answers as (

    select
        user_id,
        playlist_id,
        last_fetched_at,
        last_fetched_at_nz
    from {{ ref('stg_playlists') }}

),

users as (

    select distinct user_id
    from plays

),

last_plays as (

    -- Each user's last play from each playlist. row_number() numbers a playlist's plays
    -- from the newest, and qualify keeps number 1, as in macros/keep_newest_copy.sql. Two
    -- plays at the same instant have the same day and hour, so either will do.
    select
        user_id,
        playlist_id,
        played_at as last_play_at,
        date_nz as last_play_date_nz,
        hour_nz as last_play_hour_nz
    from plays
    where playlist_id is not null
    qualify row_number() over (
        partition by
            user_id,
            playlist_id
        order by played_at desc
    ) = 1

),

judged as (

    -- An inner join keeps a playlist only when the user has both a play from it and an
    -- answer for it.
    select
        last_plays.user_id,
        answers.last_fetched_at,
        answers.last_fetched_at_nz,
        last_plays.last_play_at,
        last_plays.last_play_date_nz,
        last_plays.last_play_hour_nz,
        -- Strictly older: an answer fetched at the very instant of the play has kept up.
        answers.last_fetched_at < last_plays.last_play_at as is_behind
    from last_plays
    inner join answers
        on
            last_plays.user_id = answers.user_id
            and last_plays.playlist_id = answers.playlist_id

),

summed as (

    -- arg_max(a, b) gives the a of the row with the greatest b: here the text of the
    -- newest answer, and the day and hour of the newest play.
    select
        user_id,
        count(*) as answered_playlists,
        count(*) filter (where is_behind) as behind_playlists,
        max(last_fetched_at) as last_answer_at,
        arg_max(last_fetched_at_nz, last_fetched_at) as last_answer_at_nz,
        max(last_play_at) as last_play_at,
        arg_max(last_play_date_nz, last_play_at) as last_play_date_nz,
        arg_max(last_play_hour_nz, last_play_at) as last_play_hour_nz
    from judged
    group by user_id

)

select
    users.user_id,
    -- How many playlists were judged, and how many of them have an answer older than the
    -- user's last play from them. A user with none judged has no row in `summed`, and
    -- coalesce makes the two counts zero.
    cast(coalesce(summed.answered_playlists, 0) as integer) as answered_playlists,
    cast(coalesce(summed.behind_playlists, 0) as integer) as behind_playlists,
    -- The verdict. Null when no playlist was judged: there is nothing to say.
    summed.behind_playlists > 0 as is_behind,
    -- The newest answer among the judged playlists, as an instant and as staging's text.
    summed.last_answer_at,
    summed.last_answer_at_nz,
    -- The newest play from a judged playlist, as an instant and as its day and hour.
    summed.last_play_at,
    summed.last_play_date_nz,
    summed.last_play_hour_nz
from users
left join summed
    on users.user_id = summed.user_id
