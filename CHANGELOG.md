# Changelog

## 1.1.1

- Use one catalog load for each AUTO route and its installed-skill check.
- Report policy skips, resolution failures, and warnings in dedicated route
  fields while preserving the required verification level.
- Display observed session timestamps and correlated AUTO turns in chronological
  order. Text uses short pseudonyms and JSON provides the full identifiers.
- Read cumulative Codex usage without adding context snapshots. Retain Claude
  message deduplication and label the provider-specific input breakdown.
- Add distribution notices, contributor and security guidance, and locked
  Windows and Linux CI checks.
- Confirm AUTO in Codex CLI through a maintainer-accepted live turn with
  session and turn correlation. Claude Code CLI passed an isolated live
  turn. The VS Code extensions remain unverified.
  See the [compatibility matrix](docs/capabilities.md).

## 1.1.0

- Add opt-in native Codex and Claude Code hooks, local prompt classification,
  replay-safe AUTO routing where event IDs are available, and incremental
  collection of allowlisted telemetry.
- Add explicit, optional RTK integration for supported Windows Git operations.
