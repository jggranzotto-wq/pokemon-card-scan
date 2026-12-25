"""Small HTTP helper. Retries the free catalog hosts when they blip."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

USER_AGENT = "cardwatch/1.0 (personal pokemon card identifier)"


def _request(url: str, *, headers: dict[str, str] | None, timeout: float) -> tuple[int, bytes]:
    merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        merged.update(headers)
    req = urllib.request.Request(url, headers=merged)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        body = error.read() if error.fp is not None else b""
        return error.code, body


def get_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 30,
    attempts: int = 4,
) -> bytes:
    last_status = 0
    for attempt in range(attempts):
        try:
            status, body = _request(url, headers=headers, timeout=timeout)
        except (urllib.error.URLError, TimeoutError, OSError):
            status, body = 0, b""
        if status == 200 and body:
            return body
        last_status = status
        if status not in (0, 429, 500, 502, 503, 504) and attempt == 0:
            raise RuntimeError(f"HTTP {status} for {url}")
        time.sleep(min(8, 0.6 * (2**attempt)))
    raise RuntimeError(f"HTTP {last_status or 'network'} for {url}")


def get_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 40,
    attempts: int = 5,
) -> object:
    body = get_bytes(url, headers=headers, timeout=timeout, attempts=attempts)
    try:
        return json.loads(body.decode("utf-8"))
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Response was not JSON for {url}") from error


def post_json(
    url: str,
    payload: dict,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 30,
) -> tuple[int, object]:
    merged = {"User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"}
    if headers:
        merged.update(headers)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=merged, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        raw = error.read() if error.fp is not None else b""
        status = error.code
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        return status, raw.decode("utf-8", errors="replace")[:400]
