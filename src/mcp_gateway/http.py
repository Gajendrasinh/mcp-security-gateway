"""HTTP front end: authentication, the MCP endpoint and the approval API."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio.to_thread
from mcp.server.context import ServerRequestContext
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .approvals import ApprovalError
from .audit import AuditError
from .config import ApproverConfig, ClientConfig, Config
from .gateway import Gateway

log = logging.getLogger("mcp_gateway")
_KEY = "mcp_gateway.principal"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def authenticate(config: Config, header: str | None) -> ClientConfig | ApproverConfig | None:
    scheme, _, token = (header or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    digest = hash_token(token.strip())
    found: ClientConfig | ApproverConfig | None = None
    people: list[ClientConfig | ApproverConfig] = [*config.clients, *config.approvers]
    for person in people:
        if hmac.compare_digest(person.token_sha256, digest):
            found = person
    return found


class RequireToken:
    """Authenticate every request except the health check."""

    def __init__(self, app: ASGIApp, config: Config) -> None:
        self.app, self.config = app, config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == "/healthz":
            await self.app(scope, receive, send)
            return
        person = authenticate(self.config, Request(scope).headers.get("authorization"))
        # Agents reach only the MCP endpoint, approvers reach only the approval API.
        wanted = ApproverConfig if scope["path"].startswith("/approvals") else ClientConfig
        if person is None:
            address = (scope.get("client") or ["unknown"])[0]
            log.warning("rejected request without a valid token from %s", address)
            response: Response = JSONResponse(
                {"error": "a valid bearer token is required"}, 401, {"WWW-Authenticate": "Bearer"}
            )
        elif not isinstance(person, wanted):
            response = JSONResponse({"error": "this token has no access here"}, 403)
        else:
            scope[_KEY] = person
            await self.app(scope, receive, send)
            return
        await response(scope, receive, send)


def _identify(ctx: ServerRequestContext[Any]) -> ClientConfig:
    person = ctx.request.scope.get(_KEY) if ctx.request else None
    if not isinstance(person, ClientConfig):
        raise PermissionError("request is not authenticated")
    return person


def build_app(gateway: Gateway) -> ASGIApp:
    config = gateway.config
    # Stateless: each request is authenticated by itself, so there is no session to steal.
    mcp_app = gateway.server(_identify).streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=config.listen.allowed_hosts,
            allowed_origins=config.listen.allowed_origins,
        ),
    )

    async def health(_: Request) -> Response:
        ready = all(u.connected for u in gateway.upstreams.values())
        return JSONResponse({"status": "ok" if ready else "degraded"}, 200 if ready else 503)

    async def pending(_: Request) -> Response:
        items = await anyio.to_thread.run_sync(gateway.approvals.pending)
        return JSONResponse({"pending": items})

    async def decide(request: Request) -> Response:
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 1000:
                return JSONResponse({"error": "body is too large"}, 413)
        try:
            decision = json.loads(body)["decision"]
        except (ValueError, KeyError, TypeError):
            decision = None
        if decision not in ("approve", "deny"):
            return JSONResponse({"error": "decision must be 'approve' or 'deny'"}, 400)
        approver = request.scope[_KEY].id
        try:
            await gateway.decide(approver, request.path_params["id"], decision == "approve")
        except ApprovalError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        except AuditError:
            return JSONResponse({"error": "the decision could not be recorded"}, 503)
        return JSONResponse({"id": request.path_params["id"], "decision": decision})

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with gateway.running(), mcp_app.router.lifespan_context(mcp_app):
            yield

    app = Starlette(
        routes=[
            Route("/healthz", health),
            Route("/approvals", pending),
            Route("/approvals/{id}", decide, methods=["POST"]),
            Mount("/", mcp_app),
        ],
        lifespan=lifespan,
    )
    return RequireToken(app, config)
