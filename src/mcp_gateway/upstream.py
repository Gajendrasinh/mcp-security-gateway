"""Connections to upstream MCP servers and pinning of their tool definitions."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

import anyio
import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, Tool
from mcp_types.jsonrpc import CONNECTION_CLOSED, REQUEST_TIMEOUT

from .config import SEPARATOR, ConfigError, ServerConfig

log = logging.getLogger("mcp_gateway")
REFRESH_SECONDS = 30.0
MAX_BACKOFF_SECONDS = 60.0


class UpstreamError(Exception):
    """The upstream did not give a usable answer."""

    def __init__(self, message: str, *, sent: bool) -> None:
        super().__init__(message)
        self.sent = sent  # True means the tool may have run


def definition_hash(tool: Tool) -> str:
    """Hash everything a model or client reads, so any change needs a new review."""
    body = json.dumps(
        tool.model_dump(mode="json", by_alias=True, exclude_none=True), sort_keys=True
    )
    return hashlib.sha256(body.encode()).hexdigest()


class Upstream:
    """One upstream server. ``run`` keeps it connected and must own the client's lifetime."""

    def __init__(self, name: str, config: ServerConfig) -> None:
        self.name = name
        self._config = config
        self._client: Client | None = None
        self._tools: dict[str, Tool] = {}
        self._listed_at = 0.0
        self._broken = anyio.Event()
        self._refresh = anyio.Lock()
        self.first_attempt = anyio.Event()

    @property
    def connected(self) -> bool:
        return self._client is not None

    def _new_client(self, http: httpx2.AsyncClient) -> Client:
        cfg = self._config
        server: Any = (
            streamable_http_client(cfg.url, http_client=http)
            if cfg.url
            else StdioServerParameters(command=cfg.command or "", args=cfg.args, env=cfg.env)
        )
        return Client(server, read_timeout_seconds=cfg.timeout_seconds, validate_tool_results=False)

    async def run(self) -> None:
        backoff = 1.0
        while True:
            self._broken = anyio.Event()
            try:
                # Redirects stay off so upstream credentials never reach another host.
                async with (
                    httpx2.AsyncClient(
                        headers=self._config.headers,
                        timeout=self._config.timeout_seconds,
                        follow_redirects=False,
                    ) as http,
                    self._new_client(http) as client,
                ):
                    await self._list(client)
                    self._client = client
                    self.first_attempt.set()
                    backoff = 1.0
                    log.info("connected to %s with %d tools", self.name, len(self._tools))
                    await self._broken.wait()
            except Exception as exc:
                log.warning("upstream %s failed: %s", self.name, type(exc).__name__)
            finally:
                self._client = None
                self._tools = {}
                self.first_attempt.set()
            await anyio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)

    def _drop(self, client: Client) -> None:
        """Stop using a failed connection now. ``run`` closes it, which can take a while.

        A late failure of an old connection must not affect the one that replaced it.
        """
        if self._client is client:
            self._client = None
            self._tools = {}
            self._broken.set()

    async def _list(self, client: Client) -> None:
        tools: dict[str, Tool] = {}
        cursor: str | None = None
        for _ in range(100):
            page = await client.list_tools(cursor=cursor, cache_mode="refresh")
            for tool in page.tools:
                if tool.name in tools:
                    raise ValueError("duplicate tool name")
                tools[tool.name] = tool
            cursor = page.next_cursor
            if not cursor:
                break
        self._tools = tools
        self._listed_at = time.monotonic()

    async def tools(self) -> dict[str, Tool]:
        """Current definitions, at most ``REFRESH_SECONDS`` old."""
        async with self._refresh:
            client = self._client
            if client and time.monotonic() - self._listed_at > REFRESH_SECONDS:
                try:
                    await self._list(client)
                except Exception as exc:
                    log.warning("cannot refresh tools of %s: %s", self.name, type(exc).__name__)
                    self._drop(client)
            return self._tools

    async def call(self, tool: str, arguments: dict[str, Any]) -> CallToolResult:
        """Call once. Never retried, because a tool may not be safe to run twice."""
        client = self._client
        if client is None:
            raise UpstreamError("server is not connected", sent=False)
        try:
            return await client.call_tool(tool, arguments)
        except MCPError as exc:
            if exc.code == REQUEST_TIMEOUT:
                raise UpstreamError("timed out, the tool may still have run", sent=True) from exc
            if exc.code == CONNECTION_CLOSED:
                self._drop(client)
                raise UpstreamError("connection lost, the tool may have run", sent=True) from exc
            raise UpstreamError("server rejected the call", sent=True) from exc
        except Exception as exc:
            self._drop(client)
            raise UpstreamError("connection failed, the tool may have run", sent=True) from exc


class Lockfile:
    """Reviewed tool definitions. A new or changed tool stays blocked until it is locked again."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.hashes: dict[str, str] = {}

    def load(self) -> Lockfile:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self.hashes = {str(k): str(v) for k, v in data["tools"].items()}
        except FileNotFoundError as exc:
            raise ConfigError(
                f"{self._path} is missing. Review the tools and run 'mcp-gateway lock'"
            ) from exc
        except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
            raise ConfigError(f"{self._path} is not a valid lockfile") from exc
        return self

    def status(self, name: str, tool: Tool) -> str:
        locked = self.hashes.get(name)
        if locked is None:
            return "new"
        return "ok" if locked == definition_hash(tool) else "changed"

    def save(self, tools: dict[str, Tool]) -> None:
        data = {"tools": {name: definition_hash(tool) for name, tool in sorted(tools.items())}}
        self._path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def public_name(server: str, tool: str) -> str:
    return f"{server}{SEPARATOR}{tool}"
