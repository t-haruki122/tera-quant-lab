import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr

from app.clients.edinet_client import EdinetAuthError, EdinetClient, EdinetError, _IntervalLimiter
from app.config import Settings
from app.middleware import TokenRedactingFormatter

KEY = "private-edinet-secret"


def settings():
    value = Settings(_env_file=None)
    value.edinet_api_key = SecretStr(KEY)
    value.edinet_base_url = "https://edinet.invalid/api/v2"
    value.edinet_min_request_interval_seconds = 0.001
    return value


def response(body, status=200, headers=None):
    return httpx.Response(status, content=body, headers={"Content-Type": "application/json", **(headers or {})})


def test_list_parsing_and_query_key():
    seen = []

    async def handler(request):
        seen.append(str(request.url))
        return response(
            json.dumps(
                {
                    "metadata": {"status": "200"},
                    "results": [{"docID": "S100ABCD", "docTypeCode": "350", "unknown": "ignored"}],
                }
            )
        )

    async def run():
        async with EdinetClient(
            settings(), transport=httpx.MockTransport(handler), limiter=_IntervalLimiter()
        ) as client:
            result = await client.documents(__import__("datetime").date(2026, 12, 17))
        assert result[0]["docID"] == "S100ABCD"
        assert "unknown" not in result[0]

    asyncio.run(run())
    assert f"Subscription-Key={KEY}" in seen[0]


@pytest.mark.parametrize(
    "body",
    [
        b'{"metadata":{"status":"400"}}',
        b'{"metadata":{"status":"404"}}',
        b'{"metadata":{"status":"500"}}',
        b'{"StatusCode":429,"message":"Too Many Requests"}',
        b"<html>maintenance</html>",
    ],
)
def test_provider_body_errors_are_safe_and_retryable(body):
    async def handler(request):
        return response(body, headers={"Content-Type": "text/html"} if body.startswith(b"<") else None)

    async def no_sleep(_):
        return None

    async def run():
        async with EdinetClient(
            settings(), transport=httpx.MockTransport(handler), sleep=no_sleep, limiter=_IntervalLimiter()
        ) as client:
            with pytest.raises(EdinetError) as error:
                await client.documents(__import__("datetime").date(2026, 1, 1))
        assert KEY not in str(error.value)

    asyncio.run(run())


def test_auth_body_error_and_http_429_retry_after():
    calls = 0
    delays = []

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return response(b'{"StatusCode":401,"message":"bad"}')
        if calls == 2:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return response(b'{"metadata":{"status":"200"},"results":[]}')

    async def sleep(value):
        delays.append(value)

    async def run():
        async with EdinetClient(
            settings(), transport=httpx.MockTransport(handler), sleep=sleep, limiter=_IntervalLimiter()
        ) as client:
            with pytest.raises(EdinetAuthError) as error:
                await client.documents(__import__("datetime").date(2026, 1, 1))
        assert KEY not in str(error.value)

    asyncio.run(run())

    async def retry_run():
        nonlocal calls
        calls = 1
        async with EdinetClient(
            settings(), transport=httpx.MockTransport(handler), sleep=sleep, limiter=_IntervalLimiter()
        ) as client:
            await client.documents(__import__("datetime").date(2026, 1, 1))

    asyncio.run(retry_run())
    assert 7 in delays


def test_formatter_redacts_subscription_key():
    import logging

    formatter = TokenRedactingFormatter("%(message)s")
    record = logging.LogRecord(
        "x", logging.INFO, "", 0, f"GET https://host/path?Subscription-Key={KEY}&type=2", (), None
    )
    rendered = formatter.format(record)
    assert KEY not in rendered
    assert "Subscription-Key=[非表示]" in rendered


def test_oversized_body_and_doc_id_validation():
    async def handler(request):
        return httpx.Response(200, content=b"x" * (20 * 1024**2 + 1), headers={"Content-Type": "application/json"})

    async def run():
        async with EdinetClient(
            settings(), transport=httpx.MockTransport(handler), limiter=_IntervalLimiter()
        ) as client:
            with pytest.raises(EdinetError):
                await client.documents(__import__("datetime").date(2026, 1, 1))
            with pytest.raises(EdinetError):
                await client.pdf("bad-id")

    asyncio.run(run())


def test_pdf_content_type_distinguishes_pdf_from_http_200_error():
    async def run():
        async def pdf_handler(_request):
            return httpx.Response(200, content=b"%PDF-fixture", headers={"Content-Type": "application/pdf"})

        async with EdinetClient(
            settings(), transport=httpx.MockTransport(pdf_handler), limiter=_IntervalLimiter()
        ) as client:
            assert await client.pdf("S100ABCD") == b"%PDF-fixture"

        async def json_handler(_request):
            return response(b'{"metadata":{"status":"404"}}')

        async with EdinetClient(
            settings(),
            transport=httpx.MockTransport(json_handler),
            sleep=lambda _: asyncio.sleep(0),
            limiter=_IntervalLimiter(),
        ) as client:
            with pytest.raises(EdinetError):
                await client.pdf("S100ABCD")

    asyncio.run(run())
