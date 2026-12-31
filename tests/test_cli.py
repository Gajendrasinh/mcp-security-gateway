import os
import subprocess
import sys

import pytest
import yaml
from conftest import AGENT, APPROVER, text
from mcp import Client, StdioServerParameters

from mcp_gateway.approvals import ApprovalStore
from mcp_gateway.cli import main
from mcp_gateway.config import ConfigError, load_config
from mcp_gateway.demo import demo_config


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_KEY", "k" * 40)
    data = demo_config(tmp_path, AGENT, APPROVER).model_dump(mode="json")
    data["audit"] = {"path": "data/audit.jsonl", "key": "${AUDIT_KEY}"}
    data["approvals"]["database"] = "data/approvals.db"
    data["lockfile"] = "tools.lock.json"
    file = tmp_path / "gateway.yaml"
    file.write_text(yaml.safe_dump(data))
    return file


def test_lock_validate_approve_verify(path, capsys):
    c = ["-c", str(path)]
    assert main(["validate", *c]) == 0
    assert main(["serve", *c]) == 2
    assert "mcp-gateway lock" in capsys.readouterr().err
    assert main(["lock", *c]) == 0
    assert "new      shop__refund" in capsys.readouterr().out
    store = ApprovalStore(load_config(path).approvals.database)
    request_id = store.request("support-agent", "shop__refund", {"note": "\x1b[2J"}, "k")
    assert main(["approvals", *c]) == 0
    out = capsys.readouterr().out
    assert request_id in out and "\x1b" not in out
    assert main(["approvals", *c, "--approve", request_id]) == 0
    assert main(["approvals", *c, "--approve", request_id]) == 2
    assert store.consume("k")[1].startswith("cli:")
    assert main(["verify", *c]) == 0
    log = load_config(path).audit.path
    log.write_text(log.read_text().replace("true", "false", 1))
    assert main(["verify", *c]) == 1


@pytest.mark.anyio
async def test_stdio_mode(path):
    subprocess.run([sys.executable, "-m", "mcp_gateway", "lock", "-c", str(path)], check=True)
    args = ["-m", "mcp_gateway", "stdio", "-c", str(path), "--client", "support-agent"]
    params = StdioServerParameters(
        command=sys.executable, args=args, env={"AUDIT_KEY": os.environ["AUDIT_KEY"]}
    )
    async with Client(params) as client:
        assert "A-1001" in text(await client.call_tool("shop__search_orders", {"customer": "Ana"}))
        assert (await client.call_tool("shop__delete_customer", {"customer": "Ana"})).is_error


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(typo=1),
        lambda d: d["servers"].update(bad_name={"command": "x"}),
        lambda d: d["servers"]["shop"].update(url="https://a.example"),
        lambda d: d["servers"].update(web={"url": "http://remote.example/mcp"}),
        lambda d: d["approvers"][0].update(token_sha256=d["clients"][0]["token_sha256"]),
        lambda d: d["approvers"][0].update(id="support-agent"),
        lambda d: d["rules"][0].update(roles=["suport"]),
        lambda d: d["audit"].update(key="short-key"),
        lambda d: d["audit"].update(key="${NOT_SET_ANYWHERE}"),
    ],
)
def test_unsafe_configs_are_rejected(path, change):
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError) as err:
        load_config(path)
    assert "short-key" not in str(err.value)


def test_token_and_demo(capsys):
    assert main(["token"]) == 0
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "record 6 was changed or removed" in out
