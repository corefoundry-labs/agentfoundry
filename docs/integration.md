# Integration

## Native AUTO

AgentFoundry writes managed entries in `hooks.json` under `CODEX_HOME` or
`~/.codex`, and in `settings.json` under `CLAUDE_CONFIG_DIR` or `~/.claude`.
Use `enable --dry-run` and `disable --dry-run` to preview changes.
Disable removes exact owned hook groups and preserves other client settings.
Review Codex's entries in `/hooks`. A new or changed hook definition may require
approval again. Claude Code loads hooks from its effective settings.

A local bilingual classifier reads bounded project metadata and sends
`UserPromptSubmit` guidance through the client's native mechanism. Purely
audiovisual and scientific requests continue through their existing workflows.
AgentFoundry manages only its own entries and leaves existing skills available.

Prompt and turn IDs allow replay-safe recording when the client supplies them.
Without an ID, guidance can still be delivered, while correlation and replay
deduplication are unavailable. Transcript events are sampled in bounded slices.
Supported Claude Skill calls can be reported as observed. A recommendation is
not evidence of invocation or successful verification.

Official references
[Codex hooks](https://developers.openai.com/codex/hooks) and
[Claude Code hooks](https://code.claude.com/docs/en/hooks).

### Engineering skills

For eligible low-risk engineering turns, AUTO can recommend Ponytail full for
implementation scope and moderate Caveman for concise chat responses. The
reviewed Markdown adaptations apply to the current turn. They preserve the
verification level and work alongside the engineering quality gate. The
token-efficiency skill continues to manage context on high-complexity turns.
Scientific, audiovisual, design, accessibility and high-risk work retain their
existing guidance.

AUTO composes skills in the existing deterministic router. It uses
incremental implementation for feature work, complements diff review with
change-impact analysis, and prefers one focused workflow for repeated logic
defects, critical invariants, insecure defaults, or API misuse. Specific
security workflows take precedence over general efficiency guidance. Claude
can use the governed systematic-debugging adaptation; Codex retains its native
Superpowers skill rather than installing a duplicate.

The five Trail of Bits adaptations are CC-BY-SA-4.0 Markdown only. No plugin,
commands, scripts, or delegated workflow are installed. Sync the five IDs through
Guardian at global scope for each client; projects inherit them without setup.

Install the two skills once for each client through Guardian:

```sh
agentfoundry skills sync ponytail caveman --agent codex --global --dry-run
agentfoundry skills sync ponytail caveman --agent claude --global --dry-run
agentfoundry skills sync ponytail caveman --agent codex --global --apply --yes
agentfoundry skills sync ponytail caveman --agent claude --global --apply --yes
```

AUTO checks installed copies against the catalog before recommending them.
Review the upstream revisions, licenses, and source hashes in
[the upstream catalog](../catalog/upstream.json).

### Repository context recommendations

AUTO can suggest a first pass for repository work. It ranks explicit paths,
relevant staged or unstaged tracked changes, matching local symbols and nearby
imports. It scans bounded directories and reads at most eight small source files
on a focused pass or twelve for explicit cross-repository requests. Start with
the suggested paths and expand to callers or tests when the task or verification
requires it. These hints are not an access restriction or a repository index.

The existing hook delivers up to four paths for focused scope or eight for
expanded scope. It records only the scope and counts as part of existing turn
guidance, not the paths, symbols, snippets, or actual model context. Hook
replays reuse the saved summary without scanning the repository again.

For relevant tasks, Context Router also points to existing instructions,
architecture notes and ADRs, build/test configuration, dependency manifests,
or troubleshooting notes. References marked **documented** describe a matching
topic in the source; **inferred** means the match came from its name or role.
Neither status means the instructions were executed or the outcome verified.
Early obsolete/superseded markers exclude references from the recommendations.

Correlated AUTO turns can share a small metadata cache between Codex and
Claude Code in the existing local SQLite file. It retains only keyed project
and source identifiers, fingerprints, and allowlisted topics/status. It
rechecks bounded source bytes before reuse, so moving, deleting, or editing a
source cannot reuse its previous metadata for a different document. It sends
references, not file contents or commands, and never writes consumer files.
Telemetry Insights counts suggestions, metadata cache hits and obsolete
references excluded, not model use or savings.

## Telemetry

`status` reports the configuration of AUTO and AMR, and whether eligible AUTO
routes can use Skill Composition and Context Router. It does not certify that
a client executed a hook or invoked a skill.

`telemetry summary` adds a per-client view and an additive `insights` JSON
object; existing usage and runtime fields are unchanged. The view shows
project aliases and up to eight recorded UTC week buckets. Undated sessions
are counted separately. Skill recommendations count turns; sampled Claude
Skill calls count distinct sessions per skill, not invocations. Model
recommendations, observed session models, and managed child models are
separate. An advanced-tier recommendation is not proof of escalation, and a
child stop is not a verified task result. `--model` filters by the observed
parent-session model. Session and child token counts have different coverage
and are not added together or used to estimate savings.

`telemetry summary --by session` shows session-level counters and a separate
AUTO turn section. JSON exposes full keyed pseudonyms. Join a turn's `session`
to the session row's `run_id` for the same `agent`. Some AUTO turns have no
matching usage row yet. Session start is the earliest observed timestamp. Session
finish is available after an observed SessionEnd hook for a tracked session.
A later observation clears the previously displayed finish until another end
is recorded. Turn finish is derived from an observed duration for that turn.

Codex uses cumulative counters and keeps the highest observed value per field.
A standalone last-usage snapshot cannot establish a session total. Cache writes
are available when the client's log includes that field. Claude combines
deduplicated assistant message usage and exposes cache-read and cache-write
input separately. Missing logs or fields stay unavailable. Use a fresh database
to revalidate legacy Codex data if its stored totals came from older collector
fallbacks. Provider billing and quota are separate sources.

[Codex token usage source](https://github.com/openai/codex/blob/main/codex-rs/tui/src/token_usage.rs)
and [Claude prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)
describe the provider-specific input fields.

## Optional integrations

The Windows RTK wrapper supports explicit `agentfoundry rtk status`, `diff`
and `check` commands. Supply an already reviewed RTK v1.3.0 executable to
`agentfoundry enable --rtk PATH --dry-run`, then apply if the plan matches.
The CLI validates the pinned digest. Use `--raw` for the corresponding Git
command. RTK is optional and its binaries are distributed upstream.
[RTK v1.3.0](https://github.com/rtk-ai/rtk/releases/tag/v1.3.0)

The [external capability notes](capabilities.md) and [catalog](../catalog/upstream.json)
record pins and compatibility limits. Use the client's existing approval flow
for external integrations.

## Experimental Adaptive Model Routing

AMR is an experimental global opt-in for Codex and Claude Code. Projects inherit
the global settings and can override them per client. AUTO opt-outs take priority.
See [Adaptive Model Routing](adaptive-model-routing.md) for setup and exceptions.
