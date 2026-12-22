# Security Policy

## Supported versions

Fixes land on `main` and ship in the next release. Only the latest 2.x release is supported.

## Reporting a vulnerability

Please report privately through GitHub:
[open a private security advisory](https://github.com/komako-workshop/digital-oracle/security/advisories/new).
Do not open a public issue for a vulnerability.

Include the version or commit, the steps to reproduce, and what an attacker could do with it.

## Scope

- The `digital_oracle` package, its command line and its MCP server
- The hosted service at `oracle.komako.me`, including its MCP endpoint

The bundled data sources need no API keys. Digital Oracle never needs a password, wallet key or exchange credential, so treat any prompt asking for one as suspicious and report it.
