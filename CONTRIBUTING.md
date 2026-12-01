# Contributing

Use Python 3.12 or newer and uv. From a fresh checkout, run:

```sh
uv sync --locked
uv run --locked pytest -q -rs
uv run --locked uv build --no-sources --no-build-isolation
```

Add a focused regression test for a behavior change. Use temporary directories
for managed installations and synthetic fixtures for telemetry. Keep the
standard-library runtime and preserve compatibility with existing state.

Changes to a bundled skill need its exact source revision, license, content
hash, and redistribution evidence. Preserve upstream notices and document
local adaptations. Review shell commands and dependencies before including them.

Keep tokens, transcripts, SQLite databases, native client settings, and local
rollout journals out of changes and issue reports. For vulnerabilities, follow
[SECURITY.md](SECURITY.md).

Contributions to first-party code are submitted under [Apache-2.0](LICENSE).
Third-party material retains the terms listed in [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES).
