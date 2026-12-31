import json
import multiprocessing
import stat
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import pytest

from mcp_gateway.approvals import ApprovalError, ApprovalStore, fingerprint
from mcp_gateway.audit import AuditError, AuditLog

KEY = "k" * 32


def write_many(path):
    log = AuditLog(path, KEY, [])
    for n in range(25):
        log.write("e", n=n)


def test_audit_chain_survives_parallel_processes(tmp_path):
    path = tmp_path / "a.jsonl"
    with ProcessPoolExecutor(4, multiprocessing.get_context("spawn")) as pool:
        list(pool.map(write_many, [path] * 4))
    result = AuditLog(path, KEY, []).verify()
    assert (result.records, result.problem) == (100, None)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("attack", ["edit", "delete", "swap", "insert", "first"])
def test_audit_detects_tampering(tmp_path, attack):
    path = tmp_path / "a.jsonl"
    log = AuditLog(path, KEY, [])
    for n in range(5):
        log.write("e", n=n)
    lines = path.read_text().splitlines()
    if attack == "edit":
        lines[2] = lines[2].replace('"n": 2', '"n": 9')
    elif attack == "delete":
        del lines[2]
    elif attack == "swap":
        lines[1], lines[2] = lines[2], lines[1]
    elif attack == "insert":
        lines.insert(2, lines[2])
    else:
        del lines[0]
    path.write_text("\n".join(lines) + "\n")
    assert log.verify().problem
    assert AuditLog(path, "x" * 32, []).verify().problem


def test_audit_refuses_a_damaged_file(tmp_path):
    path = tmp_path / "a.jsonl"
    path.write_text('{"seq": 1')
    with pytest.raises(AuditError):
        AuditLog(path, KEY, []).write("e")


def test_audit_handles_records_larger_than_a_block(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl", KEY, [])
    for _ in range(3):
        log.write("e", blob="x" * 20_000)
    assert log.verify().records == 3


def test_audit_redacts_nested_values(tmp_path):
    cleaned = AuditLog(tmp_path / "a", KEY, ["password"]).clean(
        {"user": "ana", "auth": [{"Password": "hunter2"}], "note": "y" * 500}
    )
    assert "hunter2" not in json.dumps(cleaned)
    assert cleaned["user"] == "ana" and len(cleaned["note"]) < 300


def store(tmp_path, now, **kw):
    return ApprovalStore(tmp_path / "a.db", expires_seconds=60, clock=lambda: now[0], **kw)


def test_approval_is_used_once_even_in_parallel(tmp_path):
    db = store(tmp_path, [0.0])
    db.decide(db.request("c", "t", {}, "key"), "maria", True)
    with ThreadPoolExecutor(8) as pool:
        used = [r for r in pool.map(lambda _: db.consume("key"), range(16)) if r]
    assert len(used) == 1 and used[0][1] == "maria"


def test_approval_expiry_denial_and_limits(tmp_path):
    now = [0.0]
    db = store(tmp_path, now, max_pending=1)
    first = db.request("c", "t", {"a": 1}, "k1")
    assert db.request("c", "t", {"a": 1}, "k1") == first
    with pytest.raises(ApprovalError, match="too many"):
        db.request("c", "t", {}, "k2")
    assert db.pending()[0]["arguments"] == {"a": 1}
    db.decide(first, "maria", False)
    assert db.consume("k1") is None
    with pytest.raises(ApprovalError, match="denied"):
        db.request("c", "t", {"a": 1}, "k1")
    with pytest.raises(ApprovalError):
        db.decide(first, "maria", True)
    now[0] = 61
    late = db.request("c", "t", {"a": 1}, "k1")
    now[0] = 200
    with pytest.raises(ApprovalError):
        db.decide(late, "maria", True)


def test_approval_expires_after_decision(tmp_path):
    now = [0.0]
    db = store(tmp_path, now)
    db.decide(db.request("c", "t", {}, "k"), "maria", True)
    now[0] = 61
    assert db.consume("k") is None


def test_fingerprint_binds_everything():
    base = fingerprint("c", "t", "d", {"a": 1, "b": 2})
    assert base == fingerprint("c", "t", "d", {"b": 2, "a": 1})
    others = [("x", "t", "d", {"a": 1, "b": 2}), ("c", "x", "d", {"a": 1, "b": 2})]
    others += [("c", "t", "x", {"a": 1, "b": 2}), ("c", "t", "d", {"a": 1, "b": 3})]
    assert all(fingerprint(*o) != base for o in others)
