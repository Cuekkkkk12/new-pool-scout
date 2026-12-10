#!/usr/bin/env python3
"""Self-tests for the New-pool scout. Run: python3 test_scout.py

Covers the rule engine's edge cases on fixtures, the SPL mint-account
parser, base58 round-trips, and mock-pipeline determinism. No network.
"""

from __future__ import annotations

import sys
from datetime import timedelta

from coingecko import MOCK_NOW, CoinGecko, MockCoinGecko, _authority
from scout import (DEFAULT_RULES, funnel_counts, rejection_summary,
                   screen_pool, screen_pools)
from solana import b58decode, b58encode, parse_mint_account

FAILURES = []


def check(name, condition, detail=""):
    status = "ok  " if condition else "FAIL"
    print(f"{status} {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def base_pool(**over):
    pool = {
        "pool_address": "P" * 40, "name": "TEST / SOL", "dex": "Raydium",
        "base_symbol": "TEST", "base_name": "Test", "base_mint": "M" * 40,
        "created_at": MOCK_NOW - timedelta(hours=10),
        "liquidity_usd": 100_000.0, "volume_24h_usd": 150_000.0,
        "price_usd": 0.01, "price_change_24h_pct": 5.0,
        "buys_24h": 500, "sells_24h": 450,
        "buyers_24h": 300, "sellers_24h": 280,
    }
    pool.update(over)
    return pool


def base_security(**over):
    sec = {"mint": "M" * 40, "symbol": "TEST", "mint_authority": None,
           "freeze_authority": None, "top10_holder_pct": 20.0,
           "holder_count": 1000}
    sec.update(over)
    return sec


def verdict(pool=None, security=None, rules=None):
    return screen_pool(pool or base_pool(), security or base_security(),
                       rules or DEFAULT_RULES, MOCK_NOW)


def main():
    # --- happy path -------------------------------------------------------
    v = verdict()
    check("clean pool passes", v.passed and not v.reasons, str(v.reasons))
    check("thesis mentions numbers", "$100,000" in v.thesis(), v.thesis())

    # --- each rule can reject on its own ----------------------------------
    cases = [
        ("mint authority live rejects",
         verdict(security=base_security(mint_authority="A" * 40)), "mint authority"),
        ("freeze authority live rejects",
         verdict(security=base_security(freeze_authority="A" * 40)), "freeze authority"),
        ("thin liquidity rejects",
         verdict(pool=base_pool(liquidity_usd=1_000)), "thin liquidity"),
        ("holder concentration rejects",
         verdict(security=base_security(top10_holder_pct=80.0)), "holder concentration"),
        ("unknown holder data rejects as unverified",
         verdict(security=base_security(top10_holder_pct=None)), "unverified"),
        ("too old rejects",
         verdict(pool=base_pool(created_at=MOCK_NOW - timedelta(hours=72))),
         "not new anymore"),
        ("too new rejects",
         verdict(pool=base_pool(created_at=MOCK_NOW - timedelta(minutes=20))),
         "too new"),
        ("dead pool rejects",
         verdict(pool=base_pool(volume_24h_usd=1_000)), "dead pool"),
        ("wash volume rejects",
         verdict(pool=base_pool(volume_24h_usd=5_000_000)), "suspicious volume"),
        ("few trades rejects",
         verdict(pool=base_pool(buys_24h=10, sells_24h=5)), "too few trades"),
        ("few traders rejects",
         verdict(pool=base_pool(buyers_24h=5, sellers_24h=4)),
         "too few distinct traders"),
        ("unknown creation time rejects",
         verdict(pool=base_pool(created_at=None)), "creation time unknown"),
    ]
    for name, v, needle in cases:
        check(name, not v.passed and any(needle in r for r in v.reasons),
              str(v.reasons))

    # --- boundaries are inclusive where they should be ---------------------
    v = verdict(pool=base_pool(liquidity_usd=DEFAULT_RULES["min_liquidity_usd"]))
    check("liquidity exactly at minimum passes", v.passed, str(v.reasons))
    v = verdict(security=base_security(
        top10_holder_pct=DEFAULT_RULES["max_top10_holder_pct"]))
    check("top-10 exactly at cap passes", v.passed, str(v.reasons))
    v = verdict(pool=base_pool(
        created_at=MOCK_NOW - timedelta(hours=DEFAULT_RULES["max_age_hours"])))
    check("age exactly at window edge passes", v.passed, str(v.reasons))

    # --- rule overrides work ----------------------------------------------
    strict = {**DEFAULT_RULES, "min_liquidity_usd": 500_000}
    check("stricter liquidity rule rejects",
          not verdict(rules=strict).passed)

    # --- multiple failures accumulate, summary counts categories ----------
    bad = verdict(pool=base_pool(liquidity_usd=100, volume_24h_usd=10),
                  security=base_security(mint_authority="A" * 40,
                                         top10_holder_pct=90.0))
    check("multiple reasons accumulate", len(bad.reasons) >= 3, str(bad.reasons))
    summary = rejection_summary([bad])
    check("summary counts categories",
          summary.get("mint authority live") == 1
          and summary.get("thin liquidity") == 1, str(summary))

    # --- mock pipeline: deterministic, expected split ----------------------
    client = MockCoinGecko()
    pools = client.new_pools()
    pairs = [(p, client.token_security(p["base_mint"])) for p in pools]
    passed, rejected = screen_pools(pairs, DEFAULT_RULES, MOCK_NOW)
    check("mock fixtures: 9 pools screened", len(pools) == 9, str(len(pools)))
    check("mock fixtures: 3 pass", len(passed) == 3,
          str([v.symbol for v in passed]))
    check("mock fixtures: 6 rejected", len(rejected) == 6)
    check("passing sorted by liquidity desc",
          [v.symbol for v in passed] == ["TIDE", "KELP", "MIST"],
          str([v.symbol for v in passed]))
    passed2, _ = screen_pools(pairs, DEFAULT_RULES, MOCK_NOW)
    check("mock pipeline deterministic",
          [v.thesis() for v in passed] == [v.thesis() for v in passed2])

    # --- SPL mint account parsing ------------------------------------------
    def mint_bytes(mint_auth=None, freeze_auth=None, supply=1_000_000, decimals=6):
        data = bytearray(82)
        if mint_auth:
            data[0:4] = (1).to_bytes(4, "little")
            data[4:36] = mint_auth
        data[36:44] = supply.to_bytes(8, "little")
        data[44] = decimals
        data[45] = 1
        if freeze_auth:
            data[46:50] = (1).to_bytes(4, "little")
            data[50:82] = freeze_auth
        return bytes(data)

    parsed = parse_mint_account(mint_bytes())
    check("revoked authorities parse as None",
          parsed["mint_authority"] is None
          and parsed["freeze_authority"] is None, str(parsed))
    check("supply/decimals parse",
          parsed["supply"] == 1_000_000 and parsed["decimals"] == 6)
    key = bytes(range(32))
    parsed = parse_mint_account(mint_bytes(mint_auth=key, freeze_auth=key))
    check("live authorities parse to base58",
          parsed["mint_authority"] == b58encode(key)
          and parsed["freeze_authority"] == b58encode(key), str(parsed))
    try:
        parse_mint_account(b"\x00" * 10)
        check("short mint account raises", False)
    except ValueError:
        check("short mint account raises", True)

    # --- base58 -------------------------------------------------------------
    for raw in (b"", b"\x00", b"\x00\x00abc", bytes(range(32)), b"\xff" * 32):
        check(f"base58 roundtrip len={len(raw)}",
              b58decode(b58encode(raw)) == raw)
    # Known vector: 32 zero bytes is the System Program address.
    check("base58 zero address vector",
          b58encode(b"\x00" * 32) == "11111111111111111111111111111111")
    try:
        b58decode("0OIl")  # characters excluded from the alphabet
        check("base58 rejects invalid chars", False)
    except ValueError:
        check("base58 rejects invalid chars", True)

    # --- live payload mapping (shapes verified vs Analyst API) -------------
    check("authority 'no' means revoked", _authority("no") is None)
    check("authority 'yes' means live", _authority("yes") == "live")
    check("authority None means revoked", _authority(None) is None)
    check("authority address passes through",
          _authority("AbC123") == "AbC123")

    class StubCoinGecko(CoinGecko):
        def __init__(self, payloads):
            self.payloads = payloads

        def _get(self, path, params=None):
            for suffix, payload in self.payloads.items():
                if path.endswith(suffix):
                    return payload
            raise AssertionError(f"unexpected path {path}")

    fresh = StubCoinGecko({
        "/info": {"data": {"attributes": {
            "symbol": "NEW", "mint_authority": "no",
            "freeze_authority": "yes",
            "holders": {"count": 1234, "distribution_percentage": None}}}},
        "/top_holders": {"data": []}})
    sec = fresh.token_security("M" * 40)
    check("fresh token: authorities mapped",
          sec["mint_authority"] is None and sec["freeze_authority"] == "live",
          str(sec))
    check("fresh token: holder count kept without distribution",
          sec["holder_count"] == 1234 and sec["top10_holder_pct"] is None,
          str(sec))

    mature = StubCoinGecko({"/info": {"data": {"attributes": {
        "symbol": "OLD", "mint_authority": "yes", "freeze_authority": "yes",
        "holders": {"count": 9641880, "distribution_percentage": {
            "top_10": "42.9194", "11_20": "4.8577"}}}}}})
    sec = mature.token_security("M" * 40)
    check("mature token: top_10 string parsed",
          sec["top10_holder_pct"] == 42.9194
          and sec["holder_count"] == 9641880, str(sec))

    # --- megafilter discovery mapping --------------------------------------
    calls = []

    class MegaStub(CoinGecko):
        def __init__(self):
            pass

        def _get(self, path, params=None):
            calls.append((path, params))
            return {"data": [{
                "id": "solana_POOL1", "type": "pool",
                "attributes": {
                    "address": "POOL1", "name": "ABC / SOL",
                    "pool_created_at": "2026-12-10T12:00:00Z",
                    "reserve_in_usd": "123456.7",
                    "volume_usd": {"h24": "50000"},
                    "base_token_price_usd": "0.01",
                    "price_change_percentage": {"h24": "3.5"},
                    "transactions": {"h24": {"buys": 200, "sells": 180,
                                             "buyers": 150, "sellers": 140}}},
                "relationships": {
                    "base_token": {"data": {"id": "solana_MINT1"}},
                    "dex": {"data": {"id": "raydium"}}}}],
                "included": [
                    {"id": "solana_MINT1", "type": "token", "attributes": {
                        "address": "MINT1", "name": "Abc", "symbol": "ABC"}},
                    {"id": "raydium", "type": "dex", "attributes": {
                        "name": "Raydium"}}]}

    mega_pools = MegaStub().megafilter_pools(limit=60)
    check("megafilter path is cross-network",
          calls[0][0] == "/onchain/pools/megafilter", str(calls))
    params = calls[0][1]
    check("megafilter filters mirror the rules",
          params["networks"] == "solana"
          and params["pool_created_hour_min"] == 1
          and params["pool_created_hour_max"] == 48
          and params["reserve_in_usd_min"] == 25000
          and params["reserve_in_usd_max"] == 5000000
          and params["h24_volume_usd_min"] == 7500
          and params["sort"] == "reserve_in_usd_desc", str(params))
    check("megafilter pool normalized like new_pools",
          len(mega_pools) == 1
          and mega_pools[0]["base_mint"] == "MINT1"
          and mega_pools[0]["dex"] == "Raydium"
          and mega_pools[0]["liquidity_usd"] == 123456.7
          and mega_pools[0]["buyers_24h"] == 150, str(mega_pools))
    check("mock megafilter returns fixtures",
          len(MockCoinGecko().megafilter_pools(limit=60)) == 9)

    # --- pool-level prefilter (security not fetched yet) --------------------
    check("prefilter: clean pool survives without security",
          screen_pool(base_pool(), None, DEFAULT_RULES, MOCK_NOW).passed)
    check("prefilter: thin pool rejected without security",
          not screen_pool(base_pool(liquidity_usd=100), None,
                          DEFAULT_RULES, MOCK_NOW).passed)

    # --- funnel counts -------------------------------------------------------
    funnel = funnel_counts(passed + rejected, DEFAULT_RULES, MOCK_NOW,
                           discovered=11)
    funnel_map = dict(funnel)
    check("funnel starts at discovery",
          funnel[0] == ("pools discovered (megafilter)", 11), str(funnel))
    check("funnel unique tokens = screened",
          funnel_map["unique tokens screened"] == 9, str(funnel))
    check("funnel is non-increasing",
          all(a >= b for (_, a), (_, b) in zip(funnel, funnel[1:])),
          str(funnel))
    check("funnel ends at pass count",
          funnel[-1] == ("passed every rule", 3), str(funnel))
    check("funnel age stage drops the 96h pool",
          funnel_map["age 1–48h"] == 8, str(funnel))

    print()
    if FAILURES:
        print(f"{len(FAILURES)} test(s) FAILED: {', '.join(FAILURES)}")
        return 1
    print("All tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
