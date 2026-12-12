-- A missing gauge or a counter reset is unknown usage, not negative usage.
CREATE VIEW usage_per_task AS
SELECT id AS attempt_id, game, issue, agent, job_type, model_tier, brain_id, started_at,
       CASE WHEN quota_after >= quota_before THEN quota_after - quota_before END AS usage_pct
FROM attempts WHERE ended_at IS NOT NULL;

-- Count each agent PR once, even if it has multiple jobs or no result yet.
CREATE VIEW first_pass_check_rate AS
WITH prs AS (
    SELECT DISTINCT game, pr_number FROM jobs WHERE pr_number IS NOT NULL
), ranked AS (
    SELECT *, row_number() OVER (
        PARTITION BY game, pr_number ORDER BY started_at, run_id
    ) AS position FROM checks
)
SELECT game, count(*) AS total, sum(coalesce(passed, 0)) AS passed,
       avg(coalesce(passed, 0)) AS rate
FROM prs LEFT JOIN ranked USING (game, pr_number)
WHERE position = 1 OR position IS NULL
GROUP BY game;

CREATE VIEW review_rejection_rate AS
SELECT game, count(*) AS total, sum(state = 'changes_requested') AS rejected,
       avg(state = 'changes_requested') AS rate
FROM reviews GROUP BY game;

CREATE VIEW escaped_bugs AS
SELECT j.game, count(*) AS bugs
FROM jobs j
WHERE 'punch' IN (SELECT value FROM json_each(j.labels))
  AND 'escaped' IN (SELECT value FROM json_each(j.labels))
  AND EXISTS (SELECT 1 FROM jobs m WHERE m.game = j.game AND m.merged_at < j.created_at)
GROUP BY j.game;

CREATE VIEW human_minutes_per_game AS
SELECT game, sum(minutes) AS minutes FROM human_time GROUP BY game;

CREATE VIEW idea_to_publish_time AS
SELECT game, min(created_at) AS planned_at, published_at,
       strftime('%s', published_at) - strftime('%s', min(created_at)) AS seconds
FROM jobs LEFT JOIN publications USING (game)
WHERE job_type = 'plan' GROUP BY game, published_at;

CREATE VIEW dollars_per_game AS
WITH counts AS (
    SELECT game, substr(started_at, 1, 7) AS month, count(*) AS attempts
    FROM attempts GROUP BY game, month
)
SELECT game, month, attempts,
       dollars * attempts / sum(attempts) OVER (PARTITION BY month) AS dollars
FROM counts LEFT JOIN subscription_costs USING (month);
