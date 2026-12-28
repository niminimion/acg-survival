"""Firewall layer 3: read-only wallet view.

Reads one public number (USDC balance on Base) over public RPC. There is no
signing code here and no key to load. Any failure degrades to the last value.
"""
from __future__ import annotations

import re
from typing import Callable

from agent.net import NetError, post_json

_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
USDC_DECIMALS = 6


def read_wallet(settings: dict, previous: dict, checked_at: str, offline: bool = False,
                rpc: Callable[..., dict] = post_json) -> dict:
    address = settings.get("address") or ""
    view = {
        "network": settings["network"],
        "address": address,
        "explorer_url": None,
        "usdc_balance": None,
        "status": "not_configured",
        "checked_at": None,
    }
    if not address:
        return view
    if not _ADDRESS.fullmatch(address):
        # Never echo it: someone may have pasted a private key by mistake.
        return {**view, "address": "", "status": "invalid_address"}
    view["explorer_url"] = settings["explorer_url"] + address
    if previous.get("address") == address:
        view.update(usdc_balance=previous.get("usdc_balance"), checked_at=previous.get("checked_at"))
    if offline:
        return {**view, "status": "offline"}
    call = {"to": settings["usdc_contract"], "data": "0x70a08231" + address[2:].lower().rjust(64, "0")}
    try:
        reply = rpc(settings["rpc_url"],
                    {"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": [call, "latest"]}, timeout=15)
        balance = int(reply["result"], 16) / 10 ** USDC_DECIMALS
    except (NetError, KeyError, TypeError, ValueError):
        return {**view, "status": "stale"}
    return {**view, "usdc_balance": balance, "status": "ok", "checked_at": checked_at}
