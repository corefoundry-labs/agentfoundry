---
name: ponytail
description: Apply Ponytail full to keep a selected engineering change small, complete, readable, and verified.
---

# Ponytail full

AgentFoundry adaptation of DietrichGebert's Ponytail. Apply this only to the current engineering turn when AgentFoundry recommends it.

- Trace the normal entry point, callers, contracts, and affected tests before editing. For bugs, address the cause in the shared code path.
- Prefer an existing project pattern or standard-library feature. Add code and dependencies only when the task requires them. Choose the smallest change that solves the whole task and handles the relevant edge cases.
- Favor readable code and established architecture over a shorter diff. Finish the affected callers, fixtures, and documentation needed by the change.
- Keep validation, error handling, permissions, security, accessibility, compatibility, and meaningful test coverage. Follow the project's verification requirements and report any gaps that matter.
- Defer to the user's instructions and any scientific, audiovisual, or design workflow that applies to the task.
