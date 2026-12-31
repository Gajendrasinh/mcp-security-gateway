"""End-to-end tests: real client, HTTP gateway and stdio server."""

import httpx2
import pytest
from conftest import AGENT, APPROVER, events, text
from mcp_types.version import LATEST_MODERN_VERSION

from mcp_gateway.audit import AuditLog
from mcp_gateway.config import Config, Rule
from mcp_gateway.demo import connect, demo_config, lock, serve

pytestmark = pytest.mark.anyio


def api(token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx2.AsyncClient(headers=headers)


@pytest.mark.parametrize("mode", ["auto", "legacy", LATEST_MODERN_VERSION])
async def test_policy_for_new_and_old_clients(config, mode):
    async with serve(config) as url, connect(url, AGENT, mode) as client:
        listed = await client.list_tools()
        assert [t.name for t in listed.tools] == ["shop__refund", "shop__search_orders"]
        assert listed.cache_scope == "private"
        ok = await client.call_tool("shop__refund", {"order": "A", "amount": 5})
        assert "Refunded 5.00" in text(ok)
        hidden = await client.call_tool("shop__delete_customer", {"customer": "Ana"})
        missing = await client.call_tool("shop__nothing", {})
        assert hidden.is_error and text(hidden) == text(missing)
        negative = await client.call_tool("shop__refund", {"order": "A", "amount": -5})
        assert "Policy does not allow" in text(negative)
    log = events(config)
    assert [e["event"] for e in log[:2]] == ["allowed", "completed"]
    assert {e["client"] for e in log} == {"support-agent"}
    assert AuditLog(config.audit.path, config.audit.key, []).verify().problem is None


async def test_authentication_and_role_separation(config):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    async with serve(config) as url:
        for token, path, status in [
            (None, "/mcp", 401),
            ("wrong", "/mcp", 401),
            (APPROVER, "/mcp", 403),
            (None, "/approvals", 401),
            (AGENT, "/approvals", 403),
            (AGENT, "/approvals/abc", 403),
        ]:
            async with api(token) as http:
                assert (await http.post(url + path, json=body)).status_code == status, path
        async with api() as http:
            assert (await http.get(url + "/healthz")).json() == {"status": "ok"}
        async with api(AGENT) as http:
            evil = await http.post(url + "/mcp", json=body, headers={"Host": "evil.example"})
            assert evil.status_code == 421


async def test_approval_flow(config):
    big = {"order": "A", "amount": 500}
    async with serve(config) as url, connect(url, AGENT) as client, api(APPROVER) as http:
        waiting = await client.call_tool("shop__refund", big)
        assert waiting.is_error
        item = (await http.get(f"{url}/approvals")).json()["pending"][0]
        assert item["arguments"] == big and item["id"] in text(waiting)
        link = f"{url}/approvals/{item['id']}"
        for bad in ({"decision": "maybe"}, [], {"decision": "x" * 2000}):
            assert (await http.post(link, json=bad)).status_code in (400, 413)
        assert (await http.post(link, json={"decision": "approve"})).status_code == 200
        assert (await http.post(link, json={"decision": "deny"})).status_code == 404
        other = await client.call_tool("shop__refund", {"order": "A", "amount": 501})
        assert "must approve" in text(other)
        assert "Refunded 500.00" in text(await client.call_tool("shop__refund", big))
        assert "must approve" in text(await client.call_tool("shop__refund", big))
    used = next(e for e in events(config) if e["event"] == "allowed")
    assert used["approved_by"] == "maria"


async def test_changed_and_new_tools_are_blocked(config, tmp_path):
    changed = demo_config(tmp_path, AGENT, APPROVER, changed=True)
    async with serve(changed) as url, connect(url, AGENT) as client:
        assert [t.name for t in (await client.list_tools()).tools] == ["shop__refund"]
        assert (await client.call_tool("shop__search_orders", {"customer": "Ana"})).is_error
    assert events(changed)[-1]["reason"] == "tool definition is changed"
    assert await lock(changed) == {"shop__search_orders": "changed"}
    assert await lock(changed) == {}


async def test_no_audit_means_no_action(config):
    config.audit.path.write_text("broken")
    async with serve(config) as url, connect(url, AGENT) as client:
        result = await client.call_tool("shop__refund", {"order": "A", "amount": 5})
    assert result.is_error and "audit" in text(result)
    assert config.audit.path.read_text() == "broken"


async def test_server_crash_is_contained_and_recovers(config):
    import anyio

    config.rules.append(Rule(roles=["support"], tools=["shop__crash"], action="allow"))
    async with serve(config) as url, connect(url, AGENT) as client, api() as http:
        assert "may have run" in text(await client.call_tool("shop__crash", {}))
        with anyio.fail_after(20):
            while (await http.get(f"{url}/healthz")).status_code != 200:
                await anyio.sleep(0.2)
        again = await client.call_tool("shop__search_orders", {"customer": "Ana"})
        assert not again.is_error
    failed = next(e for e in events(config) if e["event"] == "failed")
    assert failed["may_have_run"] is True


async def test_rate_limit_and_result_size(config):
    config.clients[0].calls_per_minute = 2
    config.max_result_bytes = 10
    async with serve(config) as url, connect(url, AGENT) as client:
        first = await client.call_tool("shop__search_orders", {"customer": "Ana"})
        assert "larger than" in text(first)
        await client.call_tool("shop__search_orders", {"customer": "Ana"})
        third = await client.call_tool("shop__search_orders", {"customer": "Ana"})
        assert "Rate limit" in text(third)


async def test_remote_http_server_with_credentials(config, tmp_path):
    """A second gateway in front of the first one, over HTTP."""
    async with serve(config) as url:
        data = config.model_dump()
        outer_dir = tmp_path / "outer"
        outer_dir.mkdir()
        data["servers"] = {
            "remote": {"url": f"{url}/mcp", "headers": {"Authorization": f"Bearer {AGENT}"}}
        }
        data["rules"] = [{"roles": ["*"], "tools": ["remote__*"], "action": "allow"}]
        data["audit"]["path"] = outer_dir / "audit.jsonl"
        data["approvals"]["database"] = outer_dir / "a.db"
        data["lockfile"] = outer_dir / "lock.json"
        outer = Config.model_validate(data)
        await lock(outer)
        async with serve(outer) as outer_url, connect(outer_url, AGENT) as client:
            name = "remote__shop__search_orders"
            assert "A-1001" in text(await client.call_tool(name, {"customer": "Ana"}))


async def test_rejected_logins_are_logged_without_the_token(config, caplog):
    async with serve(config) as url, api("wrong-token-value") as http:
        await http.post(url + "/mcp", json={})
    assert "rejected request without a valid token from 127.0.0.1" in caplog.text
    assert "wrong-token-value" not in caplog.text
