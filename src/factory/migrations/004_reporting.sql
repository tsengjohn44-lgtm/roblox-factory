-- Older jobs have no PR creation timestamp. Use the first known check, or the
-- issue's creation if no run has been recorded. Reruns never start a new cohort.
ALTER TABLE jobs ADD COLUMN pr_created_at TEXT;

CREATE VIEW pr_results AS
WITH prs AS (
    SELECT game, pr_number, min(pr_created_at) AS opened, min(created_at) AS filed
    FROM jobs WHERE pr_number IS NOT NULL GROUP BY game, pr_number
), ranked AS (
    SELECT *, row_number() OVER (
        PARTITION BY game, pr_number ORDER BY started_at, run_id
    ) AS position FROM checks
)
SELECT game, pr_number, coalesce(opened, started_at, filed) AS opened_at, passed
FROM prs LEFT JOIN ranked USING (game, pr_number)
WHERE position = 1 OR position IS NULL;

DROP VIEW first_pass_check_rate;
CREATE VIEW first_pass_check_rate AS
SELECT game, count(*) AS total, sum(coalesce(passed, 0)) AS passed,
       avg(coalesce(passed, 0)) AS rate
FROM pr_results GROUP BY game;

-- A complete snapshot can be empty. Keep these reports out of the agent queue.
CREATE TABLE playtest_snapshots (
    game TEXT PRIMARY KEY NOT NULL,
    escaped_json TEXT NOT NULL CHECK (json_valid(escaped_json))
);

CREATE VIEW escaped_issues AS
WITH candidates AS (
    SELECT game, CAST(e.key AS INTEGER) AS issue, e.value AS created_at
    FROM playtest_snapshots, json_each(escaped_json) e
    UNION ALL
    SELECT game, issue, created_at FROM jobs j
    WHERE NOT EXISTS (SELECT 1 FROM playtest_snapshots s WHERE s.game = j.game)
      AND 'punch' IN (SELECT value FROM json_each(j.labels))
      AND 'escaped' IN (SELECT value FROM json_each(j.labels))
)
SELECT * FROM candidates c
WHERE EXISTS (SELECT 1 FROM jobs m WHERE m.game = c.game AND m.merged_at < c.created_at);

DROP VIEW escaped_bugs;
CREATE VIEW escaped_bugs AS
SELECT game, count(*) AS bugs FROM escaped_issues GROUP BY game;
