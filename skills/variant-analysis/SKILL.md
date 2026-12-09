---
name: variant-analysis
description: "Find sibling logic defects after confirming an ordinary bug."
---

# Variant Analysis

AgentFoundry Markdown adaptation of Trail of Bits, licensed CC-BY-SA-4.0.
Source: https://github.com/trailofbits/skills/blob/149d7b21f4067765b82e67029730b42d228ef4b4/plugins/variant-analysis/skills/variant-analysis/SKILL.md

Identify the confirmed correctness invariant and search local code for equivalent callers or logic. Discard look-alikes with different guards. Report confirmed sites and scope. Do not use this workflow to generalize security vulnerabilities.

Keep the work local and defensive. Do not install tools, delegate, or develop or reproduce exploits.
