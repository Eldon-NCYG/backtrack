-- Whether the playlist answers have kept up with the plays. One row.
--
-- Each run of the sync asks Spotify for the details of every playlist its plays were
-- started from, and saves each answer. dim_playlist keeps when a playlist's latest answer
-- was fetched. So a playlist that has an answer should have one at least as new as its
-- last play: the run that brought that play asked again.
--
-- Only playlists that have had an answer are judged. A playlist Spotify made never gets
-- one, so a play from it says nothing about whether answers are still being saved.
--
-- The two are compared on a New Zealand clock, by the hour, with what dbt made. A play
-- has its day and its hour (date_nz, hour_nz), and an answer has its time as text
-- (last_fetched_at_nz), which is read back here into a time of that clock. No source
-- query reads a play's own instant, and none turns an instant into a day or an hour. So
-- an answer saved in the same hour as the play, before it, is not told apart from one
-- saved after it.
--
-- - answered is how many playlists have an answer. Each has a play: dim_playlist holds
--   only playlists played from.
-- - behind is how many of them have an answer from before the hour of their own last
--   play. Any play counts for this, a skipped or a short one too: the sync asks about its
--   playlist all the same.
-- - last_answer_nz is the newest answer's time, the New Zealand text dbt staging made.
-- - last_play_nz is the day and the hour of the last play from one of those playlists.
--
-- With no answered playlist there is still one row: two zeros and two nulls.
with answered as (
    select
        playlist_id,
        last_fetched_at,
        last_fetched_at_nz,
        strptime(last_fetched_at_nz, '%-d %B %Y, %H:%M') as answered_on_the_clock
    from marts.dim_playlist
    where last_fetched_at is not null
),

last_plays as (
    -- The start of the hour of each playlist's last play, on the same clock.
    select
        playlist_id,
        max(cast(date_nz as timestamp) + to_hours(cast(hour_nz as integer))) as last_hour
    from marts.fct_plays
    where playlist_id is not null
    group by playlist_id
),

judged as (
    select
        answered.last_fetched_at,
        answered.last_fetched_at_nz,
        last_plays.last_hour,
        answered.answered_on_the_clock < last_plays.last_hour as is_behind
    from answered
    inner join last_plays
        on answered.playlist_id = last_plays.playlist_id
),

summed as (
    select
        count(*) as answered,
        count(*) filter (where is_behind) as behind,
        arg_max(last_fetched_at_nz, last_fetched_at) as last_answer_nz,
        max(last_hour) as last_hour
    from judged
)

select
    cast(answered as integer) as answered,
    cast(behind as integer) as behind,
    last_answer_nz,
    strftime(last_hour, '%-d %B %Y')
        || ', between '
        || lpad(cast(hour(last_hour) as varchar), 2, '0')
        || ':00 and '
        || lpad(cast(hour(last_hour) + 1 as varchar), 2, '0')
        || ':00' as last_play_nz
from summed
