"""Configuration loading and validation."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlsplit

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

SEPARATOR = "__"
Identifier = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
TokenHash = Field(pattern=r"^[0-9a-f]{64}$")


class ConfigError(Exception):
    """The configuration cannot be used."""


class Strict(BaseModel):
    """Unknown keys are errors: a typo must never silently drop a security rule."""

    model_config = ConfigDict(extra="forbid")


class ServerConfig(Strict):
    """An upstream MCP server: a local command or a remote URL."""

    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = {}
    url: str | None = None
    headers: dict[str, str] = {}
    timeout_seconds: float = Field(default=30, gt=0, le=3600)

    @model_validator(mode="after")
    def _one_transport(self) -> Self:
        if bool(self.command) == bool(self.url):
            raise ValueError("set exactly one of 'command' or 'url'")
        if self.url:
            parts = urlsplit(self.url)
            local = parts.hostname in ("localhost", "127.0.0.1", "::1")
            if parts.scheme != "https" and not (parts.scheme == "http" and local):
                raise ValueError("remote servers must use https")
        return self


class Rule(Strict):
    """Applies when the role, the tool pattern and every argument condition match."""

    roles: list[str] = Field(min_length=1)
    tools: list[str] = Field(min_length=1)
    action: Literal["allow", "approve", "deny"]
    when: dict[str, dict[str, Any]] = {}

    @field_validator("when")
    @classmethod
    def _typed_schemas(cls, value: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        for name, schema in value.items():
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as exc:
                raise ValueError(f"condition on '{name}' is not a valid JSON Schema") from exc
            # Without a type, {"maximum": 100} accepts the string "9999".
            if not {"type", "const", "enum"} & schema.keys():
                raise ValueError(f"condition on '{name}' needs 'type', 'const' or 'enum'")
        return value


class ClientConfig(Strict):
    id: str = Identifier
    token_sha256: str = TokenHash
    roles: list[str] = Field(min_length=1)
    calls_per_minute: int = Field(default=60, ge=1)


class ApproverConfig(Strict):
    id: str = Identifier
    token_sha256: str = TokenHash


class ApprovalConfig(Strict):
    database: Path = Path("data/approvals.db")
    expires_seconds: int = Field(default=900, ge=1)
    max_pending_per_client: int = Field(default=20, ge=1)


class AuditConfig(Strict):
    path: Path = Path("data/audit.jsonl")
    key: str = Field(min_length=32)
    redact: list[str] = ["password", "secret", "token", "api_key", "authorization", "card"]


class ListenConfig(Strict):
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=0, le=65535)
    allowed_hosts: list[str] = ["127.0.0.1:*", "localhost:*"]
    allowed_origins: list[str] = []


class Config(Strict):
    servers: dict[str, ServerConfig] = Field(min_length=1)
    clients: list[ClientConfig] = Field(min_length=1)
    approvers: list[ApproverConfig] = []
    rules: list[Rule] = []
    audit: AuditConfig
    approvals: ApprovalConfig = ApprovalConfig()
    listen: ListenConfig = ListenConfig()
    lockfile: Path = Path("tools.lock.json")
    max_result_bytes: int = Field(default=1_000_000, ge=1000)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for name in self.servers:
            if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
                raise ValueError("server names use lowercase letters, digits and hyphens")
        people: list[ClientConfig | ApproverConfig] = [*self.clients, *self.approvers]
        if len({p.id for p in people}) != len(people):
            raise ValueError("client and approver ids must be unique")
        if len({p.token_sha256 for p in people}) != len(people):
            raise ValueError("every client and approver needs its own token")
        known = {role for c in self.clients for role in c.roles}
        for rule in self.rules:
            unknown = set(rule.roles) - known - {"*"}
            if unknown:
                raise ValueError(f"rule uses unknown role: {', '.join(sorted(unknown))}")
        return self


_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    if not isinstance(value, str):
        return value

    def lookup(match: re.Match[str]) -> str:
        found = os.environ.get(match.group(1))
        if not found:
            raise ConfigError(f"environment variable {match.group(1)} is not set")
        return found

    return _ENV.sub(lookup, value)


def load_config(path: Path) -> Config:
    """Load a config. Relative file paths are resolved from the config's folder."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        config = Config.model_validate(_expand_env(raw))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML") from exc
    except ValidationError as exc:
        # Input values are left out because they may be secrets.
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'file'}: {e['msg']}"
            for e in exc.errors(include_input=False)
        )
        raise ConfigError(f"{path}: {details}") from exc
    base = path.resolve().parent
    config.lockfile = base / config.lockfile
    config.audit.path = base / config.audit.path
    config.approvals.database = base / config.approvals.database
    return config
