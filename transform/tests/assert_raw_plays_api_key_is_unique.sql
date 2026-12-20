-- A play is one row for each place in each saved response, so (source_file, position)
-- must never repeat. Any row returned here is a key that does, and fails the test.
select
    source_file,
    position,
    count(*) as copies
from {{ source('raw', 'plays_api') }}
group by
    source_file,
    position
having count(*) > 1
