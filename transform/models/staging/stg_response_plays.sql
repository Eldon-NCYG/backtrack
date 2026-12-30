-- stg_response_plays: one row per play per saved response.
--
-- raw.plays_api holds a play once for every response it was in. stg_plays keeps one copy
-- of each play and drops the rows it can't read. This model keeps every copy and every
-- row, and only the columns that say which play is in which response.
--
-- It is here for one question: was a play in a response already in an earlier one? The
-- possible gaps are worked out from that (fct_possible_gaps), by the same rule `make
-- load` uses to print them. That rule counts every row a response holds, a play with no
-- readable time or no track included, so those rows are kept here too. stg_plays could
-- not answer it: once a play's copies are one row, the responses it was in are gone.
--
-- There is a user_id: a play that is new to one user's sync says nothing about
-- another's (ADR 0025).

with source as (

    select
        user_id,
        fetched_at,
        position,
        played_at,
        track_id,
        source_file
    from {{ source('raw', 'plays_api') }}

)

select
    user_id,
    -- The response the copy is in, and its place in that response's list.
    source_file,
    position,
    -- When the sync fetched that response. An instant, unchanged from raw.
    fetched_at,
    -- When the track was played. Null if the loader could not read it.
    played_at,
    -- The track's Spotify ID. Null if the play has none.
    track_id
from source
