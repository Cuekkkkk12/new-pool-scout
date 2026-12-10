"""Read-only Solana integration: verify token authorities on-chain.

CoinGecko reports mint/freeze authority from its indexers. Indexes lag and
occasionally disagree with the chain, so the scout cross-checks every
passing token directly against Solana: fetch the mint account via a public
RPC endpoint (``getAccountInfo``) and parse the SPL Token Mint layout
ourselves.

SPL Mint account layout (82 bytes):
    offset  0: mint_authority   COption<Pubkey>  (4-byte tag + 32-byte key)
    offset 36: supply           u64
    offset 44: decimals         u8
    offset 45: is_initialized   bool
    offset 46: freeze_authority COption<Pubkey>  (4-byte tag + 32-byte key)

A COption tag of 0 means the authority is revoked (None) — the safe state.
Token-2022 mints share this base layout, so the same parse applies.

This is strictly read-only: no keys, no signing, no transactions, no funds.
RPC failure (timeout, rate limit, bad address) marks the token
"unverified" instead of crashing the run.
"""

from __future__ import annotations

import base64

import requests

# Public mainnet RPC. Override with SOLANA_RPC_URL for a private endpoint.
DEFAULT_RPC_URL = "https://api.mainnet-beta.solana.com"
RPC_TIMEOUT = 15  # seconds

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58_ALPHABET)}


def b58decode(text):
    """Decode a base58 string to bytes. Raises ValueError on bad input."""
    n = 0
    for ch in text:
        if ch not in _B58_INDEX:
            raise ValueError(f"invalid base58 character: {ch!r}")
        n = n * 58 + _B58_INDEX[ch]
    # Leading '1's encode leading zero bytes.
    pad = len(text) - len(text.lstrip("1"))
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * pad + body


def b58encode(raw):
    """Encode bytes as base58."""
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    n = int.from_bytes(raw, "big") if raw.strip(b"\x00") else 0
    out = ""
    while n:
        n, rem = divmod(n, 58)
        out = _B58_ALPHABET[rem] + out
    return "1" * pad + out


def _parse_coption(data, offset):
    """COption<Pubkey> at offset -> base58 address, or None if revoked."""
    tag = int.from_bytes(data[offset:offset + 4], "little")
    if tag == 0:
        return None
    return b58encode(data[offset + 4:offset + 36])


def parse_mint_account(data):
    """Parse raw mint account bytes -> authority dict. Pure; unit-tested."""
    if len(data) < 82:
        raise ValueError(f"mint account too short: {len(data)} bytes")
    return {
        "mint_authority": _parse_coption(data, 0),
        "supply": int.from_bytes(data[36:44], "little"),
        "decimals": data[44],
        "freeze_authority": _parse_coption(data, 46),
    }


def fetch_mint_authorities(mint, rpc_url=DEFAULT_RPC_URL, session=None):
    """Ask Solana directly. Returns parse_mint_account() dict, or None.

    None means "could not verify" (RPC down, account missing, bad address) —
    callers must treat it as unverified, never as safe.
    """
    try:
        if len(b58decode(mint)) != 32:
            return None
    except (ValueError, AttributeError):
        return None
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "getAccountInfo",
        "params": [mint, {"encoding": "base64", "commitment": "confirmed"}],
    }
    try:
        resp = (session or requests).post(rpc_url, json=payload,
                                          timeout=RPC_TIMEOUT)
        resp.raise_for_status()
        value = (resp.json().get("result") or {}).get("value")
        if not value:
            return None
        raw = base64.b64decode(value["data"][0])
        return parse_mint_account(raw)
    except Exception:
        return None  # graceful: unverified, never a crash


def cross_check(mint, coingecko_security, rpc_url=DEFAULT_RPC_URL, session=None):
    """Compare CoinGecko's authority flags with the chain itself.

    Returns {"status": "agree"|"disagree"|"unverified", "detail": str,
             "onchain": dict|None}.
    """
    onchain = fetch_mint_authorities(mint, rpc_url=rpc_url, session=session)
    if onchain is None:
        return {"status": "unverified",
                "detail": "Solana RPC unreachable or mint not found — "
                          "authority flags taken from CoinGecko only",
                "onchain": None}
    disagreements = []
    for field in ("mint_authority", "freeze_authority"):
        cg = coingecko_security.get(field)
        oc = onchain.get(field)
        if bool(cg) != bool(oc):
            disagreements.append(
                f"{field}: CoinGecko says "
                f"{'revoked' if not cg else 'live'}, chain says "
                f"{'revoked' if not oc else 'live'}")
    if disagreements:
        return {"status": "disagree",
                "detail": "; ".join(disagreements) +
                          " — trust the chain, treat with caution",
                "onchain": onchain}
    return {"status": "agree",
            "detail": "on-chain mint account confirms CoinGecko's "
                      "authority flags",
            "onchain": onchain}
