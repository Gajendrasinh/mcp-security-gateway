"""The gateway core: every tool call passes through ``call`` in this order.

rate limit, tool definition check, policy, approval, audit, upstream call, audit.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import anyio
import anyio.to_thread
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp_types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from . import __version__
from .approvals import ApprovalError, ApprovalStore, fingerprint
from .audit import AuditError, AuditLog
from .config import SEPARATOR, ClientConfig, Config
from .policy import Policy, RateLimiter
from .upstream import Lockfile, Upstream, UpstreamError, definition_hash, public_name

log = logging.getLogger("mcp_gateway")


def _error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


UNAVAILABLE = "This tool is not available."


class Gateway:
    def __init__(self, config: Config, lockfile: Lockfile) -> None:
        self.config = config
        self.lockfile = lockfile
        self.policy = Policy(config.rules)
        self.limiter = RateLimiter()
        self.audit = AuditLog(config.audit.path, config.audit.key, config.audit.redact)
        self.approvals = ApprovalStore(
            config.approvals.database,
            config.approvals.expires_seconds,
            config.approvals.max_pending_per_client,
        )
        self.upstreams = {n: Upstream(n, c) for n, c in config.servers.items()}

    @asynccontextmanager
    async def running(self) -> AsyncIterator[Gateway]:
        """Keep upstream connections open. One failing server does not stop the others."""
        async with anyio.create_task_group() as group:
            for upstream in self.upstreams.values():
                group.start_soon(upstream.run)
            with anyio.move_on_after(15):
                for upstream in self.upstreams.values():
                    await upstream.first_attempt.wait()
            try:
                yield self
            finally:
                group.cancel_scope.cancel()

    async def _log(self, event: str, **fields: Any) -> None:
        def write() -> None:
            self.audit.write(event, **fields)

        await anyio.to_thread.run_sync(write)

    async def list_tools(self, client: ClientConfig) -> list[Tool]:
        listed = []
        for server, upstream in self.upstreams.items():
            for tool in (await upstream.tools()).values():
                name = public_name(server, tool.name)
                if not self.policy.visible(client.roles, name):
                    continue
                status = self.lockfile.status(name, tool)
                if status != "ok":
                    log.warning("tool %s is hidden: definition is %s", name, status)
                    continue
                listed.append(tool.model_copy(update={"name": name}))
        return sorted(listed, key=lambda t: t.name)

    async def call(
        self, client: ClientConfig, name: str, arguments: dict[str, Any]
    ) -> CallToolResult:
        call_id = uuid.uuid4().hex
        entry = {"call": call_id, "client": client.id, "tool": name[:200]}
        try:
            return await self._call(client, name, arguments, entry)
        except AuditError as exc:
            # No record, no action.
            log.error("%s", exc)
            return _error(
                "The gateway cannot write its audit log. "
                "This call was stopped or its result was withheld."
            )

    async def _call(
        self, client: ClientConfig, name: str, arguments: dict[str, Any], entry: dict[str, str]
    ) -> CallToolResult:
        try:
            json.dumps(arguments, allow_nan=False)
        except ValueError:
            await self._log("denied", **entry, reason="arguments contain NaN or infinity")
            return _error("Arguments must not contain NaN or infinity.")
        details: dict[str, Any] = {**entry, "arguments": self.audit.clean(arguments)}

        if not self.limiter.allow(client.id, client.calls_per_minute):
            await self._log("denied", **details, reason="rate limit")
            return _error("Rate limit reached. Wait a minute before the next call.")

        server, _, tool_name = name.partition(SEPARATOR)
        upstream = self.upstreams.get(server)
        tool = (await upstream.tools()).get(tool_name) if upstream else None
        decision = self.policy.decide(client.roles, name, arguments)
        if decision.action == "deny":
            await self._log("denied", **details, reason=decision.reason)
            # A hidden tool and a missing tool look the same to the caller.
            visible = tool is not None and self.policy.visible(client.roles, name)
            return _error("Policy does not allow these arguments." if visible else UNAVAILABLE)
        if upstream is None or tool is None:
            await self._log("denied", **details, reason="unknown tool or server offline")
            return _error(UNAVAILABLE)
        status = self.lockfile.status(name, tool)
        if status != "ok":
            await self._log("blocked", **details, reason=f"tool definition is {status}")
            return _error(UNAVAILABLE)

        if decision.action == "approve":
            key = fingerprint(client.id, name, definition_hash(tool), arguments)
            grant = await anyio.to_thread.run_sync(self.approvals.consume, key)
            if grant is None:
                return await self._ask(client, name, arguments, key, details)
            details |= {"approval": grant[0], "approved_by": grant[1]}

        await self._log("allowed", **details, reason=decision.reason)
        try:
            result = await upstream.call(tool_name, arguments)
        except UpstreamError as exc:
            await self._log("failed", **entry, reason=str(exc), may_have_run=exc.sent)
            return _error(f"The tool call failed: {exc}.")
        except anyio.get_cancelled_exc_class():
            with anyio.CancelScope(shield=True):
                await self._log("failed", **entry, reason="cancelled", may_have_run=True)
            raise
        size = len(result.model_dump_json().encode())
        await self._log("completed", **entry, is_error=result.is_error, result_bytes=size)
        if size > self.config.max_result_bytes:
            return _error("The tool ran, but its result is larger than the gateway allows.")
        return result

    async def _ask(
        self,
        client: ClientConfig,
        name: str,
        arguments: dict[str, Any],
        key: str,
        details: dict[str, Any],
    ) -> CallToolResult:
        try:
            request_id = await anyio.to_thread.run_sync(
                self.approvals.request, client.id, name, arguments, key
            )
        except ApprovalError as exc:
            await self._log("denied", **details, reason=str(exc))
            return _error(f"This call was refused: {exc}.")
        await self._log("approval_requested", **details, approval=request_id)
        return _error(
            f"A person must approve this call. Request {request_id} is waiting. "
            "After approval, repeat the call with exactly the same arguments."
        )

    async def decide(self, approver: str, request_id: str, approve: bool) -> None:
        # Recorded first: an approval that cannot be logged is never granted.
        await self._log("decision", approver=approver, approval=request_id[:64], approve=approve)
        await anyio.to_thread.run_sync(self.approvals.decide, request_id, approver, approve)

    def server(self, identify: Callable[[ServerRequestContext[Any]], ClientConfig]) -> Server[Any]:
        """An MCP server for this gateway. ``identify`` returns the authenticated caller."""

        async def on_list(
            ctx: ServerRequestContext[Any], _: PaginatedRequestParams | None
        ) -> ListToolsResult:
            # The list depends on the caller, so shared caches must not store it.
            tools = await self.list_tools(identify(ctx))
            return ListToolsResult(tools=tools, cache_scope="private", ttl_ms=0)

        async def on_call(
            ctx: ServerRequestContext[Any], params: CallToolRequestParams
        ) -> CallToolResult:
            return await self.call(identify(ctx), params.name, params.arguments or {})

        return Server(
            "mcp-security-gateway",
            version=__version__,
            on_list_tools=on_list,
            on_call_tool=on_call,
        )
