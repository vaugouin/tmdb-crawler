import time
import requests
import pymysql.cursors
import json
import citizenphil as cp
import tmdb_functions as tf
from datetime import datetime, timedelta
import gzip
import shutil
import os

datnow = datetime.now(cp.paris_tz)
# Compute the date and time for J-1 (yesterday)
# So we are sure to find the TMDb Id export files for this day
delta = timedelta(days=1)
datjminus1 = datnow - delta
#strdatjminus1 = datjminus1.strftime("%Y-%m-%d %H:%M:%S")
strdattodayminus1 = datjminus1.strftime("%Y-%m-%d")
strdattodayminus1us = datjminus1.strftime("%m_%d_%Y")
strtmdbdatprev = cp.f_getservervariable("strtmdbcrawlertmdbidimportdate",0)
strimdbdatprev = cp.f_getservervariable("strtmdbcrawlerimdbidimportdate",0)
print(f"strtmdbdatprev={strtmdbdatprev}")
print(f"strimdbdatprev={strimdbdatprev}")

# Resume after an interruption (docker stop, crash, MySQL error), same mechanism as
# wikipedia-crawler. strtmdbcrawlerresumeprocess holds the process that was running
# and is only cleared when a run reaches its end, so a non-empty value at startup
# means the previous run died on the way: this run skips what that one already did
# and starts again at the interrupted process. strtmdbcrawlerresumeid holds the last
# id that process finished, used by the processes whose query is ordered by id.
#
# The run context is restored too. The import date gate of processes 13, 16, 23,
# 29 and 30 compares against strtmdbdatprev, which the interrupted run already moved
# forward when its ID files were imported: without the saved value, a run stopped
# during process 23 would resume with 23 gated off and skip it for the day.
#
# GUARD against a poison process. A process that crashes the crawler every time
# would, with a plain resume, pin every following run on itself and starve all the
# processes before it (new movies, new persons...). After INT_RESUME_MAX_ATTEMPTS
# consecutive resumes on the same process, the run starts from the beginning again.
INT_RESUME_MAX_ATTEMPTS = 3
strresumeprocess = cp.f_getservervariable("strtmdbcrawlerresumeprocess",0)
strresumeid = cp.f_getservervariable("strtmdbcrawlerresumeid",0)
strresumeattempts = cp.f_getservervariable("strtmdbcrawlerresumeattempts",0)
lngresumeattempts = int(strresumeattempts) if strresumeattempts.isdigit() else 0
intresuming = strresumeprocess != ""
if intresuming and lngresumeattempts >= INT_RESUME_MAX_ATTEMPTS:
    print(f"⚠️ Process {strresumeprocess} was already resumed {lngresumeattempts} times without "
          f"getting past it: resume abandoned, this run starts from the beginning.")
    intresuming = False
if intresuming:
    lngresumeattempts += 1
    strtmdbdatprev = cp.f_getservervariable("strtmdbcrawlerresumeimportdateprev",0)
    print(f"⏯️ Resuming the interrupted run at process {strresumeprocess} after id '{strresumeid}' "
          f"(attempt {lngresumeattempts} of {INT_RESUME_MAX_ATTEMPTS}), strtmdbdatprev restored to '{strtmdbdatprev}'")
else:
    lngresumeattempts = 0
    strresumeprocess = ""
    strresumeid = ""
    cp.f_setservervariable("strtmdbcrawlerresumeimportdateprev",strtmdbdatprev,"TMDb ID import date read at the start of the current TMDb crawler run, restored when the run is resumed",0)
cp.f_setservervariable("strtmdbcrawlerresumeattempts",str(lngresumeattempts),"Consecutive resumes of the TMDb crawler on the same interrupted process",0)

try:
    conn = cp.f_getconnection()
    with conn:
        with conn.cursor() as cursor:
            cursor3 = conn.cursor()
            # Start timing the script execution
            start_time = time.time()
            strnow = datetime.now(cp.paris_tz).strftime("%Y-%m-%d %H:%M:%S")
            cp.f_setservervariable("strtmdbcrawlerstartdatetime",strnow,"Date and time of the last start of the TMDb API crawler",0)
            strprocessesexecutedprevious = cp.f_getservervariable("strtmdbcrawlerprocessesexecuted",0)
            strprocessesexecuteddesc = "List of processes executed in the TMDb API crawler"
            # A resumed run continues the interrupted one: it extends its list of
            # processes and leaves the "previous" values alone, which would otherwise
            # be overwritten by the interrupted run's partial list and its "RUNNING".
            if intresuming:
                strprocessesexecuted = strprocessesexecutedprevious + "resumed, "
            else:
                cp.f_setservervariable("strtmdbcrawlerprocessesexecutedprevious",strprocessesexecutedprevious,strprocessesexecuteddesc + " (previous execution)",0)
                strprocessesexecuted = ""
            cp.f_setservervariable("strtmdbcrawlerprocessesexecuted",strprocessesexecuted,strprocessesexecuteddesc,0)
            strtotalruntimedesc = "Total runtime of the TMDb crawler"
            if not intresuming:
                strtotalruntimeprevious = cp.f_getservervariable("strtmdbcrawlertotalruntime",0)
                cp.f_setservervariable("strtmdbcrawlertotalruntimeprevious",strtotalruntimeprevious,strtotalruntimedesc + " (previous execution)",0)
            strtotalruntime = "RUNNING"
            cp.f_setservervariable("strtmdbcrawlertotalruntime",strtotalruntime,strtotalruntimedesc,0)
            # Ledger of the TMDb ids that answer 34, read by every process query and
            # by the tosqleverything() chains (TMDB-CRAWLER-027). Created here so a
            # fresh deployment does not need a manual migration, then loaded once.
            tf.f_tmdbidnotfoundensuretable()
            tf.f_tmdbidnotfoundload()
            # Additive release-date, provider-entity and work-provider tables
            # follow the same deployment model. When bootstrap fails, the crawler
            # keeps serving established processes and skips only these additions.
            intavailabilitytablesready = tf.f_tmdbavailabilityensuretables()
            # Social-network ids of external_ids (selenium-tmdb), same model: when the
            # columns cannot be added, the crawler carries on without them.
            tf.f_tmdbsocialensurecolumns()
            # Which id files should we process from the TMDb HTTP server? 
            arrtmdbidfilename = {41: 'movie', 42:'person', 43:'collection', 44:'tv_series', 45: 'keyword', 46: 'tv_network', 47: 'production_company'}
            #arrtmdbidfilename = {45: 'keyword'}
            #arrtmdbidfilename = {41: 'movie'}
            intdownloadok = True
            if strdattodayminus1 > strtmdbdatprev:
                # This is a newer date, so we must import the TMDb ID files and import them in the MySQL database
                # So if this script is ran several times a day, we will only import the TMDb ID files once
                print("This is a newer date, so we must download the TMDb ID files and import them in the MySQL database")
                inttruncate = False
                intloaddatainfile = False
                # First download the id file from the TMDb HTTP server and import them in the MySQL database
                # (Loop #1)
                # Every LOAD DATA below says ESCAPED BY '': each line must reach JSON_VALUE
                # untouched. With the default escape character (the backslash), MariaDB ate
                # the backslash of JSON escapes before parsing: "animals \u0026 nature" was
                # stored as "animals u0026 nature" (153 keywords in the export of 2026-12-13),
                # and a \" left a bare quote, so the line was no longer JSON (TMDB-MOVIE-PREPROCESS-081).
                for inttmdbidfilename,strtmdbidfilename in arrtmdbidfilename.items():
                    strlocalgzfilename = '/shared/' + strtmdbidfilename + '.json.gz'
                    strlocaljsonfilename = '/shared/' + strtmdbidfilename + '.json'
                    if inttmdbidfilename == 41:
                        strtmdbidsqltable = "T_WC_TMDB_MOVIE_ID_IMPORT"
                        inttruncate = True
                        intloaddatainfile = True
                        strsqlload = f"""LOAD DATA LOCAL INFILE '{strlocaljsonfilename}'
INTO TABLE {strtmdbidsqltable} 
FIELDS TERMINATED BY '\t' ESCAPED BY '' 
LINES TERMINATED BY '\n' 
(@json_row)
SET 
adult = JSON_VALUE(@json_row, '$.adult'),
id = JSON_VALUE(@json_row, '$.id'),
original_title = JSON_VALUE(@json_row, '$.original_title'),
popularity = JSON_VALUE(@json_row, '$.popularity'),
video = JSON_VALUE(@json_row, '$.video'); """
                    elif inttmdbidfilename == 42:
                        strtmdbidsqltable = "T_WC_TMDB_PERSON_ID_IMPORT"
                        inttruncate = True
                        intloaddatainfile = True
                        strsqlload = f"""LOAD DATA LOCAL INFILE '{strlocaljsonfilename}'
INTO TABLE {strtmdbidsqltable} 
FIELDS TERMINATED BY '\t' ESCAPED BY '' 
LINES TERMINATED BY '\n' 
(@json_row)
SET 
adult = JSON_VALUE(@json_row, '$.adult'),
id = JSON_VALUE(@json_row, '$.id'),
name = JSON_VALUE(@json_row, '$.name'),
popularity = JSON_VALUE(@json_row, '$.popularity'); """
                    elif inttmdbidfilename == 43:
                        strtmdbidsqltable = "T_WC_TMDB_COLLECTION_ID_IMPORT"
                        inttruncate = True
                        intloaddatainfile = True
                        strsqlload = f"""LOAD DATA LOCAL INFILE '{strlocaljsonfilename}'
INTO TABLE {strtmdbidsqltable} 
FIELDS TERMINATED BY '\t' ESCAPED BY '' 
LINES TERMINATED BY '\n' 
(@json_row)
SET 
id = JSON_VALUE(@json_row, '$.id'),
name = JSON_VALUE(@json_row, '$.name'); """
                    elif inttmdbidfilename == 44:
                        strtmdbidsqltable = "T_WC_TMDB_TV_SERIE_ID_IMPORT"
                        inttruncate = True
                        intloaddatainfile = True
                        strsqlload = f"""LOAD DATA LOCAL INFILE '{strlocaljsonfilename}'
INTO TABLE {strtmdbidsqltable} 
FIELDS TERMINATED BY '\t' ESCAPED BY '' 
LINES TERMINATED BY '\n' 
(@json_row)
SET 
id = JSON_VALUE(@json_row, '$.id'),
original_name = JSON_VALUE(@json_row, '$.original_name'),
popularity = JSON_VALUE(@json_row, '$.popularity'); """
                    elif inttmdbidfilename == 45:
                        strtmdbidsqltable = "T_WC_TMDB_KEYWORD_ID_IMPORT"
                        intloaddatainfile = True
                        strsqlload = f"""LOAD DATA LOCAL INFILE '{strlocaljsonfilename}'
INTO TABLE {strtmdbidsqltable} 
FIELDS TERMINATED BY '\t' ESCAPED BY '' 
LINES TERMINATED BY '\n' 
(@json_row)
SET 
id = JSON_VALUE(@json_row, '$.id'),
name = JSON_VALUE(@json_row, '$.name'); """
                    elif inttmdbidfilename == 46:
                        strtmdbidsqltable = "T_WC_TMDB_TV_NETWORK_ID_IMPORT"
                        inttruncate = True
                        intloaddatainfile = True
                        strsqlload = f"""LOAD DATA LOCAL INFILE '{strlocaljsonfilename}'
INTO TABLE {strtmdbidsqltable} 
FIELDS TERMINATED BY '\t' ESCAPED BY '' 
LINES TERMINATED BY '\n' 
(@json_row)
SET 
id = JSON_VALUE(@json_row, '$.id'),
name = JSON_VALUE(@json_row, '$.name'); """
                    elif inttmdbidfilename == 47:
                        strtmdbidsqltable = "T_WC_TMDB_PRODUCTION_COMPANY_ID_IMPORT"
                        inttruncate = True
                        intloaddatainfile = True
                        strsqlload = f"""LOAD DATA LOCAL INFILE '{strlocaljsonfilename}'
INTO TABLE {strtmdbidsqltable} 
FIELDS TERMINATED BY '\t' ESCAPED BY '' 
LINES TERMINATED BY '\n' 
(@json_row)
SET 
id = JSON_VALUE(@json_row, '$.id'),
name = JSON_VALUE(@json_row, '$.name'); """
                    else:
                        strtmdbidsqltable = ""
                    # Resume at file level: an interrupted import restarts at the first
                    # file not yet imported for this export date, instead of downloading
                    # and re-importing all seven. The import stage stays outside the
                    # process resume marker, so a run resumed on a later day still
                    # imports that day's new files.
                    strtmdbidexportdatevarname = "strtmdbcrawlertmdbid"+strtmdbidfilename+"exportdate"
                    if strtmdbidsqltable != "" and cp.f_getservervariable(strtmdbidexportdatevarname,0) == strdattodayminus1:
                        print(f"{inttmdbidfilename}: {strtmdbidfilename} export of {strdattodayminus1} already imported, skipped")
                    elif strtmdbidsqltable != "":
                        print(f"{inttmdbidfilename}: {strtmdbidfilename} -> {strtmdbidsqltable}")
                        lngcount = 0
                        strprocessesexecuted += str(inttmdbidfilename) + ", "
                        cp.f_setservervariable("strtmdbcrawlerprocessesexecuted",strprocessesexecuted,strprocessesexecuteddesc,0)
                        strnow = datetime.now(cp.paris_tz).strftime("%Y-%m-%d %H:%M:%S")
                        cp.f_setservervariable("strtmdbcrawlertmdbid"+strtmdbidfilename+"importdate",strnow,"Date and time of the last download of the TMDb "+strtmdbidfilename+" ID import file",0)
                        cp.f_setservervariable("strtmdbcrawlertmdbid"+strtmdbidfilename+"startdate",strnow,"Date and time of the download start of the TMDb "+strtmdbidfilename+" ID import file",0)
                        strtmdbidfileurl = f"https://files.tmdb.org/p/exports/{strtmdbidfilename}_ids_{strdattodayminus1us}.json.gz"
                        print(f"Download from {strtmdbidfileurl} to {strlocalgzfilename}")
                        response = requests.get(strtmdbidfileurl, stream=True)
                        if response.status_code == 200:
                            print(f"Extract {strlocalgzfilename} to {strlocaljsonfilename}")
                            with open(strlocalgzfilename, 'wb') as file:
                                for chunk in response.iter_content(chunk_size=8192):
                                    file.write(chunk)
                            with gzip.open(strlocalgzfilename, 'rb') as f_in:
                                with open(strlocaljsonfilename, 'wb') as f_out:
                                    shutil.copyfileobj(f_in, f_out)
                            print(f"Import {strlocaljsonfilename} to {strtmdbidsqltable}")
                            if intloaddatainfile:
                                strsqlbefore = f"""SET autocommit = 0; 
SET unique_checks = 0; 
SET foreign_key_checks = 0; 
ALTER TABLE {strtmdbidsqltable} DISABLE KEYS; 
TRUNCATE TABLE {strtmdbidsqltable}; """
                                strsqlafter = f"""ALTER TABLE {strtmdbidsqltable} ENABLE KEYS; 
SET foreign_key_checks = 1; 
SET unique_checks = 1; 
COMMIT; 
SET autocommit = 1; """
                                # Step 1: Execute pre-import SQL
                                for statement in strsqlbefore.strip().split(';'):
                                    if statement.strip():
                                        cursor.execute(statement)
                                # Step 2: Execute LOAD DATA
                                cursor.execute(strsqlload)
                                # Step 3: Execute post-import SQL
                                for statement in strsqlafter.strip().split(';'):
                                    if statement.strip():
                                        cursor.execute(statement)
                                # Record the loaded row count (confirmation for the
                                # LOAD DATA LOCAL INFILE path, which otherwise wrote
                                # no count/status server variable).
                                cursor.execute(f"SELECT COUNT(*) AS cnt FROM {strtmdbidsqltable}")
                                lngcount = cursor.fetchone()["cnt"]
                                cp.f_setservervariable("strtmdbcrawlertmdbid"+strtmdbidfilename+"count",str(lngcount),"Record count of the TMDb "+strtmdbidfilename+" ID import file",0)
                                print(f"Loaded {lngcount} rows into {strtmdbidsqltable}")
                            else:
                                # Slow process without the LOAD DATA INFILE instruction
                                with open(strlocaljsonfilename, 'r') as file:
                                    if inttruncate:
                                        strsqltruncate = f"TRUNCATE TABLE {strtmdbidsqltable} "
                                        print(strsqltruncate)
                                        cursor.execute(strsqltruncate)
                                    for line in file:
                                        # Parse each line (which is a JSON record) into a Python dictionary
                                        record = json.loads(line)
                                        print(record)
                                        lngid = record.get("id")
                                        if inttruncate:
                                            intinsert = True
                                        else:
                                            intinsert = False
                                            strsqlexists = f"SELECT id FROM {strtmdbidsqltable} WHERE id = {lngid}"
                                            # print(strsqlexists)
                                            cursor.execute(strsqlexists)
                                            lngrowcount = cursor.rowcount
                                            if lngrowcount == 0:
                                                intinsert = True
                                        if intinsert:
                                            # This id is not loaded yet 
                                            # Assuming your table columns match the dictionary keys
                                            columns = ', '.join(record.keys())
                                            placeholders = ', '.join(['%s'] * len(record))
                                            strsql = f"INSERT INTO {strtmdbidsqltable} ({columns}) VALUES ({placeholders})"
                                            try:
                                                cursor.execute(strsql, list(record.values()))
                                                lngcount += 1
                                                if lngcount % 100 == 0:
                                                    conn.commit()
                                                    cp.f_setservervariable("strtmdbcrawlertmdbid"+strtmdbidfilename+"count",str(lngcount),"Record count of the TMDb "+strtmdbidfilename+" ID import file",0)
                                            except pymysql.MySQLError as e:
                                                print(f"❌ MySQL Error: {e}")
                                                if getattr(conn, "open", False):
                                                    conn.rollback()
                                    conn.commit()
                                    cp.f_setservervariable("strtmdbcrawlertmdbid"+strtmdbidfilename+"count",str(lngcount),"Record count of the TMDb "+strtmdbidfilename+" ID import file",0)
                            print(f"Import {strlocaljsonfilename} to {strtmdbidsqltable} done!")
                            strnow = datetime.now(cp.paris_tz).strftime("%Y-%m-%d %H:%M:%S")
                            cp.f_setservervariable("strtmdbcrawlertmdbid"+strtmdbidfilename+"enddate",strnow,"Date and time of the successful import of the TMDb "+strtmdbidfilename+" ID import file",0)
                            cp.f_setservervariable(strtmdbidexportdatevarname,strdattodayminus1,"Export date of the last successfully imported TMDb "+strtmdbidfilename+" ID file",0)
                            # File is read in the database so we delete it: .json.gz and .json file
                            print(f"Remove {strlocalgzfilename}")
                            os.remove(strlocalgzfilename)
                            print(f"Remove {strlocaljsonfilename}")
                            os.remove(strlocaljsonfilename)
                        else:
                            # Failed to download one file
                            print("Failed to download the file.")
                            cp.f_setservervariable("strtmdbcrawlertmdbid"+strtmdbidfilename+"count","FAILED","Record count of the TMDb "+strtmdbidfilename+" ID import file",0)
                            intdownloadok = False
            if intdownloadok:
                # All files were downloaded so we save the date and time of the last completed download of TMDb id import files
                cp.f_setservervariable("strtmdbcrawlertmdbidimportdate",strdattodayminus1,"Date of the last download of the TMDb ID import files",0)
            intdownloadok = False
            def f_notfoundfilter(strentitytype, stridcolumn):
                """
                SQL clause excluding the ids TMDb already answered 34 for.

                Without it, a dead id is reselected on every run: process 32 rebuilds
                the same orphan list, the refresh processes come back every 30 days,
                and each id costs a full "everything" chain of doomed API calls
                (TMDB-CRAWLER-027). NOT EXISTS on the (ENTITY_TYPE, ID_ENTITY) unique
                key keeps the lookup an index probe. TIM_RETRY_AFTER lets an id whose
                window has expired come back for another try. TIM_RETRY_AFTER is
                written in naive Paris time, so it is compared with the Paris time of
                the crawler, not with the server clock NOW() (TMDB-CRAWLER-034).
                """
                strretrynow = datetime.now(cp.paris_tz).strftime("%Y-%m-%d %H:%M:%S")
                return (" AND NOT EXISTS (SELECT 1 FROM T_WC_TMDB_ID_NOT_FOUND NF "
                        f"WHERE NF.ENTITY_TYPE = '{strentitytype}' AND NF.ID_ENTITY = {stridcolumn} "
                        f"AND NF.TIM_RETRY_AFTER > '{strretrynow}') ")

            def f_wikidataidfixsql(strentitytype, strwikidatatable, strtmdbtable, stridcolumn, strimdbprefix):
                """
                Candidate ids for the "wikidata id is not set" repair processes 23, 29, 30.

                Selects records for which Wikidata knows a QID under the same IMDb id while
                our own copy of the TMDb wikidata_id is missing or malformed. Such a record
                is worth re-reading from the TMDb API: either TMDb already carries the QID
                and our copy is stale, or it does not and the record legitimately stays a
                candidate until selenium-tmdb's robot writes it.

                Parameters:
                -----------
                strentitytype : str
                    Entity type as spelled in T_WC_TMDB_ID_NOT_FOUND ("movie", "serie", "person")
                strwikidatatable : str
                    V2 Wikidata entity table (T_WC_WIKIDATA_MOVIE / _SERIE / _PERSON)
                strtmdbtable : str
                    TMDb table to refresh (T_WC_TMDB_MOVIE / _SERIE / _PERSON)
                stridcolumn : str
                    Primary key of strtmdbtable (ID_MOVIE / ID_SERIE / ID_PERSON)
                strimdbprefix : str
                    Prefix every IMDb id of this entity type carries, "tt" for a title
                    (movie or series), "nm" for a name (person)

                Returns:
                --------
                str
                    SQL exposing an `id` column, ready for f_runprocessscope

                ⚠ THE IMDb PREFIX IS A PARAMETER BECAUSE IT IS NOT THE SAME FOR ALL
                THREE, AND HARDCODING IT COST PROCESS 30 ITS ENTIRE FIRST RUN. On
                2026-09-15 the filter read LIKE 'tt%' for every type, so the person
                query matched zero rows: a person's P345 is a NAME id, nm0364509, never
                a title id. The failure was silent in the worst way, the process ran,
                reported no rows, wrote no count variable, and a candidate count built
                on the same mistake answered a confident 0 while the export listed 720
                persons. selenium-tmdb's three export queries had it right all along,
                'nm%' in wikidata-id-person-fix.sql and 'tt%' in the other two.

                ⚠ MIGRATED FROM V1 TO THE V2 STATEMENT MODEL, 2026-09-14, AND THE V1
                VERSION WAS BLIND. Process 23 read T_WC_WIKIDATA_MOVIE_V1, where the QID,
                the IMDb id and the TMDb id sat in three columns of one row. The SPARQL
                crawlers that filled those columns are stopped (WIKIDATA-CRAWLER-015), so
                V1 is frozen: only wikipedia-crawler still writes it, and only the image
                columns. The process could therefore rediscover nothing Wikidata had gained
                since, which is exactly the population it exists to repair.

                In V2 the two external ids are STATEMENTS, P345 for IMDb, and the entity
                lives in T_WC_WIKIDATA_<TYPE>, hence the two joins below. Measured on the
                movies: selenium-tmdb's export moved to V2 on 2026-09-01 and went from
                about 106 candidates to 20 201. On 2026-09-14 its robot re-visited 235
                movies that had been exported every day since 2026-09-02 and wrote a QID
                they already carried. The TMDb API returned the right QID for all of them,
                so only our copy was stale, and it stayed stale because this process could
                not see them.

                ⚠ THE OLD WHERE CLAUSE ALSO HID ITS OWN NULL BRANCH. It ANDed
                "V1.ID_WIKIDATA <> TMDB.ID_WIKIDATA" with "(TMDB.ID_WIKIDATA IS NULL OR
                = '')". On a NULL column the <> yields NULL, not true, so the IS NULL branch
                was unreachable and only the empty string ever matched. The comparison is
                dropped rather than repaired: "our copy is unusable" is what this process
                means, and it already implies the difference. selenium-tmdb carried the
                identical bug in its own export and fixed it on 2026-09-01. The malformed
                case (NOT REGEXP) is new here, so this candidate set now matches the one
                the exports list.

                No ambiguity guard, unlike those exports. They drop IMDb ids carrying
                several QIDs because their robot WRITES to TMDb and cannot choose between
                them; this process only re-READS TMDb, so an ambiguous record is still worth
                refreshing. DISTINCT is what matters instead: in V2 one entity can carry
                several P345 statements and several entities can share an IMDb id, and
                without it the same id would be crawled once per statement.

                ⚠ ORDER BY THE PRIMARY KEY, AND DO NOT "IMPROVE" IT TO TIM_UPDATED. The
                join on imdb.VALUE_EXTERNAL_ID survives only because the plan drives from
                the Wikidata side and probes <TMDb table>.ID_IMDB, which is indexed;
                VALUE_EXTERNAL_ID itself is NOT (only VALUE_EXTERNAL_ID_NORMALIZED(255)
                is). Ordering by TIM_UPDATED gives the optimizer a reason to walk the TMDb
                table in index order instead and probe that unindexed column once per row.
                A per-row scan of T_WC_WIKIDATA_EXTERNAL_ID_VALUE is what ran the
                selenium-tmdb container for over an hour without returning on 2026-09-02;
                it was reached there through a correlated subquery rather than through an
                ORDER BY, but the cost and the unindexed column are the same. Primary-key
                order is what the V1 version used and what the preprocess exports still
                use daily at this volume.

                The limit is a blow-up bound, not a work quota: with no LIMIT at all (the
                V1 behaviour) a bulk Wikidata import could hand this process hundreds of
                thousands of ids and monopolise a run. It sits far above the largest set
                ever observed, 20 201 movies on 2026-09-02, because a quota here would
                starve the tail: a candidate leaves this set only when TMDb really carries
                the QID, so the ones waiting on selenium-tmdb's robot stay candidates
                indefinitely and would hold the head of a primary-key ordering forever. On
                2026-09-14 the three sets held 1 873 movies, 412 series and 720 persons.
                """
                return (f"SELECT DISTINCT T1.{stridcolumn} AS id "
                        f"FROM {strwikidatatable} W "
                        "INNER JOIN T_WC_WIKIDATA_STATEMENT si ON si.ID_WIKIDATA = W.ID_WIKIDATA "
                        "AND si.ID_PROPERTY = 'P345' AND (si.`RANK` IS NULL OR si.`RANK` <> 'deprecated') "
                        "INNER JOIN T_WC_WIKIDATA_EXTERNAL_ID_VALUE imdb ON imdb.ID_STATEMENT = si.ID_STATEMENT "
                        f"INNER JOIN {strtmdbtable} T1 ON imdb.VALUE_EXTERNAL_ID = T1.ID_IMDB "
                        f"WHERE imdb.VALUE_EXTERNAL_ID LIKE '{strimdbprefix}%' "
                        "AND (T1.ID_WIKIDATA IS NULL OR T1.ID_WIKIDATA = '' "
                        "OR T1.ID_WIKIDATA NOT REGEXP '^Q[0-9]+$') "
                        + f_notfoundfilter(strentitytype, f"T1.{stridcolumn}")
                        + f"ORDER BY T1.{stridcolumn} ASC "
                        "LIMIT 50000 ")

            def f_getprocesssql(intindex):
                datnow = datetime.now(cp.paris_tz)
                strcurrentprocess = ""
                strsql = ""
                if intindex == 1:
                    strcurrentprocess = f"{intindex}: processing new collections from TMDb ID files"
                    strsql += "SELECT id FROM T_WC_TMDB_COLLECTION_ID_IMPORT "
                    strsql += "WHERE id NOT IN (SELECT ID_COLLECTION FROM T_WC_TMDB_COLLECTION WHERE DELETED = 0 AND TIM_CREDITS_COMPLETED IS NOT NULL) "
                    strsql += f_notfoundfilter("collection", "T_WC_TMDB_COLLECTION_ID_IMPORT.id")
                    strsql += "ORDER BY id ASC "
                    strsql += "LIMIT 20000 "
                elif intindex == 2:
                    strcurrentprocess = f"{intindex}: processing new movies from TMDb ID files"
                    strsql += "SELECT id FROM T_WC_TMDB_MOVIE_ID_IMPORT "
                    strsql += "WHERE id NOT IN (SELECT ID_MOVIE FROM T_WC_TMDB_MOVIE WHERE DELETED = 0 AND TIM_CREDITS_COMPLETED IS NOT NULL) "
                    strsql += f_notfoundfilter("movie", "T_WC_TMDB_MOVIE_ID_IMPORT.id")
                    strsql += "ORDER BY popularity DESC "
                    strsql += "LIMIT 20000 "
                elif intindex == 3:
                    strcurrentprocess = f"{intindex}: processing new person from TMDb ID files"
                    strsql += "SELECT id FROM T_WC_TMDB_PERSON_ID_IMPORT "
                    strsql += "WHERE id NOT IN (SELECT ID_PERSON FROM T_WC_TMDB_PERSON WHERE DELETED = 0 AND TIM_CREDITS_COMPLETED IS NOT NULL) "
                    strsql += f_notfoundfilter("person", "T_WC_TMDB_PERSON_ID_IMPORT.id")
                    strsql += "ORDER BY popularity DESC "
                    strsql += "LIMIT 20000 "
                elif intindex == 4:
                    strcurrentprocess = f"{intindex}: processing new series from TMDb ID files"
                    strsql += "SELECT id FROM T_WC_TMDB_TV_SERIE_ID_IMPORT "
                    strsql += "WHERE id NOT IN (SELECT ID_SERIE FROM T_WC_TMDB_SERIE WHERE DELETED = 0 AND TIM_CREDITS_COMPLETED IS NOT NULL) "
                    strsql += f_notfoundfilter("serie", "T_WC_TMDB_TV_SERIE_ID_IMPORT.id")
                    strsql += "ORDER BY popularity DESC "
                    strsql += "LIMIT 20000 "
                elif intindex == 12:
                    strcurrentprocess = f"{intindex}: processing new keywords from TMDb ID files"
                    strsql += "SELECT id, name FROM T_WC_TMDB_KEYWORD_ID_IMPORT "
                    strsql += "WHERE id NOT IN (SELECT ID_KEYWORD FROM T_WC_TMDB_KEYWORD WHERE DELETED = 0 AND TIM_CREDITS_COMPLETED IS NOT NULL) "
                    strsql += "ORDER BY id ASC "
                elif intindex in (22, 24, 25, 26, 27, 28):
                    delta30 = timedelta(days=30)
                    datjminus30 = datnow - delta30
                    strdatjminus30 = datjminus30.strftime("%Y-%m-%d")
                    if intindex == 22:
                        strcurrentprocess = f"{intindex}: refreshing movies"
                        strsql += "SELECT T_WC_TMDB_MOVIE.ID_MOVIE AS id FROM T_WC_TMDB_MOVIE "
                        strsql += "WHERE T_WC_TMDB_MOVIE.TIM_UPDATED < '" + strdatjminus30 + "' "
                        strsql += f_notfoundfilter("movie", "T_WC_TMDB_MOVIE.ID_MOVIE")
                        strsql += "ORDER BY T_WC_TMDB_MOVIE.TIM_UPDATED ASC "
                        strsql += "LIMIT 5000 "
                    elif intindex == 24:
                        strcurrentprocess = f"{intindex}: refreshing persons"
                        strsql += "SELECT T_WC_TMDB_PERSON.ID_PERSON AS id FROM T_WC_TMDB_PERSON "
                        strsql += "WHERE T_WC_TMDB_PERSON.TIM_UPDATED < '" + strdatjminus30 + "' "
                        strsql += f_notfoundfilter("person", "T_WC_TMDB_PERSON.ID_PERSON")
                        strsql += "ORDER BY T_WC_TMDB_PERSON.TIM_UPDATED ASC "
                        strsql += "LIMIT 5000 "
                    elif intindex == 25:
                        strcurrentprocess = f"{intindex}: refreshing collections"
                        strsql += "SELECT T_WC_TMDB_COLLECTION.ID_COLLECTION AS id FROM T_WC_TMDB_COLLECTION "
                        strsql += "WHERE T_WC_TMDB_COLLECTION.TIM_UPDATED < '" + strdatjminus30 + "' "
                        strsql += f_notfoundfilter("collection", "T_WC_TMDB_COLLECTION.ID_COLLECTION")
                        strsql += "ORDER BY T_WC_TMDB_COLLECTION.TIM_UPDATED ASC "
                        strsql += "LIMIT 5000 "
                    elif intindex == 26:
                        strcurrentprocess = f"{intindex}: refreshing companies"
                        strsql += "SELECT T_WC_TMDB_COMPANY.ID_COMPANY AS id FROM T_WC_TMDB_COMPANY "
                        strsql += "WHERE T_WC_TMDB_COMPANY.TIM_UPDATED < '" + strdatjminus30 + "' "
                        strsql += f_notfoundfilter("company", "T_WC_TMDB_COMPANY.ID_COMPANY")
                        strsql += "ORDER BY T_WC_TMDB_COMPANY.TIM_UPDATED ASC "
                        strsql += "LIMIT 5000 "
                    elif intindex == 27:
                        strcurrentprocess = f"{intindex}: refreshing networks"
                        strsql += "SELECT T_WC_TMDB_NETWORK.ID_NETWORK AS id FROM T_WC_TMDB_NETWORK "
                        strsql += "WHERE T_WC_TMDB_NETWORK.TIM_UPDATED < '" + strdatjminus30 + "' "
                        strsql += f_notfoundfilter("network", "T_WC_TMDB_NETWORK.ID_NETWORK")
                        strsql += "ORDER BY T_WC_TMDB_NETWORK.TIM_UPDATED ASC "
                        strsql += "LIMIT 5000 "
                    elif intindex == 28:
                        strcurrentprocess = f"{intindex}: refreshing series"
                        strsql += "SELECT T_WC_TMDB_SERIE.ID_SERIE AS id FROM T_WC_TMDB_SERIE "
                        strsql += "WHERE T_WC_TMDB_SERIE.TIM_UPDATED < '" + strdatjminus30 + "' "
                        strsql += f_notfoundfilter("serie", "T_WC_TMDB_SERIE.ID_SERIE")
                        strsql += "ORDER BY T_WC_TMDB_SERIE.TIM_UPDATED ASC "
                        strsql += "LIMIT 5000 "
                elif intindex == 23:
                    if strdattodayminus1 > strtmdbdatprev:
                        strcurrentprocess = f"{intindex}: refreshing movies when id wikidata is not set"
                        strsql += f_wikidataidfixsql("movie", "T_WC_WIKIDATA_MOVIE", "T_WC_TMDB_MOVIE", "ID_MOVIE", "tt")
                elif intindex == 29:
                    if strdattodayminus1 > strtmdbdatprev:
                        strcurrentprocess = f"{intindex}: refreshing series when id wikidata is not set"
                        strsql += f_wikidataidfixsql("serie", "T_WC_WIKIDATA_SERIE", "T_WC_TMDB_SERIE", "ID_SERIE", "tt")
                elif intindex == 30:
                    if strdattodayminus1 > strtmdbdatprev:
                        strcurrentprocess = f"{intindex}: refreshing persons when id wikidata is not set"
                        strsql += f_wikidataidfixsql("person", "T_WC_WIKIDATA_PERSON", "T_WC_TMDB_PERSON", "ID_PERSON", "nm")
                elif intindex == 13:
                    if strdattodayminus1 > strtmdbdatprev:
                        strcurrentprocess = f"{intindex}: refreshing lists"
                        strsql += "SELECT ID_LIST AS id, NAME FROM T_WC_TMDB_LIST "
                        strsql += "WHERE 1 = 1 "
                        strsql += f_notfoundfilter("list", "T_WC_TMDB_LIST.ID_LIST")
                elif intindex == 14:
                    strcurrentprocess = f"{intindex}: processing deleted movies"
                    strsql += "SELECT ID_MOVIE as id "
                    strsql += "FROM T_WC_TMDB_MOVIE "
                    strsql += "WHERE T_WC_TMDB_MOVIE.ID_MOVIE NOT IN ( SELECT id AS ID_MOVIE FROM T_WC_TMDB_MOVIE_ID_IMPORT ) "
                    strsql += "AND T_WC_TMDB_MOVIE.ADULT = 0 "
                    strsql += "ORDER BY ID_MOVIE "
                elif intindex == 15:
                    strcurrentprocess = f"{intindex}: processing deleted persons"
                    strsql += "SELECT ID_PERSON as id "
                    strsql += "FROM T_WC_TMDB_PERSON "
                    strsql += "WHERE T_WC_TMDB_PERSON.ID_PERSON NOT IN ( SELECT id AS ID_PERSON FROM T_WC_TMDB_PERSON_ID_IMPORT ) "
                    strsql += "AND T_WC_TMDB_PERSON.ADULT = 0 "
                    strsql += "ORDER BY ID_PERSON "
                elif intindex == 16:
                    if strdattodayminus1 > strtmdbdatprev:
                        strcurrentprocess = f"{intindex}: processing deleted series"
                        strsql += "SELECT ID_SERIE as id "
                        strsql += "FROM T_WC_TMDB_SERIE "
                        strsql += "WHERE T_WC_TMDB_SERIE.ID_SERIE NOT IN ( SELECT id AS ID_SERIE FROM T_WC_TMDB_TV_SERIE_ID_IMPORT ) "
                        strsql += "ORDER BY ID_SERIE "
                elif intindex == 17:
                    strcurrentprocess = f"{intindex}: processing new companies from TMDb ID files"
                    strsql += "SELECT id FROM T_WC_TMDB_PRODUCTION_COMPANY_ID_IMPORT "
                    strsql += "WHERE id NOT IN (SELECT ID_COMPANY FROM T_WC_TMDB_COMPANY WHERE DELETED = 0) "
                    strsql += f_notfoundfilter("company", "T_WC_TMDB_PRODUCTION_COMPANY_ID_IMPORT.id")
                    strsql += "ORDER BY id ASC "
                    strsql += "LIMIT 20000 "
                elif intindex == 18:
                    strcurrentprocess = f"{intindex}: processing new networks from TMDb ID files"
                    strsql += "SELECT id FROM T_WC_TMDB_TV_NETWORK_ID_IMPORT "
                    strsql += "WHERE id NOT IN (SELECT ID_NETWORK FROM T_WC_TMDB_NETWORK WHERE DELETED = 0) "
                    strsql += f_notfoundfilter("network", "T_WC_TMDB_TV_NETWORK_ID_IMPORT.id")
                    strsql += "ORDER BY id ASC "
                    strsql += "LIMIT 20000 "
                elif intindex == 19:
                    if not intavailabilitytablesready:
                        strcurrentprocess = f"{intindex}: provider catalogue storage unavailable, collection skipped"
                    else:
                        strcurrentprocess = f"{intindex}: refreshing movie and TV watch-provider catalogues"
                        strsql += "SELECT 1 AS id "
                elif intindex == 31:
                    strcurrentprocess = f"{intindex}: processing persons found in movie credits but with no person record"
                    strsql += "SELECT DISTINCT ID_PERSON AS id "
                    strsql += "FROM T_WC_TMDB_PERSON_MOVIE "
                    strsql += "WHERE ID_PERSON NOT IN (SELECT ID_PERSON FROM T_WC_TMDB_PERSON) "
                    strsql += f_notfoundfilter("person", "T_WC_TMDB_PERSON_MOVIE.ID_PERSON")
                    strsql += "ORDER BY ID_PERSON "
                elif intindex == 32:
                    strcurrentprocess = f"{intindex}: processing movies found in movie credits but with no movie record"
                    strsql += "SELECT DISTINCT ID_MOVIE AS id "
                    strsql += "FROM T_WC_TMDB_PERSON_MOVIE "
                    strsql += "WHERE ID_MOVIE NOT IN (SELECT ID_MOVIE FROM T_WC_TMDB_MOVIE) "
                    strsql += f_notfoundfilter("movie", "T_WC_TMDB_PERSON_MOVIE.ID_MOVIE")
                    strsql += "ORDER BY ID_MOVIE "
                elif intindex == 33:
                    strcurrentprocess = f"{intindex}: processing series found in serie credits but with no serie record"
                    strsql += "SELECT DISTINCT ID_SERIE AS id "
                    strsql += "FROM T_WC_TMDB_PERSON_SERIE "
                    strsql += "WHERE ID_SERIE NOT IN (SELECT ID_SERIE FROM T_WC_TMDB_SERIE) "
                    strsql += f_notfoundfilter("serie", "T_WC_TMDB_PERSON_SERIE.ID_SERIE")
                    strsql += "ORDER BY ID_SERIE "
                elif intindex in (34, 35, 36):
                    if not intavailabilitytablesready:
                        strcurrentprocess = f"{intindex}: availability storage unavailable, backfill skipped"
                    elif intindex == 34:
                        strcurrentprocess = f"{intindex}: backfilling all movie release dates"
                        strsql += "SELECT ID_MOVIE AS id FROM T_WC_TMDB_MOVIE "
                        strsql += "WHERE DELETED = 0 AND TIM_CREDITS_COMPLETED IS NOT NULL "
                        strsql += "AND TIM_RELEASE_DATES_COMPLETED IS NULL "
                        strsql += f_notfoundfilter("movie", "T_WC_TMDB_MOVIE.ID_MOVIE")
                        strsql += "ORDER BY POPULARITY DESC, ID_MOVIE ASC LIMIT 5000 "
                    elif intindex == 35:
                        strcurrentprocess = f"{intindex}: backfilling movie watch providers"
                        strsql += "SELECT ID_MOVIE AS id FROM T_WC_TMDB_MOVIE "
                        strsql += "WHERE DELETED = 0 AND TIM_CREDITS_COMPLETED IS NOT NULL "
                        strsql += "AND TIM_WATCH_PROVIDERS_COMPLETED IS NULL "
                        strsql += f_notfoundfilter("movie", "T_WC_TMDB_MOVIE.ID_MOVIE")
                        strsql += "ORDER BY POPULARITY DESC, ID_MOVIE ASC LIMIT 5000 "
                    elif intindex == 36:
                        strcurrentprocess = f"{intindex}: backfilling series watch providers"
                        strsql += "SELECT ID_SERIE AS id FROM T_WC_TMDB_SERIE "
                        strsql += "WHERE DELETED = 0 AND TIM_CREDITS_COMPLETED IS NOT NULL "
                        strsql += "AND TIM_WATCH_PROVIDERS_COMPLETED IS NULL "
                        strsql += f_notfoundfilter("serie", "T_WC_TMDB_SERIE.ID_SERIE")
                        strsql += "ORDER BY POPULARITY DESC, ID_SERIE ASC LIMIT 5000 "
                return strcurrentprocess, strsql

            # Time budget (in seconds) for the f_tmdbserieselectiveseasonsepisodestosql calls
            # in process 28 (refreshing series) and in the tv/changes loop (changes 53).
            # Tunable via server variable "strtmdbcrawlerseasonsepisodestimebudget": the value
            # below is only the seed used the first time the variable does not exist yet.
            strseasonsepisodestimebudgetdesc = "Time budget (seconds) for the seasons/episodes refresh in process 28 and changes-53"
            lngseasonsepisodestimebudgetdefault = 7200
            strseasonsepisodestimebudget = cp.f_getservervariable("strtmdbcrawlerseasonsepisodestimebudget",0)
            if strseasonsepisodestimebudget:
                try:
                    lngseasonsepisodestimebudgetdefault = float(strseasonsepisodestimebudget)
                except ValueError:
                    print(f"Invalid strtmdbcrawlerseasonsepisodestimebudget value '{strseasonsepisodestimebudget}', falling back to {lngseasonsepisodestimebudgetdefault}s")
            else:
                cp.f_setservervariable("strtmdbcrawlerseasonsepisodestimebudget",str(lngseasonsepisodestimebudgetdefault),strseasonsepisodestimebudgetdesc,0)
            # Initial budget kept aside so every "remaining" message can also show what it started from
            lngseasonsepisodestimebudgetinitial = float(lngseasonsepisodestimebudgetdefault)
            print(f"Seasons/episodes time budget: {lngseasonsepisodestimebudgetinitial:.0f}s")
            # Mutable container so f_executeprocessrow (nested fn) can deduct elapsed time
            # while f_runprocessscope reads the remaining value to decide when to stop.
            lngprocess28timebudgetremaining = [0.0]

            def f_executeprocessrow(intindex, row):
                lngid = row['id']
                if intindex in (1, 25):
                    tf.f_tmdbcollectiontosqleverything(lngid)
                elif intindex in (2, 22, 32):
                    tf.f_tmdbmovietosqleverything(lngid)
                elif intindex in (3, 24, 31):
                    tf.f_tmdbpersontosqleverything(lngid)
                elif intindex in (4, 33):
                    if tf.f_tmdbserietosqleverything(lngid) != tf.INT_TMDB_FETCH_OK:
                        # The series itself is gone or unreachable: its seasons and
                        # episodes would answer 34 too (TMDB-CRAWLER-027).
                        return
                    tf.f_tmdbserieselectiveseasonsepisodestosql(lngid)
                elif intindex in (23, 29, 30):
                    # ONE API CALL, NOT ELEVEN. These three processes exist to learn a
                    # single column, and the details call already carries it: every
                    # f_tmdb<entity>tosql builds its url with
                    # "append_to_response=...,external_ids" and writes ID_WIKIDATA from
                    # the payload. The matching "everything" wrapper would add ten calls
                    # (fr language, keywords, similar, recommendations, release dates,
                    # watch providers, images, two video languages) that say nothing about
                    # the wikidata id, on a candidate set re-read every day. Those
                    # enrichments stay the business of processes 22/24/28 and 34-36.
                    #
                    # The gone-id pre-check of the "everything" wrappers is not lost:
                    # f_notfoundfilter already excludes ids inside their retry window, and
                    # f_tmdbfetchclassify records a fresh 34 from inside the details call.
                    if intindex == 23:
                        tf.f_tmdbmovietosql(lngid)
                    elif intindex == 29:
                        tf.f_tmdbserietosql(lngid)
                    else:
                        tf.f_tmdbpersontosql(lngid)
                elif intindex == 34:
                    return tf.f_tmdbmoviereleasedatestosql(lngid)
                elif intindex == 35:
                    return tf.f_tmdbmoviewatchproviderstosql(lngid)
                elif intindex == 36:
                    return tf.f_tmdbseriewatchproviderstosql(lngid)
                elif intindex == 19:
                    return tf.f_tmdbwatchprovidercatalogstosql()
                elif intindex == 28:
                    if tf.f_tmdbserietosqleverything(lngid) != tf.INT_TMDB_FETCH_OK:
                        return
                    timstart = time.monotonic()
                    try:
                        tf.f_tmdbserieselectiveseasonsepisodestosql(lngid)
                    finally:
                        timelapsed = time.monotonic() - timstart
                        lngprocess28timebudgetremaining[0] -= timelapsed
                        print(f"Process 28: series {lngid} seasons/episodes took {timelapsed:.1f}s; time budget remaining: {lngprocess28timebudgetremaining[0]:.1f}s of {lngseasonsepisodestimebudgetinitial:.0f}s")
                elif intindex in (17, 26):
                    tf.f_tmdbcompanytosqleverything(lngid)
                elif intindex in (18, 27):
                    tf.f_tmdbnetworktosqleverything(lngid)
                elif intindex == 12:
                    tf.f_tmdbkeywordtosqleverything(lngid, row['name'])
                elif intindex == 13:
                    tf.f_tmdblisttosqleverything(lngid)
                elif intindex == 14:
                    if not tf.f_tmdbmovieexist(lngid):
                        tf.f_tmdbmoviedelete(lngid)
                elif intindex == 15:
                    if not tf.f_tmdbpersonexist(lngid):
                        tf.f_tmdbpersondelete(lngid)
                elif intindex == 16:
                    if not tf.f_tmdbserieexist(lngid):
                        tf.f_tmdbseriedelete(lngid)

            def f_processrowwithmysqlguard(intindex, row, strdesc):
                lngid = row['id']
                try:
                    intprocessresult = f_executeprocessrow(intindex, row)
                    return intprocessresult is not False
                except pymysql.MySQLError as e:
                    if cp.f_ismysqllocktimeout(e):
                        cp.f_handlemysqlerror(e, f"process {intindex} {strdesc} id {lngid}")
                        return False
                    raise

            # The four process loops of a run, in execution order. Declared together
            # because the resume mechanism needs the whole order before the first one
            # starts. Loop #1 (ID file import) is not in it: it resumes file by file.
            # Handling new content, missing content and refreshing some content (Loop #2)
            arrprocessscopenew = {17: 'new companies', 18: 'new networks', 19: 'watch provider catalogues', 12: 'new keywords', 1: 'new collections', 2:'new movies', 3:'new persons', 4: 'new series', 13:'refresh lists', 14:'deleted movies', 15:'deleted persons', 16: 'deleted series', 23: 'wikidata movie id fix', 29: 'wikidata serie id fix', 30: 'wikidata person id fix', 31: 'missing persons', 32: 'missing movies', 33: 'missing series', 25: 'refreshing collections', 26: 'refreshing companies', 27: 'refreshing networks'}
            #if strnow.startswith("2026-04-20"):
            #    #arrprocessscopenew = {26: 'refreshing companies', 27: 'refreshing networks'}
            #    arrprocessscopenew = {0: 'nothing'}
            # Updating changed contents (Loop #3)
            arrtmdbchanges = {51: 'movie', 52: 'person', 53: 'serie'}
            #arrtmdbchanges = {53: 'serie'}
            #arrtmdbchanges = {51: 'movie', 52:'person'}
            #arrtmdbchanges = {0: 'nothing'}
            #if strnow.startswith("2026-04-20"):
            #    arrtmdbchanges = {0: 'nothing'}
            # Handling missing images (Loop #4)
            arrmissingimages = {61: 'movie images', 62: 'person images', 63: 'serie images', 64: 'collection images', 65: 'company images', 66: 'network images', 67: 'movie lang images', 68: 'serie lang images', 69: 'collection lang images'}
            #arrmissingimages = {61: 'movie images'}
            #if strnow.startswith("2026-04-20"):
            #    arrmissingimages = {0: 'nothing'}
            # Refreshing contents (Loop #5)
            # Backfills run after the normal 30-day refresh: titles refreshed in
            # this pass already received the new snapshots and are therefore not
            # selected a second time by processes 34-36.
            arrprocessscoperefresh = {22: 'refreshing movies', 28: 'refreshing series', 24: 'refreshing persons', 34: 'movie release dates', 35: 'movie watch providers', 36: 'series watch providers'}
            #if strnow.startswith("2026-04-20"):
            #    arrprocessscoperefresh = {28: 'refreshing series', 24: 'refreshing persons'}
            arrrunorder = list(arrprocessscopenew) + list(arrtmdbchanges) + list(arrmissingimages) + list(arrprocessscoperefresh)

            # Position of the interrupted process in arrrunorder, -1 for a fresh run.
            # A process that is no longer in the order (renumbered, removed from a
            # scope) cannot be located: the run then starts from the beginning.
            lngresumeposition = -1
            if intresuming:
                if strresumeprocess.isdigit() and int(strresumeprocess) in arrrunorder:
                    lngresumeposition = arrrunorder.index(int(strresumeprocess))
                else:
                    print(f"⚠️ Interrupted process '{strresumeprocess}' is not in the run order, starting from the beginning")

            # Processes whose query is ordered by id ascending. Only for them does
            # "skip every id up to the last one finished" resume at the right place.
            # The others need no resume id: their query leaves out what was done,
            # through a completion column (TIM_CREDITS_COMPLETED, TIM_*_COMPLETED),
            # TIM_UPDATED, or the record now existing.
            arrprocessorderedbyid = {1, 12, 14, 15, 16, 17, 18, 23, 29, 30, 31, 32, 33}

            def f_resumeskip(intindex):
                """
                Tell whether the interrupted run already went past this process.

                Parameters:
                -----------
                intindex : int
                    Process number, as listed in arrrunorder

                Returns:
                --------
                bool
                    True when the process comes before the interrupted one and must be
                    skipped by this resumed run
                """
                if arrrunorder.index(intindex) < lngresumeposition:
                    print(f"{intindex}: already done by the interrupted run, skipped")
                    return True
                return False

            def f_resumeisinterrupted(intindex):
                """True for the very process the interrupted run was in."""
                return lngresumeposition >= 0 and arrrunorder.index(intindex) == lngresumeposition

            def f_resumemark(intindex):
                """
                Record that the run is now in this process, so an interruption resumes here.

                The resume id and the attempt counter belong to the interrupted process:
                they are kept while the run is still in it (a second interruption before
                its first row must not lose the position), and reset once the run moves
                on to a later process, which proves the interrupted one is past.
                """
                cp.f_setservervariable("strtmdbcrawlerresumeprocess",str(intindex),"Process the TMDb crawler is in, where it resumes after an interruption",0)
                if not f_resumeisinterrupted(intindex):
                    cp.f_setservervariable("strtmdbcrawlerresumeid","","Last id finished by the current process of the TMDb crawler, where it resumes after an interruption",0)
                    cp.f_setservervariable("strtmdbcrawlerresumeattempts","0","Consecutive resumes of the TMDb crawler on the same interrupted process",0)

            def f_runprocessscope(arrprocessscope, strprocessesexecuted):
                for intindex, strdesc in arrprocessscope.items():
                    if f_resumeskip(intindex):
                        continue
                    f_resumemark(intindex)
                    strprocessesexecuted += str(intindex) + ", "
                    cp.f_setservervariable("strtmdbcrawlerprocessesexecuted",strprocessesexecuted,strprocessesexecuteddesc,0)
                    strcurrentprocess, strsql = f_getprocesssql(intindex)
                    if strsql != "":
                        print(strcurrentprocess)
                        cp.f_setservervariable("strtmdbcrawlercurrentprocess",strcurrentprocess,"Current process in the TMDb API crawler",0)
                        print(strsql)
                        lngcount = 0
                        strdescvarname = strdesc.replace(" ","")
                        print("strdescvarname", strdescvarname)
                        strcountvarname = "strtmdbcrawlerprocess"+str(intindex)+strdescvarname+"count"
                        lngresumeid = None
                        if f_resumeisinterrupted(intindex):
                            # Carry on the interrupted count rather than restart it at 0
                            strcountprevious = cp.f_getservervariable(strcountvarname,0)
                            if strcountprevious.isdigit():
                                lngcount = int(strcountprevious)
                            if intindex in arrprocessorderedbyid and strresumeid.isdigit():
                                lngresumeid = int(strresumeid)
                                print(f"{intindex}: resuming after id {lngresumeid}, count carried on from {lngcount}")
                        if intindex == 28:
                            lngprocess28timebudgetremaining[0] = lngseasonsepisodestimebudgetinitial
                            print(f"Process 28: seasons/episodes time budget set to {lngprocess28timebudgetremaining[0]:.0f}s")
                        cursor.execute(strsql)
                        lngrowcount = cursor.rowcount
                        print(f"{lngrowcount} lines")
                        results = cursor.fetchall()
                        if lngresumeid is not None:
                            lngrowcountbefore = len(results)
                            results = [row for row in results if row['id'] > lngresumeid]
                            print(f"{lngrowcountbefore - len(results)} lines already done by the interrupted run, {len(results)} left")
                        for row in results:
                            lngid = row['id']
                            print(f"{strdesc} id: {lngid}")
                            if not f_processrowwithmysqlguard(intindex, row, strdesc):
                                continue
                            lngcount += 1
                            cp.f_setservervariable(strcountvarname,str(lngcount),"Count of rows processed for process "+str(intindex)+" : "+strdesc+"",0)
                            cp.f_setservervariable("strtmdbcrawlerresumeid",str(lngid),"Last id finished by the current process of the TMDb crawler, where it resumes after an interruption",0)
                            strnow = datetime.now(cp.paris_tz).strftime("%Y-%m-%d %H:%M:%S")
                            cp.f_setservervariable("strtmdbcrawlerdatetime",strnow,"Date and time of the last crawled record using the TMDb API",0)
                            if intindex == 28 and lngprocess28timebudgetremaining[0] < 0:
                                print(f"Process 28: time budget exhausted ({lngprocess28timebudgetremaining[0]:.1f}s remaining of {lngseasonsepisodestimebudgetinitial:.0f}s) after {lngcount} series. Stopping.")
                                break
                    print("------------------------------------------")
                return strprocessesexecuted

            # Handling new content, missing content and refreshing some content (Loop #2)
            strprocessesexecuted = f_runprocessscope(arrprocessscopenew, strprocessesexecuted)
            strsql = ""

            # Now updating changed contents (Loop #3)
            # No resume id here: the date cursor already is one. An interrupted day
            # was not advanced, so the resumed run starts that day over.
            strnowdate = datetime.now(cp.paris_tz).strftime("%Y-%m-%d")
            lngchangesseasonsepisodestimebudget = lngseasonsepisodestimebudgetinitial
            print(f"Changes loop: seasons/episodes time budget set to {lngchangesseasonsepisodestimebudget:.0f}s")
            for inttmdbchanges,strtmdbchanges in arrtmdbchanges.items():
                if f_resumeskip(inttmdbchanges):
                    continue
                f_resumemark(inttmdbchanges)
                strprocessesexecuted += str(inttmdbchanges) + ", "
                cp.f_setservervariable("strtmdbcrawlerprocessesexecuted",strprocessesexecuted,strprocessesexecuteddesc,0)
                strtmdbchangesdatevarname = "strtmdbcrawlerchanges" + strtmdbchanges + "date"
                strtmdbchangescountvarname = "strtmdbcrawlerchanges" + strtmdbchanges + "count"
                strtmdbchangesdate = cp.f_getservervariable(strtmdbchangesdatevarname,0)
                print(f"strtmdbchangesdatevarname = '{strtmdbchangesdatevarname}' ; strtmdbchangesdate = '{strtmdbchangesdate}'")
                if strtmdbchangesdate != "":
                    dattmdbchangesdate = datetime.strptime(strtmdbchangesdate, '%Y-%m-%d')
                    datprevday = dattmdbchangesdate - timedelta(days=2)
                    strtmdbchangesdate = datprevday.strftime('%Y-%m-%d')
                strcurrentprocess = f"{inttmdbchanges}: Processing {strtmdbchanges} changes from the TMDb API"
                cp.f_setservervariable("strtmdbcrawlercurrentprocess",strcurrentprocess,"Current process in the TMDb API crawler",0)
                strsqltable = ""
                if inttmdbchanges == 51:
                    # Movie changes
                    strsqltable = "T_WC_TMDB_MOVIE"
                    strtmdbchangesapi = "movie"
                elif inttmdbchanges == 52:
                    # Person changes
                    strsqltable = "T_WC_TMDB_PERSON"
                    strtmdbchangesapi = "person"
                elif inttmdbchanges == 53:
                    # TV serie changes
                    strsqltable = "T_WC_TMDB_SERIE"
                    strtmdbchangesapi = "tv"
                if strsqltable != "":
                    lngcount = 0
                    if strtmdbchangesdate == "":
                        strsql = "SELECT MIN(TIM_UPDATED) AS DATEMIN FROM " + strsqltable + " "
                        cursor.execute(strsql)
                        results = cursor.fetchall()
                        for row in results:
                            dattmdbchangesdate = row['DATEMIN']
                            strtmdbchangesdate = dattmdbchangesdate.strftime("%Y-%m-%d")
                            strtmdbchangesdate = strtmdbchangesdate[:10]
                            cp.f_setservervariable(strtmdbchangesdatevarname,strtmdbchangesdate,"Date of the last request for " + str(inttmdbchanges) + " : " + strtmdbchanges + " changes using the TMDb API",0)
                    intencoredate = True
                    while intencoredate:
                        if strtmdbchangesdate == "" or strtmdbchangesdate > strnowdate:
                            intencoredate = False
                        else:
                            # Now process changes for the given date 
                            lngpage = 1
                            lngtotalpages = 0
                            dattmdbchangesdate = datetime.strptime(strtmdbchangesdate, '%Y-%m-%d')
                            dattmdbchangesdateplus2 = dattmdbchangesdate + timedelta(days=2)
                            strtmdbchangesdateplus2 = dattmdbchangesdateplus2.strftime('%Y-%m-%d')
                            intencore = True
                            boolapifailed = False
                            while intencore:
                                strtmdbapichangesurl = "3/" + strtmdbchangesapi + "/changes?start_date=" + strtmdbchangesdate + "&end_date=" + strtmdbchangesdate + "&page=" + str(lngpage)
                                strtmdbapifullurl = cp.strtmdbapidomainurl + "/" + strtmdbapichangesurl
                                print(strtmdbapifullurl)
                                data = tf.f_tmdbfetchjson(strtmdbapifullurl, f"changes {strtmdbchangesapi} {strtmdbchangesdate} page {lngpage}")
                                if data is None or 'results' not in data or 'total_pages' not in data:
                                    print(f"Skipping {strtmdbchanges} changes for {strtmdbchangesdate}: TMDb API call failed after retries")
                                    boolapifailed = True
                                    intencore = False
                                    intencoredate = False
                                    break
                                # print(data)
                                results = data['results']
                                lngtotalpages = data['total_pages']
                                print("total_pages =",lngtotalpages)
                                for row in results:
                                    lngid = row['id']
                                    intadult = row['adult']
                                    if 1:
                                        # We can refresh this content
                                        if inttmdbchanges == 51:
                                            # Movie changes
                                            # Check if this movie was already retrieved from TMDb 2 days after it was updated on TMDb
                                            strsqlselect = "SELECT * FROM T_WC_TMDB_MOVIE WHERE ID_MOVIE = " + str(lngid) + " AND DELETED = 0 AND TIM_CREDITS_COMPLETED >= '" + strtmdbchangesdateplus2 + "' "
                                            #print(strsqlselect)
                                            cursor3.execute(strsqlselect)
                                            lngrowcount = cursor3.rowcount
                                            if lngrowcount == 0:
                                                #print("Not already retrieved so we have to update it from the TMDb API")
                                                print(f"{strtmdbchanges} changed id: {lngid}")
                                                try:
                                                    tf.f_tmdbmovietosqleverything(lngid)
                                                except pymysql.MySQLError as e:
                                                    if cp.f_ismysqllocktimeout(e):
                                                        cp.f_handlemysqlerror(e, f"changes {inttmdbchanges} {strtmdbchanges} id {lngid}")
                                                        continue
                                                    raise
                                                lngcount += 1
                                            else:
                                                results3 = cursor3.fetchall()
                                                for row3 in results3:
                                                    timupdated = row3['TIM_CREDITS_COMPLETED']
                                                    print(f"Movie {lngid} retrieved at {timupdated} so download using the TMDb API not necessary")
                                        elif inttmdbchanges == 52:
                                            # Person changes
                                            # Check if this person was already retrieved from TMDb 2 days after it was updated on TMDb
                                            strsqlselect = "SELECT * FROM T_WC_TMDB_PERSON WHERE ID_PERSON = " + str(lngid) + " AND DELETED = 0 AND TIM_CREDITS_COMPLETED >= '" + strtmdbchangesdateplus2 + "' "
                                            #print(strsqlselect)
                                            cursor3.execute(strsqlselect)
                                            lngrowcount = cursor3.rowcount
                                            if lngrowcount == 0:
                                                #print("Not already retrieved so we have to update it from the TMDb API")
                                                print(f"{strtmdbchanges} changed id: {lngid}")
                                                try:
                                                    tf.f_tmdbpersontosqleverything(lngid)
                                                except pymysql.MySQLError as e:
                                                    if cp.f_ismysqllocktimeout(e):
                                                        cp.f_handlemysqlerror(e, f"changes {inttmdbchanges} {strtmdbchanges} id {lngid}")
                                                        continue
                                                    raise
                                                lngcount += 1
                                            else:
                                                results3 = cursor3.fetchall()
                                                for row3 in results3:
                                                    timupdated = row3['TIM_CREDITS_COMPLETED']
                                                    print(f"Person {lngid} retrieved at {timupdated} so download using the TMDb API not necessary")
                                        if inttmdbchanges == 53:
                                            # Serie changes
                                            # Check if this serie was already retrieved from TMDb 2 days after it was updated on TMDb
                                            strsqlselect = "SELECT * FROM T_WC_TMDB_SERIE WHERE ID_SERIE = " + str(lngid) + " AND DELETED = 0 AND TIM_CREDITS_COMPLETED >= '" + strtmdbchangesdateplus2 + "' "
                                            #print(strsqlselect)
                                            cursor3.execute(strsqlselect)
                                            lngrowcount = cursor3.rowcount
                                            if lngrowcount == 0:
                                                #print("Not already retrieved so we have to update it from the TMDb API")
                                                print(f"{strtmdbchanges} changed id: {lngid}")
                                                try:
                                                    if tf.f_tmdbserietosqleverything(lngid) != tf.INT_TMDB_FETCH_OK:
                                                        # Gone or unreachable: skip its seasons and episodes
                                                        # rather than spend the budget on doomed calls.
                                                        continue
                                                    if lngchangesseasonsepisodestimebudget <= 0:
                                                        print(f"Skipping season/episode for series {lngid} because seasons/episodes time budget exhausted ({lngchangesseasonsepisodestimebudget:.1f}s remaining of {lngseasonsepisodestimebudgetinitial:.0f}s)")
                                                    else:
                                                        timstart = time.monotonic()
                                                        try:
                                                            tf.f_tmdbserieselectiveseasonsepisodestosql(lngid)
                                                        finally:
                                                            timelapsed = time.monotonic() - timstart
                                                            lngchangesseasonsepisodestimebudget -= timelapsed
                                                            print(f"Changes-53: series {lngid} seasons/episodes took {timelapsed:.1f}s; time budget remaining: {lngchangesseasonsepisodestimebudget:.1f}s of {lngseasonsepisodestimebudgetinitial:.0f}s")
                                                except pymysql.MySQLError as e:
                                                    if cp.f_ismysqllocktimeout(e):
                                                        cp.f_handlemysqlerror(e, f"changes {inttmdbchanges} {strtmdbchanges} id {lngid}")
                                                        continue
                                                    raise
                                                lngcount += 1
                                            else:
                                                results3 = cursor3.fetchall()
                                                for row3 in results3:
                                                    timupdated = row3['TIM_CREDITS_COMPLETED']
                                                    print(f"Serie {lngid} retrieved at {timupdated} so download using the TMDb API not necessary")
                                strnow = datetime.now(cp.paris_tz).strftime("%Y-%m-%d %H:%M:%S")
                                cp.f_setservervariable("strtmdbcrawlerdatetime",strnow,"Date and time of the last crawled record using the TMDb API",0)
                                lngpage += 1
                                if lngpage > lngtotalpages:
                                    intencore = False
                            # The count is informational and holds either way.
                            cp.f_setservervariable(strtmdbchangescountvarname,str(lngcount),"Count of " + str(inttmdbchanges) + " : " + strtmdbchanges + " changes using the TMDb API",0)
                            if boolapifailed:
                                # ⚠ THE DAY WAS ABANDONED PART WAY, SO THE CURSOR MUST NOT MOVE.
                                #
                                # Fixed 2026-09-14. boolapifailed was assigned above and read
                                # NOWHERE: the block below ran regardless, printed "fully
                                # processed" and dated the cursor to the next day. Everything
                                # after the failing page was lost, and lost for good once the
                                # 2-day rewind at the start of a run had scrolled past it.
                                #
                                # Measured the day this was found: the movie feed for
                                # 2026-09-02 was 113 pages and 11 290 ids, and 234 of the 235
                                # records selenium-tmdb re-exported every morning since that
                                # date sat in its tail pages, absent from the first 81. Their
                                # TIM_CREDITS_COMPLETED had not moved since May, so the crawler
                                # had never read them: the feed carried them, the guard below
                                # said to refresh them, and the day had been declared done.
                                #
                                # GUARD, and it is the reason this is not a bare "do not
                                # advance". Past 14 days of lag the window /changes serves is
                                # closed, the day is unrecoverable, and insisting on it would
                                # stop the catch-up forever: the crawler would stall on one
                                # dead day and stop seeing every newer change. A known loss,
                                # said out loud, beats a crawler that sees nothing.
                                lngretard = (datetime.now(cp.paris_tz).date()
                                             - datetime.strptime(strtmdbchangesdate, '%Y-%m-%d').date()).days
                                if lngretard > 14:
                                    print(f"⚠️ {strtmdbchanges} changes for {strtmdbchangesdate} failed and that "
                                          f"date is {lngretard} days behind, past the 14-day window TMDb serves. "
                                          f"Advancing the cursor: those changes are unrecoverable.")
                                    dattmdbchangesdate = datetime.strptime(strtmdbchangesdate, '%Y-%m-%d')
                                    datnextday = dattmdbchangesdate + timedelta(days=1)
                                    strtmdbchangesdate = datnextday.strftime('%Y-%m-%d')
                                    cp.f_setservervariable(strtmdbchangesdatevarname,strtmdbchangesdate,"Date of the last request for " + str(inttmdbchanges) + " : " + strtmdbchanges + " changes using the TMDb API",0)
                                else:
                                    print(f"{strtmdbchanges} changes for {strtmdbchangesdate} are incomplete, "
                                          f"cursor left where it is ({lngretard} day(s) behind). The next run "
                                          f"starts that day over.")
                            else:
                                # The current date is fully processed
                                print("The current date is fully processed")
                                dattmdbchangesdate = datetime.strptime(strtmdbchangesdate, '%Y-%m-%d')
                                print("dattmdbchangesdate=",strtmdbchangesdate)
                                datnextday = dattmdbchangesdate + timedelta(days=1)
                                strtmdbchangesdate = datnextday.strftime('%Y-%m-%d')
                                print("datnextday=",strtmdbchangesdate)
                                cp.f_setservervariable(strtmdbchangesdatevarname,strtmdbchangesdate,"Date of the last request for " + str(inttmdbchanges) + " : " + strtmdbchanges + " changes using the TMDb API",0)
                                strnowdate = datetime.now(cp.paris_tz).strftime("%Y-%m-%d")
                                if strtmdbchangesdate > strnowdate:
                                    intencoredate = False

            # Configuration for missing images processing (Loop #4)
            # Each entity type is configured with:
            # - content_table: main content table name
            # - image_table: corresponding image table name
            # - id_field: primary key field name in both tables
            # - image_fields: list of tuples (field_name, image_type) for each image path to check
            # - language: language code for the images (e.g., 'en') or 'from_table' to read from LANG column
            # - lang_field: (optional) name of the language column in content_table when language='from_table'
            missing_images_config = {
                61: {
                    'desc': 'movie images',
                    'content_table': 'T_WC_TMDB_MOVIE',
                    'image_table': 'T_WC_TMDB_MOVIE_IMAGE',
                    'id_field': 'ID_MOVIE',
                    'image_fields': [
                        ('POSTER_PATH', 'poster'),
                        ('BACKDROP_PATH', 'backdrop')
                    ],
                    'language': 'en'
                },
                62: {
                    'desc': 'person images',
                    'content_table': 'T_WC_TMDB_PERSON',
                    'image_table': 'T_WC_TMDB_PERSON_IMAGE',
                    'id_field': 'ID_PERSON',
                    'image_fields': [
                        ('PROFILE_PATH', 'profile')
                    ],
                    'language': 'en'
                },
                63: {
                    'desc': 'serie images',
                    'content_table': 'T_WC_TMDB_SERIE',
                    'image_table': 'T_WC_TMDB_SERIE_IMAGE',
                    'id_field': 'ID_SERIE',
                    'image_fields': [
                        ('POSTER_PATH', 'poster'),
                        ('BACKDROP_PATH', 'backdrop')
                    ],
                    'language': 'en'
                },
                64: {
                    'desc': 'collection images',
                    'content_table': 'T_WC_TMDB_COLLECTION',
                    'image_table': 'T_WC_TMDB_COLLECTION_IMAGE',
                    'id_field': 'ID_COLLECTION',
                    'image_fields': [
                        ('POSTER_PATH', 'poster'),
                        ('BACKDROP_PATH', 'backdrop')
                    ],
                    'language': 'en'
                },
                65: {
                    'desc': 'company images',
                    'content_table': 'T_WC_TMDB_COMPANY',
                    'image_table': 'T_WC_TMDB_COMPANY_IMAGE',
                    'id_field': 'ID_COMPANY',
                    'image_fields': [
                        ('LOGO_PATH', 'logo')
                    ],
                    'language': 'en'
                },
                66: {
                    'desc': 'network images',
                    'content_table': 'T_WC_TMDB_NETWORK',
                    'image_table': 'T_WC_TMDB_NETWORK_IMAGE',
                    'id_field': 'ID_NETWORK',
                    'image_fields': [
                        ('LOGO_PATH', 'logo')
                    ],
                    'language': 'en'
                },
                67: {
                    'desc': 'movie lang images',
                    'content_table': 'T_WC_TMDB_MOVIE_LANG',
                    'image_table': 'T_WC_TMDB_MOVIE_IMAGE',
                    'id_field': 'ID_MOVIE',
                    'image_fields': [
                        ('POSTER_PATH', 'poster'),
                        ('BACKDROP_PATH', 'backdrop')
                    ],
                    'language': 'from_table',  # Read from LANG column
                    'lang_field': 'LANG'
                },
                68: {
                    'desc': 'serie lang images',
                    'content_table': 'T_WC_TMDB_SERIE_LANG',
                    'image_table': 'T_WC_TMDB_SERIE_IMAGE',
                    'id_field': 'ID_SERIE',
                    'image_fields': [
                        ('POSTER_PATH', 'poster'),
                        ('BACKDROP_PATH', 'backdrop')
                    ],
                    'language': 'from_table',  # Read from LANG column
                    'lang_field': 'LANG'
                },
                69: {
                    'desc': 'collection lang images',
                    'content_table': 'T_WC_TMDB_COLLECTION_LANG',
                    'image_table': 'T_WC_TMDB_COLLECTION_IMAGE',
                    'id_field': 'ID_COLLECTION',
                    'image_fields': [
                        ('POSTER_PATH', 'poster'),
                        ('BACKDROP_PATH', 'backdrop')
                    ],
                    'language': 'from_table',  # Read from LANG column
                    'lang_field': 'LANG'
                }
            }

            # Helper function to process missing images for any entity type
            def process_missing_images(config, cursor, intimageindex):
                """
                Process missing images for a given entity type.

                Uses one LEFT JOIN per image field to find content rows whose
                path is not yet recorded in the image table, then inserts only
                those gaps. A progress heartbeat is emitted every 100 inserts
                (i.e. only when the insert counter has actually moved).

                Args:
                    config: Configuration dict with content_table, image_table, id_field, image_fields, language
                    cursor: Database cursor
                    intimageindex: Process index for logging

                Returns:
                    tuple: (lngcount, lnginsertcount) - total non-deleted rows
                    scanned in the content table and images inserted
                """
                strlang = config['language']
                content_table = config['content_table']
                image_table = config['image_table']
                id_field = config['id_field']
                image_fields = config['image_fields']

                use_lang_from_table = (strlang == 'from_table')
                lang_field = config.get('lang_field', 'LANG') if use_lang_from_table else None

                # A localized main image (from a *_LANG table, e.g. the French POSTER_PATH)
                # is pinned to DISPLAY_ORDER 1, never 0: position 0 is reserved for the
                # base/English image so no localized language ever nails position 0
                # (TMDB-CRAWLER-025). Base backfills (language='en') keep DISPLAY_ORDER 0.
                lngbackfillorder = 1 if use_lang_from_table else 0

                # Total rows in scope, used only for the final summary line.
                cursor.execute(f"SELECT COUNT(*) AS cnt FROM {content_table} WHERE DELETED = 0")
                lngcount = cursor.fetchone()['cnt']

                lnginsertcount = 0
                lnglastreported = 0
                strentitylabel = content_table.lower().replace('t_wc_tmdb_', '')

                for field_name, image_type in image_fields:
                    # Find every content row whose image path is missing from the image table.
                    strlangselect = f", c.{lang_field} AS ROW_LANG" if use_lang_from_table else ""
                    strsqlgaps = f"""SELECT c.{id_field} AS id, c.{field_name} AS IMAGE_PATH{strlangselect}
FROM {content_table} c
LEFT JOIN {image_table} i
  ON i.{id_field} = c.{id_field}
 AND i.IMAGE_PATH = c.{field_name}
 AND i.DELETED = 0
WHERE c.DELETED = 0
  AND c.{field_name} IS NOT NULL
  AND c.{field_name} <> ''
  AND i.ID_ROW IS NULL"""
                    cursor.execute(strsqlgaps)
                    gaps = cursor.fetchall()
                    print(f"Found {len(gaps)} missing {image_type} entries in {content_table}")

                    for row in gaps:
                        lngid = row['id']
                        image_path = row['IMAGE_PATH']
                        if use_lang_from_table:
                            row_lang = row.get('ROW_LANG') or 'en'
                        else:
                            row_lang = strlang

                        strsqlinsert = f"""INSERT INTO {image_table}
                            ({id_field}, IMAGE_PATH, TYPE_IMAGE, DELETED, DISPLAY_ORDER, DAT_CREAT, TIM_UPDATED, LANG)
                            VALUES (%s, %s, %s, 0, %s, %s, %s, %s)"""
                        # Paris time, like every other DAT_CREAT / TIM_UPDATED write (TMDB-CRAWLER-034)
                        strnow = datetime.now(cp.paris_tz).strftime("%Y-%m-%d %H:%M:%S")
                        strnowdate = datetime.now(cp.paris_tz).strftime("%Y-%m-%d")
                        cursor.execute(strsqlinsert, (lngid, image_path, image_type, lngbackfillorder, strnowdate, strnow, row_lang))
                        lnginsertcount += 1
                        print(f"Inserted missing {image_type} for {strentitylabel} {lngid}: {image_path} (lang: {row_lang})")

                        if lnginsertcount % 100 == 0:
                            conn.commit()
                            if lnginsertcount != lnglastreported:
                                print(f"Inserted {lnginsertcount} missing images so far")
                                lnglastreported = lnginsertcount

                conn.commit()
                return lngcount, lnginsertcount

            # Now handling missing images (Loop #4)
            # No resume id here either: the gap query only returns what is still missing.
            for intimageindex, strimagedesc in arrmissingimages.items():
                if f_resumeskip(intimageindex):
                    continue
                f_resumemark(intimageindex)
                strprocessesexecuted += str(intimageindex) + ", "
                cp.f_setservervariable("strtmdbcrawlerprocessesexecuted",strprocessesexecuted,strprocessesexecuteddesc,0)
                strcurrentprocess = f"{intimageindex}: processing missing {strimagedesc}"
                print(strcurrentprocess)
                cp.f_setservervariable("strtmdbcrawlercurrentprocess",strcurrentprocess,"Current process in the TMDb API crawler",0)

                # Use the helper function with configuration if this index is configured
                if intimageindex in missing_images_config:
                    config = missing_images_config[intimageindex]
                    lngcount, lnginsertcount = process_missing_images(config, cursor, intimageindex)
                else:
                    lngcount = 0
                    lnginsertcount = 0

                print(f"Completed {strimagedesc}: processed {lngcount} records, inserted {lnginsertcount} missing images")
                cp.f_setservervariable("strtmdbcrawlerprocess"+str(intimageindex)+strimagedesc.replace(' ','')+"count",str(lnginsertcount),"Count of inserted rows for process "+str(intimageindex)+" : "+strimagedesc+"",0)
                print("------------------------------------------")

            # Now handling refreshing contents (Loop #5)
            strprocessesexecuted = f_runprocessscope(arrprocessscoperefresh, strprocessesexecuted)

            strcurrentprocess = ""
            cp.f_setservervariable("strtmdbcrawlercurrentprocess",strcurrentprocess,"Current process in the TMDb API crawler",0)
            # The run reached its end: nothing to resume at the next start.
            cp.f_setservervariable("strtmdbcrawlerresumeprocess","","Process the TMDb crawler is in, where it resumes after an interruption",0)
            cp.f_setservervariable("strtmdbcrawlerresumeid","","Last id finished by the current process of the TMDb crawler, where it resumes after an interruption",0)
            cp.f_setservervariable("strtmdbcrawlerresumeattempts","0","Consecutive resumes of the TMDb crawler on the same interrupted process",0)
            # Ledger health, watched from the server-variable dashboard: a sudden jump
            # in the "new" counter means TMDb answered 34 on a batch of ids, which is
            # worth a look before the widening retry windows hide them for months.
            lngidnotfoundnew = tf.f_tmdbidnotfoundnewcount()
            lngidnotfoundactive = tf.f_tmdbidnotfoundactivecount()
            cp.f_setservervariable("strtmdbcrawleridnotfoundnewcount",str(lngidnotfoundnew),"Count of TMDb ids recorded as not found (status 34) during the last run",0)
            cp.f_setservervariable("strtmdbcrawleridnotfoundactivecount",str(lngidnotfoundactive),"Count of TMDb ids currently skipped because they answered not found (status 34)",0)
            print(f"TMDb not-found ledger: {lngidnotfoundnew} ids recorded this run, {lngidnotfoundactive} currently skipped")
            strnow = datetime.now(cp.paris_tz).strftime("%Y-%m-%d %H:%M:%S")
            cp.f_setservervariable("strtmdbcrawlerenddatetime",strnow,"Date and time of the TMDb API crawler ending",0)
            # Calculate total runtime and convert to readable format
            end_time = time.time()
            strtotalruntime = int(end_time - start_time)  # Total runtime in seconds
            cp.f_setservervariable("strtmdbcrawlertotalruntimeseconds",str(strtotalruntime),strtotalruntimedesc,0)
            readable_duration = cp.convert_seconds_to_duration(strtotalruntime)
            cp.f_setservervariable("strtmdbcrawlertotalruntime",readable_duration,strtotalruntimedesc,0)
            print(f"Total runtime: {strtotalruntime} seconds ({readable_duration})")
    print("Process completed")
except pymysql.MySQLError as e:
    cp.f_handlemysqlerror(e, "tmdb-crawler main")
