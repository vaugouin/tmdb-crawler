-- tmdb-crawler: how much one run brings in, for a video that shows the crawler at work.
-- Read-only. 1) every counter the crawler leaves in T_WC_SERVER_VARIABLE (rows handled by
-- each numbered process, sizes of the daily id files, changes read from the /changes feed),
-- with the time each was last written; these hold the latest value only, not a history.
-- 2) movies, series and persons created per day over the last 14 days (DAT_CREAT is indexed).

SELECT VAR_NAME, VAR_VALUE, TIM_UPDATED, DESCRIPTION
FROM T_WC_SERVER_VARIABLE
WHERE DELETED = 0
  AND VAR_NAME LIKE 'strtmdbcrawler%'
ORDER BY VAR_NAME;

SELECT 'movie' AS ENTITY, DAT_CREAT, COUNT(*) AS CREATED
FROM T_WC_TMDB_MOVIE
WHERE DAT_CREAT >= CURDATE() - INTERVAL 14 DAY
GROUP BY DAT_CREAT
UNION ALL
SELECT 'serie', DAT_CREAT, COUNT(*)
FROM T_WC_TMDB_SERIE
WHERE DAT_CREAT >= CURDATE() - INTERVAL 14 DAY
GROUP BY DAT_CREAT
UNION ALL
SELECT 'person', DAT_CREAT, COUNT(*)
FROM T_WC_TMDB_PERSON
WHERE DAT_CREAT >= CURDATE() - INTERVAL 14 DAY
GROUP BY DAT_CREAT
ORDER BY ENTITY, DAT_CREAT DESC;
