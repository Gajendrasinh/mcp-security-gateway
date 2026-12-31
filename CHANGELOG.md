# Changelog

## 1.1.0

- Settings can come from a `.env` file. `.env.example` lists all of them
- `${NAME:-default}` and comma-separated lists in config files
- Fixed: for a moment after a server crashed, calls still went to the dead connection and the
  health check reported ok
- Rejected logins are written to the application log

## 1.0.0

- Role based tool rules with argument conditions, default deny
- Single-use human approvals by command line and HTTP
- Pinned tool definitions
- Audit log linked with HMAC
- HTTP and stdio, for the 2026-07-28 protocol and older clients
