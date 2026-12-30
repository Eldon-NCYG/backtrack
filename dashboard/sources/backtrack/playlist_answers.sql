-- Whether the playlist answers have kept up with the plays. One row.
--
-- Each run of the sync asks Spotify for the details of every playlist its plays were
-- started from, and saves each answer. So a playlist that has an answer should have one
-- at least as new as the last play from it: the run that brought that play asked again.
--
-- dbt works that out, in mart_playlist_answers, where the answer's instant and the play's
-- are compared as they are. This query only puts its row into the page's words. It reads
-- no play, and it turns no instant into a day or an hour.
--
-- - answered is how many playlists were judged: the ones with both an answer and a play.
-- - behind is how many of them have an answer older than their own last play.
-- - last_answer_nz is the newest answer's time, the New Zealand text dbt staging made.
-- - last_play_nz is the day and the hour of the last play from one of those playlists,
--   from the day and the hour dbt gave that play.
--
-- The mart has one row per user. The site is one user's, and the sums and the newest
-- times below would cover more. With no row at all, or no judged playlist, there is still
-- one row here: two zeros and two nulls.
with answers as (
    select
        answered_playlists,
        behind_playlists,
        last_answer_at,
        last_answer_at_nz,
        last_play_at,
        last_play_date_nz,
        last_play_hour_nz
    from marts.mart_playlist_answers
),

summed as (
    select
        coalesce(sum(answered_playlists), 0) as answered,
        coalesce(sum(behind_playlists), 0) as behind,
        arg_max(last_answer_at_nz, last_answer_at) as last_answer_nz,
        arg_max(last_play_date_nz, last_play_at) as last_date_nz,
        arg_max(last_play_hour_nz, last_play_at) as last_hour_nz
    from answers
)

select
    cast(answered as integer) as answered,
    cast(behind as integer) as behind,
    last_answer_nz,
    strftime(last_date_nz, '%-d %B %Y')
        || ', between '
        || lpad(cast(last_hour_nz as varchar), 2, '0')
        || ':00 and '
        || lpad(cast(last_hour_nz + 1 as varchar), 2, '0')
        || ':00' as last_play_nz
from summed
