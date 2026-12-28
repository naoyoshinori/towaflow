# Security Policy

## Reporting a Vulnerability

Please do **not** open a public issue for security vulnerabilities.
Report them via GitHub's [private vulnerability reporting](https://github.com/naoyoshinori/towaflow/security/advisories/new) with steps to reproduce.

This is a personal open-source project maintained on a best-effort basis, so response times may vary.

## Scope and Assumptions

TowaFlow is a local-first daemon that runs external coding agents and shell workflows on the host OS user's behalf (or inside Docker Compose containers via [Container Profiles](docs/container-profiles.md)).

- **In scope:** authentication/authorization bypasses, credential leaks, path traversal, command injection, and unsafe handling of `$TOWAFLOW_HOME` state files.
- **Out of scope / by design:** prompt injection from untrusted task/web content, lack of network egress filtering, and actions performed by host-mode agents or workflows configured by an admin.

For details on authentication, isolation boundaries, environment filtering, and redaction limits, see [Security Design](docs/design/security.md).
