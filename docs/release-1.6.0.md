# AgentFoundry 1.6.0

## Highlights

- Local task ledger. Start a prompt with a ticket key (`ABC-12 fix the parser`)
  and inspect the work with `agentfoundry task list`, `show`, `coverage` and
  `export`. Tasks stay open until you accept them.
- Native usage is read from client transcripts, including data written after
  the last hook. Incomplete records are excluded from `task export --backtest`.
- More compact AUTO guidance, with its own size and timing measurements.

## Security

Earlier releases on Windows could run `codex.exe`, `claude.exe` or another tool
found in the current directory during setup and capability probes. Upgrade, and
do not run `agentfoundry setup` or `feature probe` from an untrusted folder with
an older release.

## Upgrade and rollback

Install the release wheel with `uv tool install --force`. Existing hooks keep the
same launcher path. The task ledger adds tables to the local metrics database
and keeps existing rows. Back up `~/.agentfoundry/metrics.sqlite` first if you
want a restore point. Reinstalling the previous wheel works with the upgraded
database.

## What was verified

- The test suite on Windows and Linux (CI) and against the built wheel.
- A native check of release candidate 4, which differs from 1.6.0 only in its
  version string: one headless turn each in Claude Code 2.1.336 and Codex CLI
  0.180.0-alpha.5.1 on Windows. Both received AUTO guidance and recorded one
  attributed turn with complete usage.

## Limits of the native check

Not verified in real clients:

- native AMR delegation to a child agent;
- the model loading recommended skills;
- late transcript recovery with a real transcript (covered by tests);
- the VS Code extensions as an interface;
- multi-turn or long sessions, and native clients on Linux or macOS.

A recommendation or a recorded turn is not evidence of token savings or of a
correct result.
