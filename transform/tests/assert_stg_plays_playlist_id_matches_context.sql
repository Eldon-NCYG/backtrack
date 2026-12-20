-- playlist_id must be set exactly when the play was started from a playlist (ADR 0010).
-- Any row returned here breaks that one way or the other, and fails the test:
-- a playlist play with no playlist_id, or a playlist_id on a play from anything else.
--
-- ref() names another model, as source() names a raw table. It tells dbt to build
-- stg_plays before running this.
select
    user_id,
    played_at,
    track_id,
    context_type,
    context_uri,
    playlist_id
from {{ ref('stg_plays') }}
where (context_type = 'playlist' and playlist_id is null)
    or (context_type is distinct from 'playlist' and playlist_id is not null)
