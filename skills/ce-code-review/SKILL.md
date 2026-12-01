---
name: ce-code-review
description: Review a local diff for actionable defects and regression risks.
---

This AgentFoundry adaptation uses a single local review. Bound the review to the requested diff and read the relevant tests and caller contracts. Trace correctness, permissions, data consistency and regressions through normal and failure paths. Report findings in severity order with location, evidence, impact and a minimal remedy. Omit speculative or cosmetic findings. Report any essential checks that could not run.

Keep this review read-only unless the user asks to apply findings. Do not contact peers, spawn reviewers, commit or publish.
