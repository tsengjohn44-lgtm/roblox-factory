# Rules for agents working on roblox-factory
- Read CODEX_BUILD.md first. Build only the milestone you were asked for.
- Never implement files marked HUMAN-OWNED. Write interfaces, stubs, baselines and spec tests only.
- Every module gets unit tests. Use fixtures for anything external (CLIs, files, GitHub).
- No network calls in tests. No real agent CLIs in tests; use runners/fake.py.
- If a CLI flag, file format or API detail is not confirmed, write it as a config value or fixture, mark it `# VERIFY:`, and list it in the PR description.
- ruff clean, pytest green (-m "not human") before opening a PR.
- Never touch .github/ without saying so in the PR title.
