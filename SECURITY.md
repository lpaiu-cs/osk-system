# Security Policy

## Supported Versions

Only the latest release is supported with security fixes. Older releases do not receive backports.

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Instead, use **GitHub Private Vulnerability Reporting**:

1. Go to the [Security Advisories](https://github.com/lpaiu-cs/osk-system/security/advisories/new) page for this repository (or open the **Security** tab and click **Report a vulnerability**).
2. Include:
   - Affected version or commit SHA (see `release.json` or run `git rev-parse HEAD`)
   - OS, Python version, and agent harness (Claude Code, Codex, Kiro, Antigravity, or standalone MCP)
   - Reproduction steps or a minimal proof of concept
   - Expected impact

Please redact real tokens, private vault notes, or raw session transcripts from your report. Reports are handled on a best-effort basis by the maintainer.

## Scope and Design Boundaries

### In Scope

- Vault containment escapes (path traversal, symlink, or Windows junction bypasses reading or writing outside the vault)
- Secret-filter bypasses on cited records (`_cited/`), Scope memory, or distilled writes
- Bypasses of the `PreToolUse` tool-call gate during background fork reviews
- Command or shell injection in CLI, hook, setup, or scheduler scripts
- Release attestation (`release.json`) verification bypasses during updates
- Unintended private data leakage in `osk.publish`

### Out of Scope

See [README.md](README.md#known-limitations) for full details on these documented design boundaries:

- **Protected regions** are designed to surface and revert honest mistakes, not to act as a security boundary against arbitrary write access to the vault directory.
- **Node bodies** are not secret-filtered by design (the filter covers cited records, Scope memory, and writes distilled from cited records).
- **Background fork reviews** on Claude Code and Codex intentionally inherit the source session's permission mode and context (`PreToolUse` hooks block non-OSK tool calls and post-hoc auditing inspects execution records; failures of that blocking gate itself are in scope).
- **Upstream agent harnesses** (Claude Code, Codex, Kiro, Antigravity): report vulnerabilities in the harness itself directly to its vendor.
