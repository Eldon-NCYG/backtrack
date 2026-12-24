-- A record is one row for each place in each file of the export, so (source_file,
-- position) must never repeat. Any row returned here is a key that does, and fails the
-- test.
--
-- This is the key of the raw table, not of a play: the export can hold the same play in
-- two records, each with a place of its own, and stg_plays keeps one of them (ADR 0032).
select
    source_file,
    position,
    count(*) as copies
from {{ source('raw', 'plays_export') }}
group by
    source_file,
    position
having count(*) > 1
