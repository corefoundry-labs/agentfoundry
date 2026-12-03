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

## Telemetry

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

For the experimental project-scoped feature, see [Adaptive Model Routing](adaptive-model-routing.md).
