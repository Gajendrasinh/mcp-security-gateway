"""Command line interface."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import secrets
import sys
from pathlib import Path

import anyio
import uvicorn
from mcp.server.stdio import stdio_server

from . import __version__
from .approvals import ApprovalError, ApprovalStore
from .audit import AuditError, AuditLog
from .config import Config, ConfigError, load_config
from .demo import lock, run_demo
from .gateway import Gateway
from .http import build_app, hash_token
from .upstream import Lockfile


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcp-gateway", description="Policy gateway for MCP.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("-c", "--config", type=Path, default=Path("gateway.yaml"))

    commands.add_parser("demo", help="run a local demo, nothing to configure")
    commands.add_parser("token", help="create a token and its hash")
    commands.add_parser("validate", parents=[shared], help="check the config")
    commands.add_parser("lock", parents=[shared], help="pin the current tool definitions")
    commands.add_parser("serve", parents=[shared], help="run the HTTP gateway")
    stdio = commands.add_parser("stdio", parents=[shared], help="run for one local MCP client")
    stdio.add_argument("--client", required=True, help="client id from the config")
    approvals = commands.add_parser("approvals", parents=[shared], help="list or decide requests")
    group = approvals.add_mutually_exclusive_group()
    group.add_argument("--approve", metavar="ID")
    group.add_argument("--deny", metavar="ID")
    commands.add_parser("verify", parents=[shared], help="check the audit log for tampering")
    return parser


async def _stdio(config: Config, client_id: str) -> None:
    client = next((c for c in config.clients if c.id == client_id), None)
    if client is None:
        raise ConfigError(f"unknown client '{client_id}'")
    gateway = Gateway(config, Lockfile(config.lockfile).load())
    server = gateway.server(lambda _: client)
    async with gateway.running(), stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def _approvals(config: Config, args: argparse.Namespace) -> int:
    cfg = config.approvals
    store = ApprovalStore(cfg.database, cfg.expires_seconds, cfg.max_pending_per_client)
    request_id = args.approve or args.deny
    if not request_id:
        for item in store.pending():
            # JSON escapes control characters, so arguments cannot alter the terminal.
            print(json.dumps(item))
        return 0
    approver = f"cli:{getpass.getuser()}"
    audit = AuditLog(config.audit.path, config.audit.key, config.audit.redact)
    audit.write("decision", approver=approver, approval=request_id, approve=bool(args.approve))
    store.decide(request_id, approver, bool(args.approve))
    print(f"{'Approved' if args.approve else 'Denied'} {request_id}")
    return 0


def _run(args: argparse.Namespace) -> int:
    if args.command == "demo":
        anyio.run(run_demo)
        return 0
    if args.command == "token":
        token = secrets.token_urlsafe(32)
        print(
            f"token (give to the client):  {token}\n"
            f"token_sha256 (put in config): {hash_token(token)}"
        )
        return 0
    config = load_config(args.config)
    if args.command == "validate":
        print(f"{args.config} is valid: {len(config.servers)} servers, {len(config.rules)} rules")
    elif args.command == "lock":
        changes = anyio.run(lock, config)
        for name, status in changes.items():
            print(f"{status:<8} {name}")
        print(f"Wrote {config.lockfile}" if changes else "No changes")
    elif args.command == "serve":
        app = build_app(Gateway(config, Lockfile(config.lockfile).load()))
        uvicorn.run(app, host=config.listen.host, port=config.listen.port, server_header=False)
    elif args.command == "stdio":
        anyio.run(_stdio, config, args.client)
    elif args.command == "approvals":
        return _approvals(config, args)
    elif args.command == "verify":
        result = AuditLog(config.audit.path, config.audit.key, []).verify()
        if result.problem:
            print(f"TAMPERED: {result.problem}")
            return 1
        print(f"{result.records} records verified, last mac {result.last_mac}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # stdout belongs to the MCP protocol in stdio mode, so logs go to stderr.
    logging.basicConfig(
        level=logging.ERROR if args.command == "demo" else logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        return _run(args)
    except (ConfigError, ApprovalError, AuditError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
