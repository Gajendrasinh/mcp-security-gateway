"""Append-only audit log. Each record is linked to the one before it with an HMAC."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
_MAX_TEXT = 200


class AuditError(Exception):
    """The audit log cannot be written or trusted. Callers must refuse the tool call."""


@dataclass(frozen=True)
class Verification:
    records: int
    last_mac: str
    problem: str | None = None


class AuditLog:
    def __init__(self, path: Path, key: str, redact: list[str]) -> None:
        self._path = path
        self._key = key.encode()
        self._redact = [name.lower() for name in redact]

    def _mac(self, record: dict[str, Any]) -> str:
        body = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hmac.new(self._key, body.encode(), hashlib.sha256).hexdigest()

    def clean(self, value: Any, name: str = "") -> Any:
        """Mask sensitive fields and shorten long text."""
        if any(word in name.lower() for word in self._redact):
            return "[REDACTED]"
        if isinstance(value, dict):
            return {k: self.clean(v, str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [self.clean(v) for v in value]
        if isinstance(value, str) and len(value) > _MAX_TEXT:
            return f"{value[:_MAX_TEXT]}... [{len(value)} characters]"
        return value

    def write(self, event: str, **fields: Any) -> None:
        """Append one record and flush it to disk. Safe across processes."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "r+b") as file:
                fcntl.flock(file, fcntl.LOCK_EX)
                seq, prev = self._tail(file)
                record = {
                    "seq": seq + 1,
                    "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
                    "event": event,
                    **fields,
                    "prev": prev,
                }
                record["mac"] = self._mac(record)
                file.write(json.dumps(record, ensure_ascii=True).encode() + b"\n")
                file.flush()
                os.fsync(file.fileno())
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise AuditError(f"audit log is not writable or is damaged: {exc}") from exc

    @staticmethod
    def _tail(file: Any) -> tuple[int, str]:
        size = file.seek(0, os.SEEK_END)
        if size == 0:
            return 0, GENESIS
        block = 4096
        while True:
            start = max(0, size - block)
            file.seek(start)
            data = file.read(size - start)
            if not data.endswith(b"\n"):
                raise ValueError("last record is incomplete")
            lines = data[:-1].split(b"\n")
            if len(lines) > 1 or start == 0:
                last = json.loads(lines[-1])
                return int(last["seq"]), str(last["mac"])
            block *= 4

    def verify(self) -> Verification:
        """Detect edited, inserted, reordered and removed records.

        Records cut from the end cannot be noticed from the file alone, so compare the returned
        count and MAC with a copy kept elsewhere.
        """
        seq, prev = 0, GENESIS
        try:
            with self._path.open("rb") as file:
                for line in file:
                    try:
                        record = json.loads(line)
                        mac = record.pop("mac")
                        intact = (
                            record["seq"] == seq + 1
                            and record["prev"] == prev
                            and hmac.compare_digest(mac, self._mac(record))
                        )
                    except (ValueError, KeyError, TypeError, AttributeError):
                        intact = False
                    if not intact:
                        return Verification(seq, prev, f"record {seq + 1} was changed or removed")
                    seq, prev = seq + 1, mac
        except OSError as exc:
            raise AuditError(f"cannot read audit log: {exc.strerror}") from exc
        return Verification(seq, prev)
