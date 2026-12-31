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

Requires Python 3.12+ and an existing Codex or Claude Code installation.
[uv](https://docs.astral.sh/uv/getting-started/installation/) can install and
manage Python for you. Setup does not install either client.

1. Install the published wheel from [GitHub Releases](https://github.com/corefoundry-labs/agentfoundry/releases).

   ```sh
   uv tool install --managed-python --python 3.12.10 https://github.com/corefoundry-labs/agentfoundry/releases/download/v1.6.0/agentfoundry-1.6.0-py3-none-any.whl
   ```

2. Run `agentfoundry setup`. Select from detected clients, optionally enable
   NATIVE AMR, and confirm the displayed global changes. AMR is off by default
   for new installs; existing settings and project exceptions are preserved.
3. Open a new session in each configured client. In Codex, review the
   AgentFoundry hooks with `/hooks` and approve them if required. Setup does
   not grant hook trust or prove live execution.

To update, install the newer wheel with `--force` and rerun setup if needed.
If the launcher is not on PATH, run `uv tool update-shell` and open a new
terminal. See [Disable or uninstall](#disable-or-uninstall) for removal.

### Automation and troubleshooting

```sh
agentfoundry setup --dry-run
agentfoundry setup --agent codex --apply --yes
agentfoundry setup --agent both --amr --apply --yes
```

Use `--agent claude` for Claude Code only. Without a terminal, setup previews
unless both `--apply` and `--yes` are supplied. `--amr` enables NATIVE where
AMR is off; to change an existing mode explicitly, use the advanced feature
commands. The local capability check does not run inference.

If no client is detected, run `agentfoundry doctor` to check discovery.
On an ownership conflict, inspect the reported path and reconcile it manually
before retrying. Setup does not adopt or overwrite unmanaged files.
If an apply fails partway, completed steps may remain; rerun after correcting
the reported error. Use `agentfoundry status --global` to inspect local state.

## Advanced: set up AUTO manually

Install the reviewed skills for the clients you use. These explicit, global
commands work in PowerShell and POSIX shells. Replace `--apply --yes` with
`--dry-run` to preview either command. Guardian preserves existing installs
and refuses conflicts.

```sh
agentfoundry skills sync --agent codex --global --apply --yes engineering-quality-gate token-efficient-engineering incremental-implementation ponytail caveman context-engineering ce-code-review ce-simplify-code security-and-hardening property-based-testing differential-review variant-analysis sharp-edges insecure-defaults product-design-identity anti-generic-ui-review corefoundry-design-system multi-agent-handoff
agentfoundry skills sync --agent claude --global --apply --yes engineering-quality-gate token-efficient-engineering incremental-implementation ponytail caveman context-engineering ce-code-review ce-simplify-code security-and-hardening property-based-testing differential-review variant-analysis sharp-edges insecure-defaults product-design-identity anti-generic-ui-review corefoundry-design-system multi-agent-handoff systematic-debugging
```

Preview the declared hook changes, then apply them:

```sh
agentfoundry enable --dry-run
agentfoundry enable --apply --yes
agentfoundry status --global
```

For a single client, add `--agent codex` or `--agent claude` to the two
`enable` commands. Open a fresh client session in VS Code. In Codex, review and
approve the matching AgentFoundry hooks through `/hooks` where the client
exposes that control. Then work normally: AUTO supplies skill, verification and
context guidance on matching requests, with no per-task command or required
project setup. Configuration, recommendations and observations are not proof of
skill invocation or verified results.

Use `agentfoundry explain --agent codex` with a prompt on standard input to
inspect a route. Direct routing is also available:

```sh
agentfoundry route review --agent codex --complexity medium --risk low
```

`skipped` records policy omissions, `discarded` records resolution failures,
and `warnings` reports project or catalog state problems. A degraded route
retains its verification level.

Project overrides remain optional. Use `agentfoundry disable --project . --apply
--yes` to opt out of AUTO in the current project, and `agentfoundry enable
--project . --apply --yes` to remove the opt-out.

## Enable experimental Adaptive Model Routing

With AUTO set up, enable AMR once for Codex and Claude Code:

```sh
agentfoundry feature enable adaptive-model-routing --mode NATIVE --dry-run
agentfoundry feature enable adaptive-model-routing --mode NATIVE --apply --yes
agentfoundry feature status adaptive-model-routing
```

Existing and new projects inherit the global configuration automatically.
Use `--agent codex` or `--agent claude` to target one client. AMR is experimental
and starts in `OFF`. `SHADOW` records decisions without adding native guidance.
In `NATIVE`, AUTO can suggest one delegation and the client applies its own
permissions, trust rules and model availability.

For a project exception, add `--project PATH --agent CLIENT` to `feature enable`
or `feature disable`. Add `--inherit` to the project-scoped `feature disable`
to remove the exception. AUTO project opt-outs apply to AMR as well.

To remove the global AMR configuration and its managed definitions before
uninstalling, run `agentfoundry feature disable adaptive-model-routing --apply --yes`.
Remove any project exceptions with `--inherit`. See the
[AMR guide](docs/adaptive-model-routing.md) for observation hooks and examples.

## Manage skills

Global skills are available to AUTO in any project. Use `--global` to manage
them once per client. For project-specific skills or instructions, run in the
project or use `--project PATH`. Init extends existing instructions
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

## Disable or uninstall

If you enabled AMR, remove optional project overrides with `--inherit` as
described above and remove its global configuration first. Then remove AUTO
hooks before uninstalling the executable:

```sh
agentfoundry feature disable adaptive-model-routing --apply --yes
agentfoundry disable --dry-run
agentfoundry disable --apply --yes
uv tool uninstall agentfoundry
```

`disable` also removes the unchanged managed global workflow blocks while preserving
surrounding user instructions. If a block was edited, resolve the reported conflict
before removing the executable. Setup reinstalls the blocks for selected clients.
When native AUTO guidance is absent, the blocks instruct the client to pass the task
on standard input to `agentfoundry workflow --agent codex` (or `claude`); project
opt-outs and AMR mode remain in effect. Instruction following is not observable proof
of compliance. Aggregate activation counts do not identify or correlate sessions.

To remove globally installed skills as well, before uninstalling the executable
use `agentfoundry skills uninstall SKILL_ID --agent CLIENT --global --dry-run`
and then repeat with `--apply --yes` for the owned skills you want quarantined.
Existing unmanaged skills and local telemetry are not removed by uninstall.
To restore an earlier CLI version, install its retained wheel with
`uv tool install --force PATH_TO_WHEEL` and inspect `agentfoundry status`.

## Read local telemetry

```sh
agentfoundry telemetry summary
agentfoundry telemetry summary --by session
agentfoundry telemetry summary --by session --agent codex --json
agentfoundry telemetry compare BASELINE_SESSION_ID COMPARISON_SESSION_ID
```

Session and AUTO turn rows are ordered by observed UTC start. JSON exposes the
full keyed pseudonyms for filtering and comparison. The AUTO rows link to
session IDs and report turn timing, verification guidance, and recommendations.
Session rows report observed client token totals. Missing values are left empty.
If authorized local logs have not been collected, use
`agentfoundry telemetry collect --agent all` once to backfill supported evidence.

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

### Task ledger

With AUTO enabled, hooks group turns by a ticket key at the start of a prompt (for
example `ABC-12 fix the parser`). Inspect them with `agentfoundry task list`,
`task show ABC-12`, `task coverage` and `task export`. Tasks stay open until you
accept them. Records with partial usage are excluded from `task export --backtest`.
