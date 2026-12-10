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
from scout import DEFAULT_RULES, screen_pools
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
    ap.add_argument("--limit", type=int, default=50,
                    help="how many newest pools to screen (default 50)")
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
        source_note = (f"CoinGecko onchain API, newest Solana pools "
                       f"(auth: {client.auth_mode}), fetched "
                       f"{now:%Y-%m-%d %H:%M UTC}.")

    pools = client.new_pools(limit=args.limit)
    screened = []
    security_cache = {}
    for pool in pools:
        mint = pool.get("base_mint") or ""
        if mint and mint not in security_cache:
            try:
                security_cache[mint] = client.token_security(mint)
            except CoinGeckoError:
                # One token's lookup failing must not kill the run; the
                # scout rejects unknown concentration as unverified.
                security_cache[mint] = {
                    "mint": mint, "mint_authority": None,
                    "freeze_authority": None, "top10_holder_pct": None,
                    "holder_count": None}
        security = security_cache.get(mint) or {
            "mint": "", "mint_authority": None, "freeze_authority": None,
            "top10_holder_pct": None, "holder_count": None}
        screened.append((pool, security))

    rules = {
        **DEFAULT_RULES,
        "min_liquidity_usd": args.min_liquidity,
        "max_age_hours": args.max_age_hours,
        "max_top10_holder_pct": args.max_top10_pct,
    }
    passed, rejected = screen_pools(screened, rules, now)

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
                               cross_checks=cross_checks)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"brief-{now:%Y-%m-%d}.md"
    out_path.write_text(markdown, encoding="utf-8")

    print(render_text(passed, rejected, generated_at=now,
                      source_note=source_note))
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
