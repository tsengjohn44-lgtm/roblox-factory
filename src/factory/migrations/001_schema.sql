-- All timestamps use UTC ISO 8601. Issue and pull request numbers are repo-local.
CREATE TABLE jobs (
    game TEXT NOT NULL,
    issue INTEGER NOT NULL CHECK (issue > 0),
    job_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    state TEXT NOT NULL,
    labels TEXT NOT NULL,
    assigned_agent TEXT,
    pr_number INTEGER CHECK (pr_number > 0),
    pr_author TEXT,
    merged_at TEXT,
    PRIMARY KEY (game, issue)
);

CREATE TABLE brain_versions (
    id INTEGER PRIMARY KEY,
    scheduler TEXT NOT NULL CHECK (scheduler IN ('baseline', 'human')),
    estimator TEXT NOT NULL CHECK (estimator IN ('baseline', 'human')),
    fixer TEXT NOT NULL CHECK (fixer IN ('baseline', 'human')),
    UNIQUE (scheduler, estimator, fixer)
);

CREATE TABLE attempts (
    id TEXT PRIMARY KEY NOT NULL,
    game TEXT NOT NULL,
    issue INTEGER NOT NULL,
    agent TEXT NOT NULL,
    model_tier TEXT NOT NULL CHECK (model_tier IN ('cheap','standard','strong')),
    job_type TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT CHECK (ended_at >= started_at),
    outcome TEXT CHECK (outcome IN ('success','failure','limit','timeout','cancelled')),
    quota_before REAL CHECK (quota_before BETWEEN 0 AND 100),
    quota_after REAL CHECK (quota_after BETWEEN 0 AND 100),
    brain_id INTEGER NOT NULL REFERENCES brain_versions(id),
    CHECK ((ended_at IS NULL) = (outcome IS NULL)),
    FOREIGN KEY (game, issue) REFERENCES jobs(game, issue)
);
CREATE INDEX attempts_by_job ON attempts(game, issue, started_at);

CREATE TABLE quota_readings (
    agent TEXT NOT NULL,
    used_pct_5h REAL CHECK (used_pct_5h BETWEEN 0 AND 100),
    used_pct_week REAL CHECK (used_pct_week BETWEEN 0 AND 100),
    resets_at_5h TEXT,
    resets_at_week TEXT,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    trust REAL NOT NULL CHECK (trust BETWEEN 0 AND 1),
    PRIMARY KEY (agent, observed_at, source)
);

-- One aggregated required-check result per PR run, including reruns.
CREATE TABLE checks (
    game TEXT NOT NULL,
    pr_number INTEGER NOT NULL CHECK (pr_number > 0),
    run_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    PRIMARY KEY (game, pr_number, run_id)
);

CREATE TABLE reviews (
    game TEXT NOT NULL,
    pr_number INTEGER NOT NULL CHECK (pr_number > 0),
    review_id TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    state TEXT NOT NULL,
    PRIMARY KEY (game, pr_number, review_id)
);

CREATE TABLE human_time (
    id INTEGER PRIMARY KEY,
    game TEXT NOT NULL,
    logged_at TEXT NOT NULL,
    minutes INTEGER NOT NULL CHECK (minutes > 0),
    note TEXT NOT NULL
);

CREATE TABLE publications (
    game TEXT PRIMARY KEY NOT NULL,
    published_at TEXT NOT NULL
);

-- A price change in a later month must not rewrite historical reports.
CREATE TABLE subscription_costs (
    month TEXT PRIMARY KEY NOT NULL,
    dollars REAL NOT NULL CHECK (dollars >= 0)
);
