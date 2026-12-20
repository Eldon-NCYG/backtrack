-- A playlist answer is one saved file, so source_file must never repeat. Any row
-- returned here is a file that does, and fails the test.
select
    source_file,
    count(*) as copies
from {{ source('raw', 'playlists_api') }}
group by source_file
having count(*) > 1
