---
name: ce-simplify-code
description: Simplify a changed code path while preserving its observable behavior.
---

This AgentFoundry adaptation reviews changes inline. Identify avoidable branching, indirection, or duplication within the requested diff. Prefer a small change with a clear readability or maintenance benefit. Preserve external behavior, error handling, permissions, and useful regression coverage. Report before editing when the user asked for a review. Verify relevant tests after authorized edits and report any gaps.

Do not contact peers, spawn reviewers, commit or publish.
