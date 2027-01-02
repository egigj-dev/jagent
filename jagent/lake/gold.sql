-- Gold: for each month a job was first seen, role and skill, how many postings name the skill.
CREATE TABLE gold AS
SELECT date_trunc('month', first_seen)::DATE AS month, role, patterns.name AS skill,
    count(*) AS postings,
    count(*) FILTER (list_contains(silver.skills, patterns.name)) AS postings_with_skill,
    postings_with_skill / postings AS share
-- Every job meets every skill, so a skill nobody asked for is kept as 0 and a drop to zero stays visible.
FROM silver CROSS JOIN patterns
-- A posting without text cannot name a skill, so it is left out of the total too.
WHERE has_text
GROUP BY ALL
ORDER BY month, role, skill;
