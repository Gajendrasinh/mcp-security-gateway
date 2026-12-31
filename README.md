# MCP Security Gateway

[![CI](https://github.com/Gajendrasinh/mcp-security-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/Gajendrasinh/mcp-security-gateway/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License MIT](https://img.shields.io/badge/license-MIT-green)

Put one checkpoint between your AI agents and your MCP servers. The gateway decides which tools each
agent can see and call, asks a person before risky actions, and keeps an audit log that shows tampering.

![Demo: allowed, blocked and approved tool calls](docs/images/demo.gif)

The GIF is recorded from a real gateway, MCP server and MCP client. Run it yourself:

```bash
pip install git+https://github.com/Gajendrasinh/mcp-security-gateway
mcp-gateway demo
```

## The problem

An agent connected directly to an MCP server can usually call every tool that server offers.

| Problem | Example | What the gateway does |
| --- | --- | --- |
| Too much access | A support agent can delete customers | Hides and blocks every tool that no rule allows |
| Unlimited arguments | A refund tool accepts any amount | Checks arguments, for example amounts up to 100 |
| No human check | One injected prompt triggers a large payment | Holds the call until a person approves that exact call |
| Tools that change | A server edits a description to steer the model | Pins reviewed definitions and blocks new or changed ones |
| No evidence | Nobody can say what the agent did | Logs every call in a linked, signed record |
| Credentials everywhere | Every agent holds production keys | Keeps server credentials in the gateway only |

## What it saves

This is an estimate with stated assumptions, not a customer result. The example is a team with 5 MCP servers.

| Work in the first year | Without a gateway | With the gateway |
| --- | --- | --- |
| Add access control, approvals and logging | 80 h (16 h for each server) | 13 h (8 h setup, 1 h for each server) |
| Collect evidence for reviews | 48 h (4 h a month) | 6 h (0.5 h a month) |
| Maintain the gateway | none | 12 h |
| **Total** | **128 h** | **31 h** |

That is about **97 hours, or $7,275** at $75 an hour. The formula is in [docs/savings.md](docs/savings.md).

## Quick start

1. Copy the example files and create the tokens:

   ```bash
   cp .env.example .env
   cp examples/gateway.yaml gateway.yaml
   mcp-gateway token    # run once for each agent and approver
   python -c "import secrets; print(secrets.token_hex(32))"    # for AUDIT_KEY
   ```

   Put the two token hashes and the `AUDIT_KEY` in `.env`. [.env.example](.env.example) explains every setting.
   Rules stay in `gateway.yaml`, so that policy changes can be reviewed. Never commit `.env`, and keep a copy
   of `AUDIT_KEY` in a secret manager. Without it the log cannot be verified.

2. Review the server's tools, pin them and start:

   ```bash
   mcp-gateway lock     # writes tools.lock.json, commit it
   mcp-gateway serve
   ```

3. Connect your MCP client to `http://127.0.0.1:8080/mcp` with the header `Authorization: Bearer <token>`.

For a client that starts local servers itself, use this command instead of HTTP:
`mcp-gateway stdio -c gateway.yaml --client support-agent`

## Write rules

```yaml
rules:
  - roles: [support]
    tools: [shop__refund]
    action: allow            # allow, approve or deny
    when:
      amount: { type: number, minimum: 0, maximum: 100 }
```

- Nothing is allowed until a rule allows it.
- If several rules match, deny beats approve, and approve beats allow. Order does not matter.
- A condition on a missing or wrongly typed argument does not match.

## Approve calls

```bash
mcp-gateway approvals                  # list waiting requests
mcp-gateway approvals --approve ID     # or --deny ID
```

Approvers can also use `GET /approvals` and `POST /approvals/ID` with `{"decision": "approve"}`. An
approval covers one client, one tool version and one exact set of arguments. It works once and
expires after 15 minutes. Agent tokens cannot reach the approval API.

## Check the audit log

```bash
$ mcp-gateway verify
11 records verified, last mac 5b1f...
```

## How it works

```mermaid
flowchart LR
  A[AI agent] -->|token| B[Rate limit]
  B --> C[Policy]
  C --> D[Definition check]
  D --> E{Approval needed?}
  E -->|yes| F[Person]
  F --> G[Audit log]
  E -->|no| G
  G --> H[MCP servers]
```

If the audit log cannot be written, the call does not run. See [docs/architecture.md](docs/architecture.md)
for the design and [docs/operations.md](docs/operations.md) for deployment.

**Compatibility:** built on the official MCP Python SDK. Tested with the stateless 2026-07-28 protocol and
with older clients that use the initialize handshake.

## Limits

- Only tools are forwarded. Resources, prompts, sampling and elicitation are not available through the gateway.
- Clients use long random bearer tokens. OAuth login is not built in.
- `when` checks only the arguments you name. Other arguments pass through to the server.
- The gateway does not judge the content of tool results, so a result can still carry a prompt injection.
  Rules and approvals limit what such an injection can do.
- It protects only traffic that goes through it. Block direct network access to your MCP servers.
- Rate limits are kept in memory for one process. Runs on Linux and macOS.

## Development

```bash
pip install -e ".[dev]"
ruff check . && mypy && pytest --cov
```

Report security issues as described in [SECURITY.md](SECURITY.md). Released under the [MIT License](LICENSE).
