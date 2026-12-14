# TMDb Crawler

A Python-based data crawler for The Movie Database (TMDb) API that synchronizes movie, TV series, person, and other entertainment data with a MySQL database.

## Overview

The TMDb Crawler is designed to maintain an up-to-date local database of entertainment content by:

1. **Downloading daily ID exports** from TMDb containing lists of all movies, TV series, people, collections, keywords, networks, and production companies
2. **Processing API changes** to keep data synchronized with TMDb updates
3. **Refreshing existing records** to ensure data accuracy
4. **Managing missing records** by fetching data for referenced but missing entities

## Setup

### Database Setup
Before running the TMDb Crawler, you need to create the required database tables and server variables:

Required privileges for MariaDB user:
GRANT SELECT, INSERT, UPDATE, DELETE, ALTER
ON your_database_name.*
TO 'your_mysql_username'@'%';
FLUSH PRIVILEGES;

> **Note:** The crawler now uses `LOAD DATA LOCAL INFILE` (client-side stream), so
> the `FILE` privilege is **no longer required**. Instead, `local_infile` must be
> enabled on the **server** (`SET GLOBAL local_infile=1`, or `local_infile=ON` in
> the MariaDB config); the client side is already enabled in the connection.

1. **Create TMDb Tables**: Execute the `doc/sql/TMDb-tables.sql` script in your MariaDB/MySQL database to create all necessary tables and indexes.
   ```sql
   mysql -u your_username -p your_database < doc/sql/TMDb-tables.sql
   ```

2. **Create Server Variables Table**: Execute the `doc/sql/T_WC_SERVER_VARIABLE.sql` script to set up the server variables table for tracking processing state.
   ```sql
   mysql -u your_username -p your_database < doc/sql/T_WC_SERVER_VARIABLE.sql
   ```

3. **Create Wikidata Tables**: Execute the `doc/sql/Wikidata-tables.sql` script to create tables for Wikidata integration.
   ```sql
   mysql -u your_username -p your_database < doc/sql/Wikidata-tables.sql
   ```

4. **Create Wikipedia Tables**: Execute the `doc/sql/Wikipedia-tables.sql` script to create tables for Wikipedia data integration.
   ```sql
   mysql -u your_username -p your_database < doc/sql/Wikipedia-tables.sql
   ```

### Configuration
The application requires database and API credentials to function:

1. **Copy Configuration Template**: Copy `.env.example` to `.env`
   ```bash
   cp .env.example .env
   ```

2. **Update Configuration**: Edit `.env` with your actual values:
   - **MariaDB/MySQL Connection**: `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_NAMESPACE` (`T_WC_`)
   - **TMDb API**: `TMDB_API_DOMAIN_URL`, `TMDB_API_KEY` and `TMDB_API_TOKEN` (obtain from https://www.themoviedb.org/settings/api)
   - **Timezone**: `USER_TIMEZONE` (default `Europe/Paris`)

   **Important**: Never commit `.env` to version control as it contains sensitive credentials (it is git-ignored).

## Features

### Data Import & Synchronization
- **Daily ID File Processing**: Downloads and imports compressed JSON files containing TMDb entity IDs
- **Change Detection**: Monitors TMDb API changes for movies, TV series, and people
- **Incremental Updates**: Only processes new or modified records to optimize performance
- **Missing Data Recovery**: Automatically fetches missing movies, series, and people referenced in existing data

### Database Operations
- **Fast Bulk Import**: Uses MySQL's `LOAD DATA LOCAL INFILE` (client-side stream) for efficient data loading
- **Fallback Processing**: Alternative row-by-row processing when bulk import is unavailable
- **Transaction Management**: Ensures data integrity with proper transaction handling
- **Progress Tracking**: Maintains server variables to track processing status and counts

### Content Types Supported
- **Movies**: Complete movie data including metadata, credits, keywords, images, grounded neighbours, every country-specific release event, and watch-provider snapshots
- **TV Series**: Series information with episode data, credits, keywords, grounded neighbours, and watch-provider snapshots
- **People**: Person profiles with filmography and images
- **Collections**: Movie collections and series groupings
- **Keywords**: Content tagging and categorization
- **Networks**: TV networks and streaming platforms
- **Production Companies**: Studio and production company information

## Architecture

### Process Flow
1. **Initialization**: Sets up database connections and retrieves last processing dates
2. **ID File Download**: Downloads daily export files from TMDb if newer data is available
3. **Bulk Import**: Imports ID files into temporary MySQL tables
4. **Targeted Processing**: Executes specific processes based on configuration:
   - New content discovery
   - Data refresh for outdated records
   - Missing entity recovery
   - Keyword and credit completion
5. **Change Processing**: Handles real-time changes from TMDb API
6. **Cleanup**: Updates processing timestamps and status variables

### Database Schema
The crawler works with multiple MySQL tables including:
- `T_WC_TMDB_MOVIE` - Movie records
- `T_WC_TMDB_SERIE` - TV series records  
- `T_WC_TMDB_PERSON` - People records
- `T_WC_TMDB_*_ID_IMPORT` - Temporary import tables
- `T_WC_TMDB_SEASON` / `T_WC_TMDB_EPISODE` and their `_IMAGE`, `_LANG`, `_VIDEO` and `T_WC_TMDB_PERSON_SEASON` / `_EPISODE` companions - TV seasons and episodes, see [doc/tv-seasons-episodes.md](doc/tv-seasons-episodes.md), [SERIE_UPDATE.md](SERIE_UPDATE.md) and [SERIE_INIT.md](SERIE_INIT.md)
- Various junction tables for relationships (credits, keywords, etc.)
- `T_WC_TMDB_MOVIE_ORIGIN_COUNTRY` / `T_WC_TMDB_SERIE_ORIGIN_COUNTRY` - the work's own country, from TMDb `origin_country` (TMDB-CRAWLER-036), one row per code in `DISPLAY_ORDER`; an empty list clears the rows. Distinct from the production countries, which also hold every co-financing country. Created by `tmdb-movie-preprocess/doc/sql/migration-origin-country.sql`; until it runs, the crawl goes on and prints that the table is missing. Filled for existing titles by the 30-day refresh.
- `T_WC_TMDB_MOVIE_SIMILAR` / `T_WC_TMDB_MOVIE_RECOMMENDATION` - grounded neighbour lists per movie, from TMDb `/movie/{id}/similar` (content-based) and `/recommendations` (behaviour-based); populated during the full movie crawl, page-1 rank in `DISPLAY_ORDER` (backlog TMDB-CRAWLER-022). **Only page 1 is ever fetched, so `DISPLAY_ORDER` never exceeds 20 and each refresh is authoritative**: since TMDB-CRAWLER-028 the neighbours TMDb no longer returns are deleted for that title (`f_tmdbprunestaleneighbours`), which is the same rule already applied to images. Before that fix these tables held the union of every top-20 ever returned and grew without bound, ~2 M dead rows measured on 2026-07-28; the historical backlog is purged separately (TMDB-CRAWLER-029).
- `T_WC_TMDB_SERIE_SIMILAR` / `T_WC_TMDB_SERIE_RECOMMENDATION` - same for TV series, from `/tv/{id}/similar` and `/tv/{id}/recommendations`, populated during the full series crawl (backlog TMDB-CRAWLER-023). Same authoritative-refresh rule and same caveats as the movie tables above.
- `T_WC_TMDB_MOVIE_RELEASE_DATE` - every row returned by `/movie/{id}/release_dates`, including country, language, certification, note, exact source timestamp, normalized UTC datetime, release type, and descriptors. It is deliberately independent from `T_WC_TMDB_MOVIE.DAT_RELEASE`, whose established Movie Details retrieval is unchanged. `LANG` is normalized before storage: TMDb sometimes returns the whole language object instead of its code (`{"folded_name"=>"Swedish", "iso_639_1"=>"sv", ...}`), which overflowed the column and used to abort the title's whole snapshot; the crawler now recovers the embedded code and stores NULL when no code is readable, silently, since the repair calls for no decision. The `LANG` health query in [doc/sql/monitoring.sql](doc/sql/monitoring.sql) is what surfaces a recurrence. A NULL `LANG` therefore means TMDb published no usable language for that release event, not a crawler miss.
- `T_WC_TMDB_WATCH_PROVIDER` - one identity row per TMDb `provider_id`; intrinsic name/logo fields are selected deterministically from the movie catalogue first, then the TV catalogue. Providers missing from both latest catalogues remain as `DELETED = 1` so an older work snapshot never loses its identity silently.
- `T_WC_TMDB_WATCH_PROVIDER_CATALOG` / `T_WC_TMDB_WATCH_PROVIDER_REGION` - membership in the movie or TV provider catalogue and the provider's display priority by country. `T_WC_TMDB_WATCH_PROVIDER_CATALOG_STATE` records the successful timestamp and expected row counts for each whole-catalogue snapshot.
- `T_WC_TMDB_MOVIE_WATCH_PROVIDER` / `T_WC_TMDB_SERIE_WATCH_PROVIDER` - TMDb/JustWatch availability by country, provider, and monetization type (`flatrate`, `free`, `ads`, `rent`, `buy`). The TMDb country link and crawl timestamp are retained for attribution and freshness.

### Release-date, provider-entity and work-provider snapshots

All additive tables and completion/state rows are created by the crawler on startup and are also mirrored in `doc/sql/TMDb-tables.sql`. Process 19 reads `/watch/providers/movie` and `/watch/providers/tv` once per run. Each catalogue is validated completely before its membership and regional priorities are replaced in a transaction; the shared provider identity table is then rebuilt from both catalogue memberships. Movie values win deterministic name/logo conflicts, while the two source variants remain visible in `T_WC_TMDB_WATCH_PROVIDER_CATALOG` for monitoring. An empty global catalogue is treated as incomplete and preserves the previous one.

Processes 34-36 keep a different replacement unit: one work. A structurally complete per-work API response is authoritative, including an empty `results` collection. The crawler replaces that title's previous rows in one transaction and records a dedicated completion timestamp. Network errors, rate limits, API errors, malformed JSON, incomplete payloads, and database failures preserve the previous snapshot.

Watch-provider data comes from TMDb's JustWatch partnership. Any downstream display must attribute JustWatch and use the stored TMDb link. These rows describe the latest crawled streaming, rental, purchase, free, or ad-supported availability. They are not cinema venues, theatrical showtimes, or a guarantee of same-day availability. The normal title refresh is approximately every 30 days.

## Social-network ids (for selenium-tmdb)

Since 1.0.12 the person, movie and series rows also keep the social-network ids
of TMDb's `external_ids`, which every details call already fetched:
`FACEBOOK_ID`, `INSTAGRAM_ID`, `TWITTER_ID` on the three tables, plus
`TIKTOK_ID` and `YOUTUBE_ID` on persons, and `TIM_EXTERNAL_IDS`, the time they
were read. `TIM_EXTERNAL_IDS` NULL means the row has not been refreshed since
1.0.12; an empty string means TMDb has no such id. Coverage therefore grows with
the 30-day refresh. `selenium-tmdb` exports only the rows already read, to fill
their empty ids from Wikidata.

The columns are added by the crawler at startup (`f_tmdbsocialensurecolumns`,
`ADD COLUMN IF NOT EXISTS ... ALGORITHM=INSTANT`, no manual migration; they were
first added by hand on 2026-11-11). If MariaDB cannot add them instantly the
crawler carries on without them. Tracking query: `doc/sql/monitoring.sql`,
"Social-network ids of external_ids".

## Configuration

### Process Types
The crawler runs ~30 numbered processes grouped by purpose:
- **1-4, 12, 17-18**: Ingest new IDs from the daily TMDb export (collections, movies, persons, series, keywords, companies, networks)
- **19**: Refresh the global movie and TV provider entity catalogues and their country-specific priorities; two API calls per crawler run
- **13**: Refresh saved lists
- **14-16**: Mark/delete records whose IDs no longer appear in the TMDb export (movies, persons, series)
- **22, 24-28**: Refresh records older than 30 days (movies, persons, collections, companies, networks, series)
- **23, 29-30**: Re-read movies, series and persons whose stored `wikidata_id` is missing or malformed while Wikidata knows a QID under the same IMDb id, so a `wikidata_id` added on TMDb since the last crawl is picked up. One details call per record (the payload already carries `external_ids`), not the full "everything" chain. These close the loop with `selenium-tmdb`, whose robot is what writes those QIDs onto TMDb: until 2026-09-14 process 23 read the frozen `T_WC_WIKIDATA_MOVIE_V1` and could not see them, so the same records were re-listed for repair every morning
- **31-33**: Recover entities referenced by credits but missing their own master record (persons, movies, series)
- **34-36**: Backfill movie release-date history, movie watch providers, and series watch providers in batches of 5,000 titles; successful empty snapshots are marked complete and are not selected again
- **51-53**: Apply incremental changes from the TMDb `/changes` API (movies, persons, series, including selective season/episode refresh). Each entity walks one day at a time from a stored cursor, rewound 2 days at the start of a run, until it catches up with today. **When a page of a day's feed fails after its retries, the cursor no longer advances** (fixed 2026-09-14): that day is replayed on the next run instead of being declared processed, since everything after the failing page used to be lost silently. Past 14 days of lag the window `/changes` serves is closed, so the cursor then advances anyway and says so, rather than stalling the catch-up on an unrecoverable day
- **61-69**: Backfill missing image rows for each entity type (movie, person, serie, collection, company, network) and the per-language variants for movies, series, and collections

### Environment Variables
The variables of `.env` (see Configuration above) are loaded with `python-dotenv` by `citizenphil.py` and `tmdb_functions.py`. The script relies on the `citizenphil` module for:
- Database connection management
- TMDb API credentials and headers
- Server variable storage and retrieval
- Timezone handling (Paris timezone)

## Dependencies

- **pymysql**: MySQL database connectivity
- **requests**: HTTP API communication
- **numpy**: Data processing utilities
- **pytz**: Timezone management
- **python-dotenv**: Loads the `.env` file
- **citizenphil**: Custom module for database and API management

## Usage

### Docker Deployment
The crawler is designed to run in a Docker container:

```bash
# Build the container
docker build -t tmdb-crawler-python-app .

# Run the container
docker run -d --rm --network="host" --name tmdb-crawler \
  --env-file /home/debian/docker/tmdb-crawler/.env \
  -v $HOME/docker/shared_data/tmdb-crawler:/shared tmdb-crawler-python-app
```

Pass the runtime `.env` file with Docker's `--env-file` option; `.dockerignore` excludes it from the build context, so local secrets are not included in image layers.

### Shell Script
Use the provided `tmdb-crawler.sh` script to manage the Docker container:

```bash
./tmdb-crawler.sh
```

The script will:
- Check if the container is already running
- Create necessary directories (`$HOME/docker/shared_data/tmdb-crawler`)
- Build and start the container with `/home/debian/docker/tmdb-crawler/.env` as the runtime env file if needed
- Exit at once while a `CRON_OFF` flag file sits next to it: `off.sh` writes that flag to switch the scheduled run off, `on.sh` removes it

## Data Flow

### Daily Processing
1. **Morning Sync**: Downloads previous day's ID exports from TMDb
2. **Bulk Import**: Loads new IDs into MySQL staging tables
3. **Content Processing**: Fetches detailed data for new entities
4. **Relationship Building**: Establishes connections between movies, people, and other entities

### Real-time Updates
1. **Change Monitoring**: Polls TMDb changes API for recent modifications
2. **Selective Updates**: Only processes entities that have been modified
3. **Incremental Sync**: Maintains data freshness without full re-processing

## Performance Features

- **Client-side Bulk Load**: ID-export files are loaded with `LOAD DATA LOCAL INFILE`, which streams the file from the crawler container to the server. The crawler reads its own files, so it only needs its dedicated `shared_data/tmdb-crawler` mount — MariaDB never needs filesystem access to `/shared`
- **Optimized Queries**: Uses efficient SQL queries with proper indexing
- **Batch Processing**: Groups API calls and database operations
- **Rate Limiting**: Respects TMDb API rate limits
- **Memory Management**: Processes large datasets in manageable chunks
- **Progress Tracking**: Provides visibility into long-running operations
- **Gap-Detection Queries**: The missing-image backfill (processes 61-69) uses a single `LEFT JOIN` per image field to find content rows whose path is not yet in the image table, rather than scanning every row and issuing a per-row existence check

## Monitoring

The crawler maintains several server variables for monitoring:
- Processing timestamps and durations
- Record counts for each process type
- Current operation status
- Error tracking and recovery status

### Resume after an interruption

A run stopped before its end (`docker stop tmdb-crawler`, crash, MySQL error)
resumes where it was at the next start, instead of starting the whole sequence
over. The mechanism is the one of `wikipedia-crawler`: state kept in server
variables, written as the run goes, so it survives even a SIGKILL.

- `strtmdbcrawlerresumeprocess` is set at the start of every process and emptied
  only when a run reaches its end. Non-empty at startup, it means the previous run
  was interrupted there: the new run skips the processes before it, in the
  execution order 17 … 27, 51-53, 61-69, 22 … 36, and starts again at that one.
- `strtmdbcrawlerresumeid` is the last id the current process finished. The
  processes whose query is ordered by id (1, 12, 14-18, 23, 29-33) resume after it.
  The others need no position: their query already leaves out what was done
  (completion column, `TIM_UPDATED`, record now present, changes date cursor,
  missing-image gap query).
- `strtmdbcrawlerresumeimportdateprev` keeps the ID-import date read when the run
  started, restored on resume, so processes 13, 16, 23, 29 and 30, gated on a new
  import, still run when the run is resumed after that import.
- The ID-export import (41-47) resumes file by file: each file successfully
  imported records its export date in `strtmdbcrawlertmdbid<type>exportdate`, and a
  file already imported for yesterday's export is not downloaded again.
- `strtmdbcrawlerresumeattempts` guards against a process that stops the crawler
  every time: after 3 consecutive resumes without getting past the same process,
  the next run starts from the beginning, so the processes before it are not
  starved.

A resumed run continues `strtmdbcrawlerprocessesexecuted` (with a `resumed,`
marker) and keeps the counters of the interrupted process. The resume query is in
[doc/sql/monitoring.sql](doc/sql/monitoring.sql).

### ID-export import health (per file)

After each daily ID-export file is bulk-loaded, the crawler writes per-file server
variables you can query to confirm the import worked (handy when checking the
overnight run). For an export type `<type>` (`movie`, `person`, `collection`,
`tv_series`, `keyword`, `tv_network`, `production_company`):

- `strtmdbcrawlertmdbid<type>startdate` — when the download/import started
- `strtmdbcrawlertmdbid<type>enddate` — when the import **succeeded** (only set on success)
- `strtmdbcrawlertmdbid<type>count` — number of rows loaded into the import table,
  or `FAILED` if the download failed

A run is healthy when, for each type, `count` is a sane non-zero number and
`enddate` ≥ `startdate`. Example check:

```sql
SELECT VAR_NAME, VAR_VALUE
FROM T_WC_SERVER_VARIABLE
WHERE DELETED = 0
  AND VAR_NAME LIKE 'strtmdbcrawlertmdbid%count'
ORDER BY VAR_NAME;
```

### Deleted TMDb ids (status 34)

TMDb answers `status_code 34` ("The resource you requested could not be found")
for the ids it has deleted or merged. Those ids used to be re-probed on every run:
process 32 rebuilt the same list of orphan movie ids indefinitely, the 30-day
refresh processes brought the same companies back, and each dead id cost a whole
`f_tmdb<entity>tosqleverything()` chain — ten API calls for a movie, three of them
printing `Error: API returned status code 34`.

`T_WC_TMDB_ID_NOT_FOUND` now records them, one row per `(ENTITY_TYPE, ID_ENTITY)`:

- the first 34 stops the chain immediately and logs a single line;
- every process query excludes the ids whose `TIM_RETRY_AFTER` is still in the
  future, so they cost nothing at all on the following runs;
- the retry window widens at each confirmation (base delay × attempts), so an id
  that TMDb restores later is eventually picked up again, and a successful fetch
  removes it from the ledger;
- the table is created by the crawler itself on startup, no manual migration.

Two settings, seeded on first run and changeable without a redeploy:

| Server variable | Default | Effect |
| --- | --- | --- |
| `strtmdbcrawleridnotfoundretrydays` | `7` | Base delay in days before a recorded id is probed again |
| `strtmdbcrawleridnotfoundretrymaxfactor` | `26` | Cap on the multiplier, so at most 26 × 7 = 182 days |

Two counters are written at the end of each run:
`strtmdbcrawleridnotfoundnewcount` (ids recorded during this run) and
`strtmdbcrawleridnotfoundactivecount` (ids currently skipped). A sudden jump in
the first is the signal to look at: it means TMDb dropped a batch of ids, or
answered 34 wrongly for a while. See the `TMDB-CRAWLER-027` queries in
[doc/sql/monitoring.sql](doc/sql/monitoring.sql).

Processes 14/15/16 (deleted movies/persons/series) still do their own existence
check, and now answer from the ledger when it already knows the id is gone.

## Error Handling

- **Database Rollback**: Automatic transaction rollback on MySQL errors
- **API Retry Logic**: Handles temporary API failures gracefully
- **Not-found short-circuit**: A `status_code 34` stops the entity chain at once and
  is remembered in `T_WC_TMDB_ID_NOT_FOUND` instead of being retried every run
- **Data Validation**: Ensures data integrity before database commits
- **Logging**: Comprehensive logging for debugging and monitoring

## File Structure

```
tmdb-crawler/
├── tmdb-crawler.py                    # Main crawler script - core application logic
├── tmdb-crawler.sh                    # Docker management script for container lifecycle
├── tmdb_functions.py                  # TMDb API wrapper functions module
├── citizenphil.py                     # Core utility module for database and helpers
├── on.sh / off.sh                     # Switch the scheduled run back on / off (CRON_OFF flag file)
├── test_tmdb_availability.py          # Unit tests for the release-date and watch-provider snapshots
├── fix-main-image.sh / fix_main_image_display_order.py   # Run-once migration: main image pinned to DISPLAY_ORDER 0
├── purge-stale-neighbours.sh / purge_stale_neighbours.py # Run-once purge of stale similar/recommendation rows (dry run by default)
├── .env                               # Configuration file with credentials (not in git)
├── .env.example                       # Template for configuration file
├── Dockerfile                         # Container configuration for Docker deployment
├── requirements.txt                   # Python dependencies specification
├── SERIE_INIT.md / SERIE_UPDATE.md    # TV seasons/episodes bootstrap and refresh strategies
├── doc/
│   ├── tv-seasons-episodes.md         # TV seasons and episodes loader
│   └── sql/
│       ├── TMDb-tables.sql            # Database schema creation script
│       ├── T_WC_SERVER_VARIABLE.sql   # Server variables table setup script
│       ├── Wikidata-tables.sql        # Wikidata integration tables creation script
│       ├── Wikipedia-tables.sql       # Wikipedia data tables creation script
│       ├── IMDb-tables.sql            # IMDb data tables creation script
│       ├── T2S-tables.sql             # Text-to-SQL data tables creation script
│       └── monitoring.sql             # Tracking and health queries
├── archive/                           # One-off scripts of closed operations
├── .gitignore                         # Git ignore rules for sensitive files
└── README.md                          # This documentation
```

### Key Files Description

- **`tmdb-crawler.py`** - The main application containing all crawler logic and processing loops
- **`tmdb_functions.py`** - TMDb API wrapper module with all functions for fetching and storing movies, series, persons, collections, companies, networks, keywords, and lists
- **`citizenphil.py`** - Core utility module providing database connectivity, SQL helpers, server variable management, and common functions
- **`.env`** - Configuration file containing database credentials and API keys (excluded from version control)
- **`doc/sql/TMDb-tables.sql`** - SQL script to create all required database tables and indexes for the TMDb data
- **`doc/sql/T_WC_SERVER_VARIABLE.sql`** - SQL script to set up server variables table for tracking processing state
- **`doc/sql/Wikidata-tables.sql`** - SQL script to create database tables for Wikidata integration and cross-referencing
- **`doc/sql/Wikipedia-tables.sql`** - SQL script to create database tables for Wikipedia data integration
- **`doc/sql/T2S-tables.sql`** - SQL script to create database tables for Text-to-SQL query API
- **`tmdb-crawler.sh`** - Shell script for easy Docker container management and deployment

## Notes

- The crawler is timezone-aware and uses Paris timezone for all timestamps
- Processing can be configured to run specific subsets of operations
- The system maintains backward compatibility with existing database schemas
- All file operations use the `/shared` volume (mapped to `shared_data/tmdb-crawler` on the host) for Docker container persistence; the downloaded export files are transient and removed after each import
