<p align="center">
  <img src="assets/branding/agentfoundry-logo.svg" alt="AgentFoundry logo" width="128">
</p>

<h1 align="center">AgentFoundry</h1>

<p align="center"><strong>Adaptive engineering infrastructure for AI coding agents.</strong></p>

<p align="center">Local-first. Adaptive. Evidence-driven.</p>

<p align="center">
  <a href="https://github.com/corefoundry-labs/agentfoundry/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/corefoundry-labs/agentfoundry"></a>
  <a href="LICENSE"><img alt="Apache-2.0 license" src="https://img.shields.io/badge/License-Apache--2.0-blue"></a>
  <img alt="Python 3.12 or newer" src="https://img.shields.io/badge/Python-3.12%2B-blue">
</p>

<p align="center">
  <a href="#install">Installation</a> ·
  <a href="docs/integration.md">Integration</a> ·
  <a href="docs/capabilities.md">Compatibility</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

AgentFoundry is a local Python CLI that manages reviewed skills for Codex and
Claude Code, recommends verification checks, and reports observed usage from
native client logs. Its core runs with the Python standard library.

## Install

Use Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). From a source checkout:

```sh
uv sync --locked
uv build --no-sources
uv tool install --managed-python --python 3.12.10 ./dist/agentfoundry-1.1.1-py3-none-any.whl
agentfoundry --version
agentfoundry status
```

For a local upgrade, add `--force` to the install command. On Windows, a
uv-managed Python avoids relying on a Windows Store alias in a restricted
client process. If the launcher is outside your PATH, run `uv tool update-shell`
and open a new shell.

Use `agentfoundry doctor` for executable discovery and `agentfoundry status
--probe` for native catalog checks. Catalog discovery and hook execution are
separate checks. Use `--json` for structured output.

## Enable or disable AUTO

Preview the declared hook changes, then apply them:

```sh
agentfoundry enable --dry-run
agentfoundry enable --apply --yes
agentfoundry status
```

Start a fresh Claude Code session. In Codex, review and approve the exact
AgentFoundry hooks through `/hooks`, then start a fresh session. AUTO uses the
client's native hook policy and supplies guidance on matching technical prompts.
An installed skill is a recommendation until the client invokes it.

Use `agentfoundry explain --agent codex` with a prompt on standard input to
inspect a route. Direct routing is also available:

```sh
agentfoundry route review --agent codex --complexity medium --risk low
```

`skipped` records policy omissions, `discarded` records resolution failures,
and `warnings` reports project or catalog state problems. A degraded route
retains its verification level.

Preview hook removal with `agentfoundry disable --dry-run`, then use
`agentfoundry disable --apply --yes`. To opt out one project, pass
`--project .` to `disable` from that project. Use `enable --project .` to undo
the opt-out. To uninstall, disable AUTO first, then run
`uv tool uninstall agentfoundry`. To restore an earlier CLI version, install its
retained wheel with `uv tool install --force PATH_TO_WHEEL` and inspect
`agentfoundry status`. See [client integration](docs/integration.md) for details.

## Manage project skills

Run in the project or use `--project PATH`. Init extends existing instructions
and reuses pinned global skills. Managed project changes have their own rollback.

```sh
agentfoundry init --profile ENGINEERING --dry-run
agentfoundry init --profile ENGINEERING --apply --yes
agentfoundry skills list --status approved
agentfoundry skills sync --profile ENGINEERING --agent codex --dry-run
agentfoundry init --rollback --dry-run
agentfoundry init --rollback --apply --yes
```

Use `--global` explicitly for global skill changes. Uninstall moves owned,
unchanged skills to quarantine. Use `skills restore` with the returned
transaction ID and its original scope.

## Read local telemetry

```sh
agentfoundry telemetry collect --agent all
agentfoundry telemetry summary --by session
agentfoundry telemetry summary --by session --agent codex --json
agentfoundry telemetry compare BASELINE_SESSION_ID COMPARISON_SESSION_ID
```

Session and AUTO turn rows are ordered by observed UTC start. JSON exposes the
full keyed pseudonyms for filtering and comparison. The AUTO rows link to
session IDs and report turn timing, verification guidance, and recommendations.
Session rows report observed client token totals. Missing values are left empty.

Codex records accumulated session usage. Its total input includes cached input,
and its output includes reasoning. Claude reports uncached input, cache reads,
and cache writes separately. Total Claude input combines those three fields when
all are available. Claude output is reported as provided, with separate reasoning
unavailable in the supported transcript format. Neither client's local counts
measure provider quota or billing.

The default database is `~/.agentfoundry/metrics.sqlite`. Use `--db` for an
isolated database and `--logs` for fixtures. Existing databases and pseudonyms
are supported. Recollection can backfill timestamps. Older Codex counts retain
their recorded provenance. When validating old logs with context-only records,
use a fresh isolated database to exclude values collected by older versions.

## Project policies

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and
[CHANGELOG.md](CHANGELOG.md). First-party code is under [Apache-2.0](LICENSE).
Bundled third-party skills retain their [original licenses](THIRD_PARTY_NOTICES).
