# Quota fixtures

These examples use invented values. The tests set the Claude file's modification
time to simulate fresh and stale writes. Codex events follow a local
`~/.codex/sessions/YYYY/MM/DD/*.jsonl` sample, with unrelated fields omitted.

- `# VERIFY:` Compare the [documented Claude status line](https://code.claude.com/docs/en/statusline)
  fields with the installed version once the cache is available.
- `# VERIFY:` Check the group names, row labels and reset timestamps against local
  [`agy usage`](https://antigravity.google/docs/cli/commands/usage/) output.
  The example follows the [reported text layout](https://ponymux.com/guides/antigravity-cli-usage-limits).
