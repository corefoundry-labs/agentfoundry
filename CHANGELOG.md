# Changelog

## 1.6.0

- Add a local task ledger (`agentfoundry task`), capture of native usage from
  hook transcripts, late transcript recovery and offline efficiency analysis.
  Partial evidence stays out of the backtest dataset.
- Compact AUTO and stdin workflow instructions while retaining routing and
  verification requirements. Report emitted guidance size, estimated tokens,
  repeated emissions and local timing separately from provider usage.
- Security: resolve `codex`, `claude`, `git`, `node`, `uv` and `rtk` from
  absolute PATH entries only. On Windows, earlier releases could pick up an
  executable from the current directory. The client discovery probe also
  ignores programs inside the project.
- Fix a transcript reader loop on an unterminated line above the read limit.

See the [release notes](docs/release-1.6.0.md) for upgrade, rollback and
verification limits. Versions 1.3.0 to 1.5.0 were internal candidates.

## 1.2.1

- Add global onboarding via `agentfoundry setup`, with client detection,
  preview, explicit unattended consent, and opt-in NATIVE AMR.

## 1.2.0

- Compose complementary reviewed skills while preserving L0–L4 verification
  and client compatibility. Bundle Ponytail, Caveman, and five defensive
  Markdown adaptations from Trail of Bits, with pinned sources and licenses.
- Recommend a bounded first pass through relevant paths, Git changes,
  symbols and imports. Reuse current documentation references through an
  isolated metadata cache in the existing local SQLite database.
- Add per-client Telemetry Insights for recommendations, observed usage,
  available timing, context scope and knowledge reuse. Keep existing JSON
  fields and distinguish recommended, observed and verified evidence.
- Keep Adaptive Model Routing experimental and opt-in. A global setup is
  inherited by projects; project overrides remain optional.
- Document one-time installation from release assets and reversible setup
  and removal for Codex and Claude Code.

Recommendations and cache hits are not evidence of token savings or a
verified task result.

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
