"""EDINET API v2 client. Errors deliberately never include request URLs or bodies."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Any

import httpx

from app.clients.http_body import IDENTITY_ENCODING, ResponseBodyError, read_limited_body
from app.config import Settings

DOC_ID = re.compile(r"^[A-Z0-9]{8}$")
_FIELDS = (
    "seqNumber",
    "docID",
    "edinetCode",
    "secCode",
    "filerName",
    "docTypeCode",
    "docDescription",
    "submitDateTime",
    "issuerEdinetCode",
    "subjectEdinetCode",
    "parentDocID",
    "pdfFlag",
    "legalStatus",
    "withdrawalStatus",
    "docInfoEditStatus",
    "disclosureStatus",
    "opeDateTime",
)


class EdinetError(Exception):
    """Safe EDINET error without provider content or URL."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class EdinetAuthError(EdinetError):
    """EDINET rejected the API key."""


class _IntervalLimiter:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.last = 0.0

    async def wait(self, spacing: float):
        async with self.lock:
            delay = self.last + spacing - monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self.last = monotonic()


_limiter = _IntervalLimiter()


class EdinetClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep=asyncio.sleep,
        limiter: _IntervalLimiter = _limiter,
        before_request: Callable[[], Awaitable[None]] | None = None,
    ):
        if not settings.edinet_active or not settings.edinet_api_key:
            raise EdinetError("EDINET APIキーが設定されていません")
        self._key = settings.edinet_api_key.get_secret_value()
        self._spacing = settings.edinet_min_request_interval_seconds
        self._sleep = sleep
        self._limiter = limiter
        self._before_request = before_request
        try:
            self._http = httpx.AsyncClient(
                base_url=settings.edinet_base_url.rstrip("/") + "/",
                timeout=30,
                transport=transport,
                follow_redirects=False,
                trust_env=False,
            )
        except (httpx.InvalidURL, ValueError):
            raise EdinetError("EDINET APIの接続設定が無効です") from None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self._http.aclose()

    async def _get(self, path: str, *, params: dict[str, str], cap: int) -> tuple[bytes, str]:
        last_error = EdinetError("EDINETへの接続を完了できませんでした")
        for attempt in range(3):
            delay = float(2**attempt)
            await self._limiter.wait(self._spacing)
            if self._before_request is not None:
                await self._before_request()
            try:
                async with asyncio.timeout(35):
                    async with self._http.stream(
                        "GET", path, params={**params, "Subscription-Key": self._key}, headers=IDENTITY_ENCODING
                    ) as response:
                        status = response.status_code
                        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                        if status == 401:
                            raise EdinetAuthError("EDINET APIキーを確認してください (401)")
                        if status == 429:
                            retry_after = response.headers.get("Retry-After", "2")
                            try:
                                delay = min(300, max(0, float(retry_after)))
                            except ValueError:
                                try:
                                    retry_at = parsedate_to_datetime(retry_after)
                                    delay = min(300, max(0, (retry_at - datetime.now(UTC)).total_seconds()))
                                except (TypeError, ValueError, OverflowError):
                                    delay = 2
                            last_error = EdinetError("EDINETの利用上限に達しました (429)")
                        elif status >= 500 or status == 200:
                            body = await read_limited_body(response, cap)
                            if status == 200:
                                if content_type == "application/pdf":
                                    return body, content_type
                                if content_type in ("application/json", "text/json", ""):
                                    try:
                                        payload = json.loads(body)
                                    except (ValueError, UnicodeDecodeError):
                                        payload = None
                                    meta = payload.get("metadata") if isinstance(payload, dict) else None
                                    code = str(meta.get("status", "")) if isinstance(meta, dict) else ""
                                    status_code = payload.get("StatusCode") if isinstance(payload, dict) else None
                                    if status_code == 401 or code == "401":
                                        raise EdinetAuthError("EDINET APIキーを確認してください (401)")
                                    if status_code == 429 or code == "429":
                                        last_error = EdinetError("EDINETの利用上限に達しました (429)")
                                    elif (
                                        isinstance(payload, dict)
                                        and code == "200"
                                        and isinstance(payload.get("results"), list)
                                    ):
                                        return body, content_type
                                    elif code in ("400", "404"):
                                        raise EdinetError(f"EDINETがリクエストを受け付けませんでした ({code})")
                                    else:
                                        last_error = EdinetError("EDINETで一時的なエラーが発生しました")
                                else:
                                    last_error = EdinetError("EDINETから予期しない応答がありました")
                            else:
                                last_error = EdinetError(f"EDINETで一時的なエラーが発生しました ({status})")
                        else:
                            raise EdinetError(f"EDINETがリクエストを受け付けませんでした ({status})")
            except EdinetAuthError:
                raise
            except ResponseBodyError as exc:
                raise EdinetError(f"EDINET応答のサイズが上限を超えました: {exc}") from None
            except (httpx.RequestError, TimeoutError):
                last_error = EdinetError("EDINETへの接続を完了できませんでした")
            if attempt < 2:
                await self._sleep(delay)
        raise last_error

    async def documents(self, day: date) -> list[dict[str, Any]]:
        body, _ = await self._get("documents.json", params={"date": day.isoformat(), "type": "2"}, cap=20 * 1024**2)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise EdinetError("EDINETの応答形式が不正です") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise EdinetError("EDINETの応答形式が不正です")
        return [{key: row.get(key) for key in _FIELDS} for row in payload["results"] if isinstance(row, dict)]

    async def pdf(self, doc_id: str) -> bytes:
        if not DOC_ID.fullmatch(doc_id):
            raise EdinetError("書類IDの形式が不正です")
        body, content_type = await self._get(f"documents/{doc_id}", params={"type": "2"}, cap=30 * 1024**2)
        if content_type != "application/pdf":
            raise EdinetError("PDFを取得できませんでした")
        return body
