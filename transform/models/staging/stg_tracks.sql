-- stg_tracks: one row per track.
--
-- Every play in raw.plays_api carries the whole track it played, as JSON. A track played
-- ten times is there at least ten times, and once more for every saved response each of
-- those plays was in. This model keeps one copy of each track, the one fetched last, and
-- pulls the track's own fields out of the JSON (ADR 0024).
--
-- The export's records name a track too, by its URI and its name and nothing else. The
-- track lookups ask Spotify about each track only the export has, and a found answer in
-- raw.tracks is the whole track, as JSON of the same shape as the one inside a play. So a
-- track can be described three times over, and one description is kept (ADR 0033):
--
--   1. the API's newest copy, when a play the API returned carries the track
--   2. otherwise the lookup's answer, when Spotify had the track
--   3. otherwise the name on the export's newest record, with no ISRC, no length and no
--      album (ADR 0032)
--
-- The third is the row of a track not looked up yet, or one Spotify answered "not found"
-- for. Without it, a play in stg_plays would point at a track no table holds.
--
-- One column can still come from the export when the row is the API's or a lookup's: the
-- name. Spotify can answer for a track it has since pulled with its fields empty. When
-- the kept copy's name is null or blank, the track takes the name its newest export
-- record gives it, if the export names it, and has no name otherwise. Every other column
-- stays the kept copy's, and `source` still says whose row it is. A length of 0 in such
-- an answer is read as no length.
--
-- As in stg_plays, the sources are stacked with `union all` and a window function keeps
-- one row of each track, so there is no join.
--
-- There is no user_id: a track is the same track whoever plays it (ADR 0025).

with api_source as (

    select
        fetched_at,
        position,
        played_at,
        track_id,
        item,
        source_file
    from {{ source('raw', 'plays_api') }}

),

api_readable as (

    -- The same rows stg_plays reads. A row with no played_at or no track ID is not a play
    -- stg_plays keeps, so every track here is one a play points at.
    select
        fetched_at,
        position,
        track_id,
        item -> 'track' as track,
        source_file
    from api_source
    where played_at is not null
        and track_id is not null

),

lookup_source as (

    select
        track_id,
        found,
        answer,
        source_file
    from {{ source('raw', 'tracks') }}

),

lookup_found as (

    -- The answers for the tracks Spotify had. A track it answered "not found" for has an
    -- error object for an answer, with no track in it, and is not read.
    --
    -- track_id is the ID that was asked for, the one the export's plays carry. The `id`
    -- inside the answer can be another one, when Spotify has relinked the track, and it
    -- is never read: the track stays under the ID its plays point at.
    select
        track_id,
        answer as track,
        source_file
    from lookup_source
    where found

),

copies as (

    -- Every copy of every track, from both: the API's many copies and the lookups' one
    -- answer a track. source_rank says which is which, for the pick below.
    select
        track_id,
        track,
        'api' as source,
        1 as source_rank,
        fetched_at,
        source_file,
        position
    from api_readable

    union all

    -- A lookup's answer carries no fetch time, and it is a whole file, with no place in
    -- one.
    select
        track_id,
        track,
        'lookup' as source,
        2 as source_rank,
        cast(null as timestamptz) as fetched_at,
        source_file,
        cast(null as integer) as position
    from lookup_found

),

kept as (

    -- One copy of each track. keep_newest_copy is a macro, in
    -- macros/keep_newest_copy.sql: dbt swaps the call below for the SQL it returns, which
    -- numbers the copies of each track_id and keeps number 1. source_rank is sorted on
    -- first, so a copy from the API comes before a lookup's answer, and among the API's
    -- copies the newest fetch comes first.
    --
    -- stg_plays picks its copy of a play with the same macro, and stg_track_artists its
    -- copy of a track with the very same call, so a track and its artist credits come
    -- from one copy.
    select
        track_id,
        track,
        source,
        fetched_at,
        source_file
    from copies
    {{ keep_newest_copy(per=['track_id'], first=['source_rank']) }}

),

described_tracks as (

    select
        track_id,
        -- The API's copy carries the track's URI. A lookup's row is given the URI of the
        -- ID that was asked for, which is the one the export's plays carry: the answer's
        -- own `uri` follows its own `id`.
        case
            when source = 'api' then track ->> 'uri'
            else 'spotify:track:' || track_id
        end as track_uri,
        track ->> 'name' as track_name,
        -- The recording's international code. It sits one level down, in external_ids.
        track -> 'external_ids' ->> 'isrc' as isrc,
        -- `->>` gives text, so a number is cast back to one. No track is 0 milliseconds
        -- long: an answer with its fields emptied says 0, and nullif reads that as null.
        nullif(cast(track ->> 'duration_ms' as integer), 0) as duration_ms,
        -- The album the kept copy says the track is on. The album's own details are in
        -- stg_albums.
        track -> 'album' ->> 'id' as album_id,
        source,
        fetched_at,
        source_file
    from kept

),

export_source as (

    select
        position,
        ts,
        track_uri,
        record,
        source_file
    from {{ source('raw', 'plays_export') }}

),

export_music as (

    -- The track ID is read out of the URI the way stg_plays reads it, so the two models
    -- give one track the same ID.
    select
        nullif(regexp_extract(track_uri, '^spotify:track:(.+)$', 1), '') as track_id,
        track_uri,
        record ->> 'master_metadata_track_name' as track_name,
        ts,
        source_file,
        position
    from export_source
    -- A podcast episode or an audiobook chapter has no track URI.
    where track_uri is not null

),

export_tracks as (

    -- One record for each track the export plays: the newest one, so a track that was
    -- renamed shows its latest name. Two records can share a `ts`, so the file's name and
    -- then the place in the file break the tie.
    --
    -- The same records stg_plays reads: one with no readable time or track ID is not a
    -- play stg_plays keeps.
    select
        track_id,
        track_uri,
        track_name,
        source_file
    from export_music
    where ts is not null
        and track_id is not null
    qualify row_number() over (
        partition by track_id
        order by
            ts desc,
            source_file desc,
            position desc
    ) = 1

),

all_sources as (

    -- The lists stacked into one. A track the export plays that the API or a lookup
    -- describes is in it twice.
    select
        track_id,
        track_uri,
        track_name,
        isrc,
        duration_ms,
        album_id,
        source,
        fetched_at,
        source_file
    from described_tracks

    union all

    -- The export has no ISRC, no length and no album ID for a track, and no sync fetched
    -- it.
    select
        track_id,
        track_uri,
        track_name,
        cast(null as varchar) as isrc,
        cast(null as integer) as duration_ms,
        cast(null as varchar) as album_id,
        'export' as source,
        cast(null as timestamptz) as fetched_at,
        source_file
    from export_tracks

)

select
    track_id,
    track_uri,
    -- The row's own name, unless it is null or blank: then the name the export gives the
    -- track, read off the export's row of the same track before that row is dropped
    -- below. A window function is worked out over every row of the track, and `qualify`
    -- filters afterwards, so the export's name is still in reach here. A track has at
    -- most one export row, so max() over it is just that row's name. nullif(trim(...), '')
    -- is null for a name that is null, empty or nothing but spaces, so a track neither
    -- names has null.
    case
        when nullif(trim(track_name), '') is not null then track_name
        else max(
            case
                when source = 'export' and nullif(trim(track_name), '') is not null
                    then track_name
            end
        ) over (
            partition by track_id
        )
    end as track_name,
    isrc,
    duration_ms,
    album_id,
    -- Where the row came from: 'api' for a track the API has returned, 'lookup' for a
    -- track described by a lookup's answer, and 'export' for a track known only by the
    -- name the export gives it.
    source,
    -- Where the kept copy came from: the last response the track was in, or the answer's
    -- file, or the export file of the track's newest record. Only a response has a fetch
    -- time.
    fetched_at,
    source_file
from all_sources
-- One row per track. The export's name is numbered last, so it is the row kept only when
-- neither the API nor a lookup describes the track.
qualify row_number() over (
    partition by track_id
    order by case when source = 'export' then 2 else 1 end
) = 1
