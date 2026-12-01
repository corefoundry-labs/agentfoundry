# Security

## Reporting a vulnerability

Use the repository's private vulnerability reporting channel when available.
Until that channel is available, contact a project maintainer privately.
Include the affected version, impact, and a minimal reproduction with synthetic
data. Keep credentials, client configuration, transcripts and metrics out of
public issues.

## Trust boundaries

Trust the AgentFoundry checkout, its catalog and the current account's ownership receipts. A SHA-256 lock detects drift relative to that trusted catalog. It provides integrity checking and does not establish upstream identity or isolate a compromised local account.

Guardian accepts approved, hashed first-party skills and pinned third-party Markdown reviewed with its bundled license. It rejects symlinks, junctions, unsafe path names, executable artifacts and known control manifests. It rejects hard-linked files in external and managed skill directories. Bundled read-only resources may be hard-linked by the Python installer and still undergo integrity checks. Unknown installations stay protected. Skills run under the client's existing permission policy. Guardian does not execute their contents or alter the clients' controls.

Apply against a scope you control. Windows and Linux use exclusive rename and a per-scope lock for managed mutations. Avoid concurrent edits by other processes to the same discovery or state directory. Inspect a stale lock and its staging or quarantine records before intervening.

Telemetry parses raw structured log lines transiently and stores allowlisted numeric metrics and model categories with keyed pseudonymous identifiers. Treat the database and its random key as local data. Keep it out of version control. Use synthetic fixtures when reporting issues.
