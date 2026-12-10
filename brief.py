"""Daily brief renderer: Markdown for files, plain text for terminals/chat.

The brief is the product. It must let a reader act in 60 seconds and audit
in 5 minutes: every passing pool gets a one-line thesis with the numbers in
it, every rejection reason is counted, and the data sources + rule set are
stated so the whole thing is reproducible.
"""

from __future__ import annotations

from scout import rejection_summary


def _duplicate_symbols(passed):
    """Symbols shared by >1 passing mint — impersonation/copycat risk."""
    seen, dupes = set(), []
    for v in passed:
        symbol = v.pool.get("base_symbol") or "?"
        if symbol in seen and symbol not in dupes:
            dupes.append(symbol)
        seen.add(symbol)
    return dupes


def _money(value):
    if value >= 1_000_000:
        return f"${value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"${value / 1_000:.1f}k"
    return f"${value:,.0f}"


def render_markdown(passed, rejected, *, generated_at, source_note,
                    rules, cross_checks=None, funnel=None):
    """Full Markdown brief. cross_checks: {mint: solana.cross_check result}."""
    cross_checks = cross_checks or {}
    total = len(passed) + len(rejected)
    lines = [
        f"# New-pool scout brief — {generated_at:%Y-%m-%d %H:%M UTC}",
        "",
        f"Screened **{total}** newly created Solana pools. "
        f"**{len(passed)} passed** every safety rule; "
        f"**{len(rejected)} rejected**.",
        "",
        "## Passing pools",
        "",
    ]
    if not passed:
        lines += ["_No pool passed every rule in this window. "
                  "That is a result, not an error — most new pools should "
                  "not be touched._", ""]
    for rank, v in enumerate(passed, 1):
        p = v.pool
        lines.append(f"### {rank}. {p['name']} ({p['dex']})")
        lines.append("")
        lines.append(f"**Thesis:** {v.thesis()}")
        lines.append("")
        lines.append(
            f"- Liquidity {_money(p['liquidity_usd'])} · "
            f"24h volume {_money(p['volume_24h_usd'])} "
            f"({v.volume_ratio:.1f}x liquidity) · "
            f"age {v.age_hours:.0f}h · "
            f"price change 24h {p['price_change_24h_pct']:+.1f}%")
        lines.append(
            f"- Trades 24h: {p['buys_24h']:,} buys / {p['sells_24h']:,} sells "
            f"from {p['buyers_24h'] + p['sellers_24h']:,} distinct traders")
        lines.append(
            f"- Authorities: mint revoked, freeze revoked · "
            f"top-10 holders {v.security['top10_holder_pct']:.1f}% of supply")
        check = cross_checks.get(p["base_mint"])
        if check:
            lines.append(
                f"- On-chain cross-check (Solana RPC): **{check['status']}** "
                f"— {check['detail']}")
        lines.append(f"- Pool `{p['pool_address']}` · "
                     f"mint `{p['base_mint']}`")
        lines.append("")
    dupes = _duplicate_symbols(passed)
    if dupes:
        lines += [f"> ⚠ Symbol(s) {', '.join(dupes)} appear on multiple "
                  "distinct mints above. Same symbol ≠ same token — "
                  "verify the mint address before trusting any of them.",
                  ""]

    if funnel:
        lines += ["## Screening funnel", "",
                  "How many pools survived each stage, in order. "
                  "Token-security stages only include pools that passed "
                  "the pool-level rules — the rest never cost a "
                  "token-info API call.", "",
                  "| Stage | Pools left |", "|---|---:|"]
        lines += [f"| {stage} | {n} |" for stage, n in funnel]
        lines.append("")

    lines += ["## Rejected, by reason", ""]
    summary = rejection_summary(rejected)
    if summary:
        lines += ["| Reason | Pools |", "|---|---:|"]
        lines += [f"| {cat} | {n} |" for cat, n in summary.items()]
        lines.append("")
        lines.append("_A pool can appear under several reasons._")
        lines.append("")
    else:
        lines += ["_Nothing rejected._", ""]

    lines += [
        "## Rules applied",
        "",
        f"- Age {rules['min_age_hours']:.0f}–{rules['max_age_hours']:.0f}h · "
        f"liquidity ≥ {_money(rules['min_liquidity_usd'])} · "
        f"mint + freeze authority revoked · "
        f"top-10 holders ≤ {rules['max_top10_holder_pct']:.0f}% · "
        f"volume/liquidity {rules['min_volume_ratio']:.1f}–"
        f"{rules['max_volume_ratio']:.0f}x · "
        f"≥{rules['min_tx_24h']} trades and "
        f"≥{rules['min_unique_traders_24h']} distinct traders in 24h",
        "",
        "## Sources",
        "",
        f"- {source_note}",
        "- Authorities cross-checked against Solana mainnet RPC "
        "(`getAccountInfo` on the mint account) where shown.",
        "",
        "_Screening output, not financial advice. Passing every rule means "
        "\"no obvious rug mechanics\", not \"good investment\"._",
        "",
    ]
    return "\n".join(lines)


def render_text(passed, rejected, *, generated_at, source_note, funnel=None):
    """Compact plain-text brief for terminal / chat delivery."""
    total = len(passed) + len(rejected)
    lines = [
        f"NEW-POOL SCOUT — {generated_at:%Y-%m-%d %H:%M UTC}",
        f"Screened {total} new Solana pools: {len(passed)} passed, "
        f"{len(rejected)} rejected.",
        "",
    ]
    for rank, v in enumerate(passed, 1):
        lines.append(f"{rank}. {v.thesis()}")
    if not passed:
        lines.append("No pool passed every rule in this window.")
    if funnel:
        lines.append("")
        lines.append("Funnel: " + " → ".join(
            f"{stage} {n}" for stage, n in funnel))
    summary = rejection_summary(rejected)
    if summary:
        lines.append("")
        lines.append("Rejected by reason: " + ", ".join(
            f"{cat} x{n}" for cat, n in summary.items()))
    lines.append("")
    lines.append(f"Source: {source_note}")
    return "\n".join(lines)
