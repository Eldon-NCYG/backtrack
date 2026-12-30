-- The most played track of each New Zealand month: the rows of mart_monthly_top that dbt
-- ranked first, with their counted plays. Nothing is counted or ranked here.
--
-- The mart ranks with rank(), so tracks that tie for a month's first place are all rank 1
-- and a month can have several rows. The Charts page picks one of them: the name that
-- sorts first.
--
-- A source query that gives no rows breaks the build: Evidence saves a file the pages can't
-- read. So when no play counts yet, the second select gives one row of nulls. Its track_id
-- is null, which is no track, so it shows nowhere.
select
    year_month,
    track_id,
    plays
from marts.mart_monthly_top
where rank = 1
union all
select
    null as year_month,
    null as track_id,
    null as plays
from marts.mart_monthly_top
having count(*) = 0
