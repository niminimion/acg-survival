"""Minimal HTTPS JSON client.

Redirects are refused so an Authorization header can never follow one to
another host. Errors never include the URL, because some URLs carry tokens.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

MAX_RESPONSE_BYTES = 4_000_000


class NetError(Exception):
    """`maybe_billed` is True when the server may have done the work anyway."""

    def __init__(self, message: str, status: int | None = None, maybe_billed: bool = False):
        super().__init__(message)
        self.status = status
        self.maybe_billed = maybe_billed


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def post_json(url: str, payload: dict, headers: dict | None = None, timeout: float = 30) -> dict:
    if not url.startswith("https://"):
        raise NetError("refusing a non-HTTPS request")
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "acg-survival/1.0", **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise NetError(f"HTTP {exc.code}", status=exc.code) from None
    except OSError as exc:  # URLError, timeouts, resets
        raise NetError(f"network error ({type(exc).__name__})", maybe_billed=True) from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise NetError("response too large", maybe_billed=True)
    try:
        data = json.loads(raw)
    except ValueError:
        raise NetError("response was not JSON", maybe_billed=True) from None
    if not isinstance(data, dict):
        raise NetError("unexpected response shape", maybe_billed=True)
    return data
