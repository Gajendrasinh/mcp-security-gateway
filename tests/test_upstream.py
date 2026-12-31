import pytest
from mcp.shared.exceptions import MCPError
from mcp_types.jsonrpc import CONNECTION_CLOSED

from mcp_gateway.config import ServerConfig
from mcp_gateway.upstream import Upstream, UpstreamError

pytestmark = pytest.mark.anyio


class DeadClient:
    def __init__(self, error):
        self.error = error

    async def call_tool(self, *_):
        raise self.error

    list_tools = call_tool


@pytest.mark.parametrize("error", [MCPError(CONNECTION_CLOSED, "closed"), OSError("reset")])
async def test_lost_connection_is_unusable_at_once(error):
    upstream = Upstream("shop", ServerConfig(command="unused"))
    upstream._client = DeadClient(error)
    with pytest.raises(UpstreamError) as first:
        await upstream.call("search", {})
    assert first.value.sent
    # No waiting here: health and the next call must not use the dead connection.
    assert not upstream.connected
    with pytest.raises(UpstreamError) as second:
        await upstream.call("search", {})
    assert not second.value.sent


async def test_late_failure_of_an_old_connection_keeps_the_new_one():
    upstream = Upstream("shop", ServerConfig(command="unused"))
    new = DeadClient(None)

    class Slow(DeadClient):
        async def call_tool(self, *_):
            upstream._client = new  # reconnected while this call was running
            raise self.error

    upstream._client = Slow(OSError("reset"))
    with pytest.raises(UpstreamError):
        await upstream.call("search", {})
    assert upstream._client is new and not upstream._broken.is_set()


async def test_failed_refresh_drops_the_connection():
    upstream = Upstream("shop", ServerConfig(command="unused"))
    upstream._client, upstream._listed_at = DeadClient(OSError("reset")), float("-inf")
    assert await upstream.tools() == {}
    assert not upstream.connected
