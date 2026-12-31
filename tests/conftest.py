import json

import pytest

from mcp_gateway.demo import demo_config, lock

AGENT, APPROVER = "agent-token-" + "a" * 30, "approver-token-" + "b" * 30


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def config(tmp_path, anyio_backend):
    cfg = demo_config(tmp_path, AGENT, APPROVER)
    await lock(cfg)
    return cfg


def events(config):
    return [json.loads(line) for line in config.audit.path.read_text().splitlines()]


def text(result):
    return result.content[0].text
