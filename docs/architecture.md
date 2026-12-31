# Architecture

| Module | Responsibility |
| --- | --- |
| `http.py` | Authentication, MCP endpoint, approval API, health check |
| `gateway.py` | The order of checks for each call |
| `policy.py` | Rules and rate limit |
| `approvals.py` | Approval requests in SQLite |
| `audit.py` | Linked, signed log |
| `upstream.py` | Server connections and pinned definitions |

## Decisions

**Deny by default, strictest rule wins.** Rule order never matters, so adding a rule at the wrong place
cannot open access.

**Conditions need a type.** In JSON Schema, `maximum: 100` accepts the text `"9999"` because it is not a
number. The config loader rejects conditions without `type`, `const` or `enum`.

**An approval is tied to the exact call.** It covers the client, tool, tool definition and arguments, and
is consumed in one database statement. Parallel retries cannot use it twice. It is consumed before the
call, so a failed call needs a new approval.

**Pinned definitions.** The model reads tool descriptions, so a changed description can change its
behavior. `mcp-gateway lock` stores a hash of each full definition. Changes stay blocked until someone
reviews them and locks again. Definitions are refreshed when older than 30 seconds, so a change can take
that long to be noticed.

**Audit first.** The decision is written and flushed to disk before the tool runs, and the outcome after.
If the first write fails, the tool does not run. If only the second fails, the result is withheld.

**Never retry.** A tool call that times out may have run. The gateway reports this and logs
`may_have_run`, because repeating a refund is worse than reporting an error.

**Stateless HTTP.** Every request carries its own token, so there is no session to steal. Tool lists are
marked private because they differ for each caller.

**Same answer for hidden and missing tools.** An agent cannot discover what it is not allowed to use.

## Audit events

| Event | Meaning |
| --- | --- |
| `allowed` | Sent to the server, with rule and approver |
| `completed`, `failed` | Outcome, linked by `call` |
| `denied` | Stopped by a rule, rate limit or unknown tool |
| `blocked` | Tool definition is new or changed |
| `approval_requested`, `decision` | Approval flow. A decision is recorded before it is applied |

Values whose names contain a word from `audit.redact` are masked. The chain reveals edited, inserted,
reordered and removed records. Records cut from the end cannot be seen from the file alone, so store the
count and last MAC from `mcp-gateway verify` somewhere else on a schedule.
