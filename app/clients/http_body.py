"""Bound upstream response bodies before parsing."""

import httpx

IDENTITY_ENCODING = {"Accept-Encoding": "identity"}


class ResponseBodyError(Exception):
    pass


async def read_limited_body(response: httpx.Response, limit: int) -> bytes:
    # Avoid allocating an oversized decompressed chunk before checking the limit.
    if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        raise ResponseBodyError("応答の HTTP 圧縮形式が想定と異なります。")
    length = response.headers.get("Content-Length", "").strip().lstrip("0")
    maximum = str(limit)
    if length.isascii() and length.isdecimal() and (
        len(length) > len(maximum) or (len(length) == len(maximum) and length > maximum)
    ):
        raise ResponseBodyError("応答サイズが上限を超えています。")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > limit:
            raise ResponseBodyError("応答サイズが上限を超えています。")
        body.extend(chunk)
    return bytes(body)
