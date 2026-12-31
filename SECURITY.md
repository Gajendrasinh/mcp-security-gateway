# Security policy

Report a vulnerability privately through **Security > Report a vulnerability** on GitHub. Please do not
open a public issue. Fixes are made on the latest release.

## Assumptions

- The machine, `gateway.yaml`, `tools.lock.json` and `AUDIT_KEY` are trusted. Anyone who can change them
  can change policy.
- MCP servers and agents are not trusted.
- The approval database holds full arguments so that people can review them. Protect it like the data itself.
- Anyone with shell access and the config can approve requests through the command line.
