# Operations

## Deploy

- Put a TLS reverse proxy in front and set `listen.allowed_hosts` to the public host name.
- Allow network access to your MCP servers only from the gateway.
- Run one gateway process for each data folder. Rate limits are kept in memory.
- Back up `data/` and ship `audit.jsonl` to separate storage.

```bash
docker build -t mcp-gateway .
docker run --env-file .env -v "$PWD/config:/config" -p 127.0.0.1:8080:8080 mcp-gateway
```

In a container, set `LISTEN_HOST=0.0.0.0` in `.env`. The mounted folder must be writable by user id 10001. Commands
for stdio servers must exist inside the image, so extend it if you need Node or other tools.

## Settings

Real environment variables win, then `.env` in the current folder, then `.env` beside `gateway.yaml`. In the
YAML file, `${NAME}` is required and `${NAME:-default}` is optional. An empty value counts as not set. Settings
are not passed on to the MCP servers that the gateway starts. Use `env` in the server's block for that.

## Everyday tasks

| Task | How |
| --- | --- |
| Add a tool or accept an update | Review it, run `mcp-gateway lock`, commit the lockfile, restart |
| Rotate a token | `mcp-gateway token`, replace the hash, restart |
| Check health | `GET /healthz` returns 200, or 503 if a server is offline |
| Check the log | `mcp-gateway verify` exits with 1 after tampering |

A lost server is reconnected with increasing waits, up to 60 seconds. Other servers keep working.

If the process stops in the middle of a write, the log ends with an incomplete line and the gateway refuses
calls. Keep a copy of the file, remove the incomplete last line and restart.

## Performance

`python scripts/benchmark.py` compares direct calls with calls through the gateway on your machine.
In one test run, the median was 3.2 ms direct and 11.8 ms through the gateway, with every audit record
flushed to disk. Disk speed changes this a lot.
