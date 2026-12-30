# Backtrack

[![CI](https://github.com/Eldon-NCYG/backtrack/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Eldon-NCYG/backtrack/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-FFF000?logo=duckdb&logoColor=black)
![dbt](https://img.shields.io/badge/dbt-FF694B?logo=dbt&logoColor=white)
![AWS](https://img.shields.io/badge/AWS-232F3E)
![Terraform](https://img.shields.io/badge/Terraform-844FBA?logo=terraform&logoColor=white)
![Evidence](https://img.shields.io/badge/Evidence-444444)

**My whole Spotify listening history, in a dashboard I own.**

What was I listening to in June 2022? Spotify can't tell me: its API only remembers my last 50 plays. Backtrack keeps saving my plays, adds the years that came before, and turns it all into a dashboard I can explore by month, artist, song or playlist.

I built it to answer that question, and to learn data engineering properly along the way.

## What it shows

The dashboard answers the questions Spotify Wrapped only gets to once a year, for any period I pick.

- **Overview:** top songs and artists for any period, top playlists since collecting began, new favourites, and when I listen.
- **Charts:** a personal top 15 that moves up and down, and the number one of every month.
- **Habits:** listening sessions, busiest hours and days, and what I skip.
- **Detail pages:** the full story of one artist, song or playlist.
- **Data health:** whether the data behind it all is complete and up to date.

## How it works

1. **Collect.** A small job on AWS saves my recent plays every 30 minutes, pausing overnight. Spotify's lifetime export fills in everything older.
2. **Store.** The original play files are kept in private storage, so the history can always be rebuilt from them.
3. **Model.** The two sources are merged into one clean, tested history, with each play counted once.
4. **Explore.** The dashboard is built from that history and runs on my laptop.

```mermaid
flowchart LR
    API["Spotify API<br/>recent plays"]
    EXP["Spotify export<br/>older plays"]
    SYNC["AWS Lambda<br/>every 30 minutes"]
    RAW[("Amazon S3<br/>original files")]
    WH[("DuckDB + dbt<br/>clean, tested tables")]
    DASH["Evidence<br/>dashboard"]

    API --> SYNC --> RAW
    EXP --> RAW
    RAW --> WH --> DASH
```

More detail in [Architecture](docs/architecture.md). To run it yourself, on made-up data or your own, see [Run Backtrack](docs/runbooks/running.md).

## Built with

| Tool | What it does here |
|---|---|
| Python | Collects the plays and loads them into the warehouse |
| AWS Lambda and EventBridge Scheduler | Run the collection on a schedule, with my laptop off |
| Amazon S3 | Keeps the original play files, privately |
| Terraform | Describes all the AWS resources as code |
| DuckDB | The warehouse: a whole analytics database in one file |
| dbt | Cleans, joins and tests the data |
| Evidence | Turns SQL and Markdown into the dashboard |
| GitHub Actions CI | Tests the whole pipeline on made-up data for every change |

## Under the hood

- **One history from two sources.** The API and the export overlap. A song that both report within a second of each other is one play, and the best details of each are kept.
- **Only real listens count.** A play counts when it ran for 30 seconds or more and wasn't skipped. The rest are kept, so I can still see what I skip.
- **Listening sessions.** Plays are grouped into sittings, and a new one starts after more than 30 minutes of quiet.
- **It tells me when it breaks.** If no collection succeeds for two hours during the day, I get an email. The dashboard also shows any stretch where plays could have been missed.
- **Tested at every layer.** The code, the data and the dashboard each have their own checks, and the dashboard warns me when the data fails one.

## Data model

This is a star schema: the things that happened sit in the middle, and the things that describe them sit around the outside.

- **Facts:** `fct_plays` has one row per play, and `fct_sessions` has one row per listening session.
- **Dimensions:** songs, albums, artists, playlists and dates, each stored once and shared by every play.

```mermaid
erDiagram
    fct_plays }o--o| dim_playlist : playlist_id
    fct_plays }o--|| dim_track : track_id
    fct_plays }o--|| dim_album : album_id
    fct_plays }o--|| dim_date : date_nz
    fct_plays }|--|| fct_sessions : session_id
    fct_sessions }o--|| dim_date : date_nz
    dim_track ||--o{ bridge_track_artist : track_id
    dim_artist ||--o{ bridge_track_artist : artist_id
    dim_album ||--o{ bridge_album_artist : album_id
    dim_artist ||--o{ bridge_album_artist : artist_id
```

A few choices behind it:

- **Songs can have several artists.** The two bridge tables link them, so a collaboration is still one play and not two. The first artist listed is the main one.
- **Albums stand on their own.** A play links straight to its album, so album charts don't have to go through the song.
- **Every day is there, even the quiet ones.** The date table has a row for each day, so a day with no music shows as zero instead of disappearing.
- **Days are New Zealand days.** Times are stored in UTC, and the local day and hour are worked out once, so a late-night play lands on the right date.
- **Some plays have no playlist.** A song played from an album or a search leaves that link empty, and so do the older plays, because Spotify's export doesn't say where they started.
- **The common questions are worked out ahead.** Small summary tables hold the top songs of each month and the first time I played each song.

Every key and every link in the diagram is tested each time the data is built. The columns are in [Data model](docs/data-model.md).

## What I learned

- **Keep raw data raw.** Store the source untouched and do the cleaning afterwards, so any later step can be fixed and rebuilt.
- **Make pipelines idempotent.** Running a step twice should give the same result as running it once, so a failed run is safe to repeat.
- **Start a data model with the grain.** Decide what one row means before choosing columns, then keep facts and dimensions apart.
- **Test the data, not just the code.** Code can run perfectly and still produce duplicates, gaps or broken links between tables.
- **Automate, then monitor.** A scheduled job needs a way to say it has stopped, because a silent failure looks just like success.
- **Treat infrastructure as code.** Cloud resources belong in version control, where changes can be reviewed and repeated.

## Privacy

Listening history is personal, so none of mine is in this repo. Real data stays on my laptop and in private storage, and everything here runs on fake data.
