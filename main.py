#!/usr/bin/env python3
"""New-pool scout — CLI entry point.

    python3 main.py --mock     full pipeline on fixture data (no key needed)
    python3 main.py            live run (needs COINGECKO_API_KEY)

The agent screens newly created Solana liquidity pools with CoinGecko
onchain data, applies transparent safety rules, cross-checks passing
tokens' authorities directly on Solana, and writes a daily brief to
output/brief-YYYY-MM-DD.md (also printed to stdout).
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from brief import render_markdown, render_text
from coingecko import (CoinGecko, CoinGeckoError, ConnectorCoinGecko,
                       MockCoinGecko)
from scout import DEFAULT_RULES, funnel_counts, screen_pool, screen_pools
from solana import DEFAULT_RPC_URL, cross_check


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="Screen new Solana pools with CoinGecko data and "
                    "produce a daily brief.")
    ap.add_argument("--mock", action="store_true",
                    help="run on built-in fixture data (no API key, "
                         "no network, deterministic)")
    ap.add_argument("--via-connector", action="store_true",
                    help="live run through the Muse custom.coingecko "
                         "connector helper (key in Secure Vault) instead "
                         "of the COINGECKO_API_KEY env var")
    ap.add_argument("--limit", type=int, default=60,
                    help="how many discovered pools to screen "
                         "(default 60 = 3 megafilter pages)")
    ap.add_argument("--max-token-lookups", type=int, default=40,
                    help="cap on token-info API calls per run; only "
                         "pools passing the pool-level rules get one "
                         "(default 40)")
    ap.add_argument("--out-dir", default="output",
                    help="directory for the Markdown brief (default output/)")
    ap.add_argument("--no-cross-check", action="store_true",
                    help="skip the on-chain Solana authority cross-check")
    ap.add_argument("--rpc-url",
                    default=os.environ.get("SOLANA_RPC_URL", DEFAULT_RPC_URL),
                    help="Solana RPC endpoint for the cross-check")
    # Rule overrides
    ap.add_argument("--min-liquidity", type=float,
                    default=DEFAULT_RULES["min_liquidity_usd"],
                    help="minimum pool liquidity in USD")
    ap.add_argument("--max-age-hours", type=float,
                    default=DEFAULT_RULES["max_age_hours"],
                    help="only consider pools younger than this")
    ap.add_argument("--max-top10-pct", type=float,
                    default=DEFAULT_RULES["max_top10_holder_pct"],
                    help="cap on top-10 holder share of supply (%%)")
    return ap.parse_args(argv)


def run(args):
    if args.mock:
        client = MockCoinGecko()
        now = MockCoinGecko.now
        source_note = ("CoinGecko onchain API shape, served from built-in "
                       "mock fixtures (--mock; deterministic, no key). "
                       "Live mode reads the same fields from the real API.")
    else:
        client = ConnectorCoinGecko() if args.via_connector else CoinGecko()
        now = datetime.now(timezone.utc)
        source_note = None  # set once discovery route is known

    rules = {
        **DEFAULT_RULES,
        "min_liquidity_usd": args.min_liquidity,
        "max_age_hours": args.max_age_hours,
        "max_top10_holder_pct": args.max_top10_pct,
    }

    if args.mock:
        discovered = client.megafilter_pools(limit=args.limit)
    else:
        try:
            discovered = client.megafilter_pools(
                limit=args.limit,
                min_age_hours=rules["min_age_hours"],
                max_age_hours=rules["max_age_hours"],
                min_liquidity_usd=rules["min_liquidity_usd"],
                min_volume_24h_usd=(rules["min_volume_ratio"]
                                    * rules["min_liquidity_usd"]))
            source_note = (
                f"CoinGecko onchain megafilter (/onchain/pools/megafilter, "
                f"networks=solana, age {rules['min_age_hours']:.0f}–"
                f"{rules['max_age_hours']:.0f}h, reserve "
                f"${rules['min_liquidity_usd']:,.0f}–$5,000,000, sorted by "
                f"reserve; auth: {client.auth_mode}), fetched "
                f"{now:%Y-%m-%d %H:%M UTC}. Token security from "
                f"/onchain/networks/solana/tokens/{{address}}/info.")
        except CoinGeckoError as exc:
            # Megafilter is Analyst-plan-and-above. On a Demo key, fall
            # back to paging the newest pools and say so in the brief.
            print(f"warning: megafilter unavailable ({exc}); falling "
                  "back to newest-pools discovery", file=sys.stderr)
            discovered = client.new_pools(limit=args.limit)
            source_note = (
                f"CoinGecko onchain API, newest Solana pools "
                f"(megafilter unavailable, fallback discovery; auth: "
                f"{client.auth_mode}), fetched {now:%Y-%m-%d %H:%M UTC}.")

    # One pool per token: the same mint often has several pools; keep
    # the first (deepest reserve, given the discovery sort).
    pools, seen_mints = [], set()
    for pool in discovered:
        mint = pool.get("base_mint") or pool.get("pool_address")
        if mint in seen_mints:
            continue
        seen_mints.add(mint)
        pools.append(pool)

    # Pool-level prefilter decides which pools earn a token-info call.
    # Mock mode fetches fixture security for every pool (no API cost,
    # and the mock brief stays byte-identical).
    screened = []
    security_cache = {}
    lookups = 0
    for pool in pools:
        mint = pool.get("base_mint") or ""
        survivor = screen_pool(pool, None, rules, now).passed
        if not (args.mock or survivor):
            screened.append((pool, None))
            continue
        if mint and mint not in security_cache:
            if lookups >= args.max_token_lookups and not args.mock:
                # Budget exhausted: unknown concentration rejects as
                # unverified rather than passing unchecked.
                security_cache[mint] = {
                    "mint": mint, "mint_authority": None,
                    "freeze_authority": None, "top10_holder_pct": None,
                    "holder_count": None}
            else:
                lookups += 1
                try:
                    security_cache[mint] = client.token_security(mint)
                except CoinGeckoError:
                    # One token's lookup failing must not kill the run;
                    # unknown concentration rejects as unverified.
                    security_cache[mint] = {
                        "mint": mint, "mint_authority": None,
                        "freeze_authority": None, "top10_holder_pct": None,
                        "holder_count": None}
        security = security_cache.get(mint) or {
            "mint": "", "mint_authority": None, "freeze_authority": None,
            "top10_holder_pct": None, "holder_count": None}
        screened.append((pool, security))

    passed, rejected = screen_pools(screened, rules, now)
    funnel = None if args.mock else funnel_counts(
        passed + rejected, rules, now, discovered=len(discovered))

    cross_checks = {}
    if not args.no_cross_check and not args.mock:
        for verdict in passed:
            mint = verdict.pool["base_mint"]
            cross_checks[mint] = cross_check(mint, verdict.security,
                                             rpc_url=args.rpc_url)
    elif args.mock:
        # Fixture mints are fictional; show the mechanism honestly as
        # unverified instead of pretending a chain check happened.
        for verdict in passed:
            cross_checks[verdict.pool["base_mint"]] = {
                "status": "unverified",
                "detail": "mock mode — fixture mint, no chain to check; "
                          "live mode verifies via Solana RPC",
                "onchain": None,
            }

    markdown = render_markdown(passed, rejected, generated_at=now,
                               source_note=source_note, rules=rules,
                               cross_checks=cross_checks, funnel=funnel)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"brief-{now:%Y-%m-%d}.md"
    out_path.write_text(markdown, encoding="utf-8")

    print(render_text(passed, rejected, generated_at=now,
                      source_note=source_note, funnel=funnel))
    print(f"\nMarkdown brief written to {out_path}")
    return 0


def main(argv=None):
    args = parse_args(argv)
    try:
        return run(args)
    except CoinGeckoError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
