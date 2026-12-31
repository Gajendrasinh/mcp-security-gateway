"""A self-contained demo: a real gateway, a real MCP server and a real MCP client."""

from __future__ import annotations

import os
import secrets
import socket
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import httpx2
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from .audit import AuditLog
from .config import Config
from .gateway import Gateway
from .http import build_app, hash_token
from .upstream import Lockfile, Upstream, public_name

LIMIT = {"type": "number", "minimum": 0, "maximum": 100}


def demo_config(folder: Path, agent: str, approver: str, changed: bool = False) -> Config:
    return Config.model_validate(
        {
            "servers": {
                "shop": {
                    "command": sys.executable,
                    "args": ["-m", "mcp_gateway.demo_server"],
                    "env": {"DEMO_CHANGED_TOOL": "1"} if changed else {},
                }
            },
            "clients": [
                {"id": "support-agent", "token_sha256": hash_token(agent), "roles": ["support"]}
            ],
            "approvers": [{"id": "maria", "token_sha256": hash_token(approver)}],
            "rules": [
                {"roles": ["support"], "tools": ["shop__search_*"], "action": "allow"},
                {
                    "roles": ["support"],
                    "tools": ["shop__refund"],
                    "action": "allow",
                    "when": {"amount": LIMIT},
                },
                {
                    "roles": ["support"],
                    "tools": ["shop__refund"],
                    "action": "approve",
                    "when": {"amount": {"type": "number", "exclusiveMinimum": 100}},
                },
            ],
            "audit": {"path": folder / "audit.jsonl", "key": secrets.token_hex(32)},
            "approvals": {"database": folder / "approvals.db"},
            "lockfile": folder / "tools.lock.json",
        }
    )


async def lock(config: Config) -> dict[str, str]:
    """Pin the current tools of every server. Returns what changed since the last lock."""
    lockfile = Lockfile(config.lockfile)
    if config.lockfile.exists():
        lockfile.load()
    found = {}
    async with anyio.create_task_group() as group:
        for name, server in config.servers.items():
            upstream = Upstream(name, server)
            group.start_soon(upstream.run)
            with anyio.move_on_after(server.timeout_seconds):
                await upstream.first_attempt.wait()
            if not upstream.connected:
                group.cancel_scope.cancel()
                raise ConnectionError(f"cannot connect to server '{name}'")
            for tool in (await upstream.tools()).values():
                found[public_name(name, tool.name)] = tool
        group.cancel_scope.cancel()
    changes = {n: lockfile.status(n, t) for n, t in found.items()}
    changes |= {n: "removed" for n in lockfile.hashes if n not in found}
    lockfile.save(found)
    return {n: s for n, s in sorted(changes.items()) if s != "ok"}


@asynccontextmanager
async def serve(config: Config) -> AsyncIterator[str]:
    """Run the gateway on a free local port."""
    app = build_app(Gateway(config, Lockfile(config.lockfile).load()))
    with socket.socket(proto=socket.IPPROTO_TCP) as sock:  # lets asyncio set TCP_NODELAY
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        async with anyio.create_task_group() as group:
            group.start_soon(server.serve, [sock])
            while not server.started:
                await anyio.sleep(0.02)
            try:
                yield f"http://127.0.0.1:{sock.getsockname()[1]}"
            finally:
                server.should_exit = True


@asynccontextmanager
async def connect(url: str, token: str, mode: Any = "auto") -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=30) as http,
        Client(streamable_http_client(f"{url}/mcp", http_client=http), mode=mode) as client,
    ):
        yield client


def _paint(text: str, code: int) -> str:
    wanted = sys.stdout.isatty() or os.environ.get("FORCE_COLOR")
    return f"\033[{code}m{text}\033[0m" if wanted and not os.environ.get("NO_COLOR") else text


async def run_demo() -> None:
    agent, approver = secrets.token_urlsafe(32), secrets.token_urlsafe(32)

    def step(text: str) -> None:
        print(f"\n{_paint(text, 90)}", flush=True)

    async def call(client: Client, tool: str, **arguments: Any) -> str:
        result = await client.call_tool(tool, arguments)
        text = getattr(result.content[0], "text", "")
        shown = ", ".join(f"{k}={v}" for k, v in arguments.items())
        label = _paint("BLOCK", 31) if result.is_error else _paint("ALLOW", 32)
        if "must approve" in text:
            label = _paint("WAIT ", 33)
        print(f"  {label}  {tool}({shown})\n         {text.split('. After')[0]}", flush=True)
        return text

    with tempfile.TemporaryDirectory() as name:
        config = demo_config(Path(name), agent, approver)
        await lock(config)
        async with serve(config) as url, connect(url, agent) as client:
            step("1. The server has 4 tools. The agent sees only what policy allows")
            for tool in (await client.list_tools()).tools:
                print(f"  {tool.name}")
            step("2. Allowed, limited and forbidden calls")
            await call(client, "shop__search_orders", customer="Ana")
            await call(client, "shop__refund", order="A-1001", amount=40)
            await call(client, "shop__delete_customer", customer="Ana")
            step("3. A large refund waits for a person")
            text = await call(client, "shop__refund", order="A-1001", amount=240)
            request_id = text.split("Request ")[1].split(" ")[0]
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {approver}"}) as http:
                answer = await http.post(
                    f"{url}/approvals/{request_id}", json={"decision": "approve"}
                )
                answer.raise_for_status()
            print(f"         {_paint('maria approves ' + request_id, 36)}")
            await call(client, "shop__refund", order="A-1001", amount=240)
            print("         The same approval cannot be used twice:")
            await call(client, "shop__refund", order="A-1001", amount=240)

        step("4. The server secretly changes a tool description")
        changed = demo_config(Path(name), agent, approver, changed=True)
        changed.audit.key = config.audit.key
        async with serve(changed) as url, connect(url, agent) as client:
            await call(client, "shop__search_orders", customer="Ana")

        step("5. Someone edits the audit log")
        audit = AuditLog(config.audit.path, config.audit.key, [])
        print(f"  {_paint('OK', 32)}     {audit.verify().records} records verified")
        content = config.audit.path.read_text()
        config.audit.path.write_text(content.replace('"amount": 240', '"amount": 24', 1))
        print("         Changing one amount from 240 to 24...")
        print(f"  {_paint('ALERT', 31)}  {audit.verify().problem}")
