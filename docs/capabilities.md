# Compatibility

## Native AUTO

The live CLI evidence below dates from 1.1.1. For 1.2.0, automated tests
exercise native event payloads for both clients without model inference;
that does not attest to live invocation inside the VS Code extensions.

| Client surface | Status | Evidence |
| --- | --- | --- |
| Codex CLI | Accepted | Maintainer confirmed a live AUTO turn after native hook approval. The route was recorded and correlated with its session. |
| Codex extension for VS Code | Unverified | Requires a fresh conversation in the extension to confirm hook execution and correlation. |
| Claude Code CLI | Verified | A live turn in an isolated test recorded a single AUTO route with turn duration. |
| Claude Code extension for VS Code | Unverified | Requires a fresh conversation in the extension to confirm hook execution and correlation. |

## External capabilities

The [registry](../skills.lock.json) records review state and distribution
policy. The [upstream catalog](../catalog/upstream.json) records source pins.
An approved file can be inspected or installed through the CLI. Client
discovery, invocation and execution are separate checks.

| Integration | Scope and limits |
| --- | --- |
| Figma | Use the existing official plugin. Its skills are not bundled. File-level validation requires a writable test file or an authorized source node, depending on the task. |
| Playwright | Use the existing project test harness or an independently reviewed, pinned MCP installation. AgentFoundry does not install an executable candidate from the catalog. |
| Playwright Interactive | The reviewed setup required a weaker sandbox. It remains blocked. |
| RTK | The pinned Windows executable supports explicit read-only Git operations. It is distributed separately. |
| Audiovisual and scientific skills | Continue to use existing native installs and project configuration. They are outside AgentFoundry's managed scope. |
