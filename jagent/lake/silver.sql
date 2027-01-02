-- Silver: one clean row per job. bronze holds every saved version of a posting; patterns maps a skill to a pattern.
CREATE TABLE silver AS
WITH versions AS (
    SELECT *, coalesce(dedupe_key, source || ':' || source_id) AS job_key,
        -- Tags go first, so a word inside a link address is not mistaken for a requirement.
        trim(regexp_replace(regexp_replace(coalesce(description, ''), '<[^>]*>', ' ', 'g'),
                            '(&nbsp;|\s)+', ' ', 'g')) AS text
    FROM bronze
), jobs AS (
    SELECT job_key, company, title, text,
        min(first_seen) OVER (PARTITION BY job_key) AS first_seen,
        max(last_seen) OVER (PARTITION BY job_key) AS last_seen
    FROM versions
    -- Keep the newest version that has text: some listings repeat a job without its description.
    QUALIFY row_number() OVER (PARTITION BY job_key ORDER BY text = '', last_seen DESC, source, source_id) = 1
)
SELECT job_key, company, title, text, text <> '' AS has_text, first_seen, last_seen,
    -- The first match wins: "Data Scientist / AI Engineer" is ML, "AI Data Engineer" is data.
    CASE
        WHEN regexp_matches(title, '(?i)\b(machine learning|ml|mlops|data scien\w+|deep learning|computer vision)\b')
            THEN 'ml_engineer'
        WHEN regexp_matches(title, '(?i)\b(data|analytics|etl|bi|dwh|databricks|snowflake)\b.*\bengineer')
            THEN 'data_engineer'
        WHEN regexp_matches(title, '(?i)\b(ai|llm|genai|generative|nlp|agentic|agent engineer)\b')
            THEN 'ai_engineer'
        ELSE 'other'
    END AS role,
    coalesce((SELECT list(name ORDER BY name) FROM patterns WHERE regexp_matches(text, pattern)), []) AS skills
FROM jobs;
