-- How fresh the data is: the last day of dim_date, which is the New Zealand day of the
-- last sync that was loaded. One row.
--
-- The day is made text here. A DATE reaches the browser as a timestamp at midnight UTC,
-- which a browser in another time zone can show as the day before. Text is shown as it is.
select
    strftime(max(date_day), '%Y-%m-%d') as last_day,
    strftime(max(date_day), '%-d %B %Y') as last_day_long
from marts.dim_date
