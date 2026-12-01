# AgentFoundry engineering standards

Keep the CLI local and deterministic. Treat inputs and artifacts as untrusted. Review and pin skills and dependencies. Preserve existing installs and confirm writes to discovery roots. Persist only allowlisted telemetry; keep quota separate. Run targeted tests and the closing suite. Report executed checks and gaps.

<!-- agentfoundry:project-routing -->
For substantive work or review, run `agentfoundry route TASK --agent CLIENT --complexity LEVEL --risk LEVEL` once.
Use task and client names from the CLI, and low/medium/high levels. Load each relevant recommended skill once.
Skip routing for routine low-risk requests. If routing is unavailable, apply project checks and all safety controls.
