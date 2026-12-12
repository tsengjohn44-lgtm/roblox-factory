# GitHub CLI recordings

These are reduced, anonymized JSON responses from read-only `gh api` calls
using GitHub CLI 2.102.0. Collection endpoints use `--paginate --slurp`, so
the outer array contains one entry per page. A check page is an object with
`total_count` and `check_runs`. Other list endpoints return arrays.

- `pull.json`, `files.json`, `checks.json` and `labels.json` come from the
  coordinator repository and the merged M4 pull request.
- `issue.json`, `comments.json`, `reviews.json` and `review_comments.json`
  use the public [GitHub CLI repository](https://github.com/cli/cli) as the
  coordinator had no standalone issues or submitted reviews to record.

Only fields consumed by the client or useful for validating structure were
retained. Identities, free text, repository references, hashes, URLs and IDs
use example values. Tests vary these records for pagination, open PRs, pending
or failed checks, review decisions and protected files. Write responses are
simulated. No test invokes GitHub or the real CLI.
