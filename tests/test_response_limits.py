import asyncio
from datetime import date

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import SecretStr

from app.clients import fund_client
from app.clients.jquants_client import JQuantsClient, JQuantsError, RequestLimiter
from app.exceptions import ExternalAPIError
from tera_mcp.client import Settings, TQLClient


class OversizedStream(httpx.AsyncByteStream):
    def __init__(self, limit):
        self.count = limit // (1024**2) + 1
        self.read = 0
        self.closed = False

    async def __aiter__(self):
        chunk = b"x" * (1024**2)
        for _ in range(self.count + 1):
            self.read += 1
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize(("source", "status", "limit", "error"), [
    ("fund", 200, 2, ExternalAPIError),
    ("jquants", 200, 20, JQuantsError),
    ("jquants", 403, 20, JQuantsError),
    ("mcp", 200, 20, ToolError),
])
def test_bounded_httpx_streams(settings, source, status, limit, error):
    stream = OversizedStream(limit * 1024**2)

    def handle(request):
        assert request.headers["Accept-Encoding"] == "identity"
        return httpx.Response(status, stream=stream)

    transport = httpx.MockTransport(handle)

    async def run():
        if source == "fund":
            await fund_client.fetch_latest("0331418A", transport=transport)
        elif source == "jquants":
            settings.jquants_api_key = SecretStr("test-key")
            async with JQuantsClient(settings, transport=transport, limiter=RequestLimiter()) as client:
                await client.summaries(date(2026, 1, 1))
        else:
            async with TQLClient(Settings(), transport=transport) as client:
                await client.get("/user/me")

    with pytest.raises(error, match="応答サイズが上限を超えています"):
        asyncio.run(run())
    assert stream.closed and stream.read == stream.count


@pytest.mark.parametrize(("headers", "message"), [
    ({"Content-Length": "2097153"}, "応答サイズが上限を超えています"),
    ({"Content-Encoding": "gzip"}, "HTTP 圧縮形式が想定と異なります"),
])
def test_fund_rejects_oversize_and_compression_headers_before_reading(headers, message):
    stream = OversizedStream(2 * 1024**2)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, headers=headers, stream=stream))
    with pytest.raises(ExternalAPIError, match=message):
        asyncio.run(fund_client.fetch_latest("0331418A", transport=transport))
    assert stream.closed and stream.read == 0
