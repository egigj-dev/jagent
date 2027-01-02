-- Quality checks: returns the name and number of bad rows of each failed check; no rows means publish.
SELECT name, bad_rows FROM (
    SELECT 'posting without a source or ID' AS name, count(*) AS bad_rows
    FROM bronze WHERE source IS NULL OR source_id IS NULL
    UNION ALL
    SELECT 'job listed twice', count(*) - count(DISTINCT job_key) FROM silver
    UNION ALL
    SELECT 'job lost between bronze and silver', count(DISTINCT coalesce(dedupe_key, source || ':' || source_id))
    FROM bronze WHERE coalesce(dedupe_key, source || ':' || source_id) NOT IN (SELECT job_key FROM silver)
    UNION ALL
    SELECT 'first seen is missing, in the future or after last seen', count(*)
    FROM silver, settings WHERE first_seen IS NULL OR first_seen > now OR first_seen > last_seen
    UNION ALL
    -- A source that changes its format usually shows up as postings that lose their text.
    SELECT 'more than half of the jobs have no text', count(*) FILTER (NOT has_text)
    FROM silver HAVING count(*) FILTER (NOT has_text) > count(*) / 2
) WHERE bad_rows > 0;
