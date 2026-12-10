"""Screening rules engine for the New-pool scout.

Every rule is transparent and every verdict carries its reasons, with the
actual numbers from the data next to the threshold they were compared
against. Nothing here is a black box: a reader can re-derive every PASS /
REJECT from the brief alone.

Rules (defaults in DEFAULT_RULES, overridable via CLI flags):
  age window        pool must be between min_age_hours and max_age_hours old
                    (too new = no track record; too old = not "new" anymore)
  liquidity         reserve_in_usd >= min_liquidity_usd
  mint authority    must be revoked (None) — otherwise supply can inflate
  freeze authority  must be revoked (None) — otherwise wallets can be frozen
  holder cap        top-10 holders together <= max_top10_holder_pct of supply
  volume ratio      volume_24h / liquidity within [min, max]: too low means
                    nobody trades it; absurdly high with few wallets smells
                    like wash trading
  tx sanity         at least min_tx_24h trades and min_unique_traders_24h
                    distinct buyers+sellers in 24h

Unknown data is never silently treated as safe: if holder concentration is
missing, the pool is REJECTED as unverified (reason says so), because a
scout that waves through what it cannot check is worse than no scout.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_RULES = {
    "min_age_hours": 1.0,
    "max_age_hours": 48.0,
    "min_liquidity_usd": 25_000.0,
    "require_mint_revoked": True,
    "require_freeze_revoked": True,
    "max_top10_holder_pct": 40.0,
    "min_volume_ratio": 0.3,    # 24h volume / liquidity
    "max_volume_ratio": 12.0,
    "min_tx_24h": 100,
    "min_unique_traders_24h": 50,
}


@dataclass
class Verdict:
    pool: dict
    security: dict
    passed: bool
    reasons: list = field(default_factory=list)    # why it failed (empty if pass)
    highlights: list = field(default_factory=list)  # why it looks good (pass only)
    age_hours: float = 0.0
    volume_ratio: float = 0.0

    @property
    def symbol(self):
        return self.pool.get("base_symbol") or "?"

    def thesis(self):
        """One-line thesis for a passing pool, numbers included."""
        p = self.pool
        return (
            f"{p['name']} on {p['dex']}: ${p['liquidity_usd']:,.0f} liquidity, "
            f"${p['volume_24h_usd']:,.0f} 24h volume "
            f"({self.volume_ratio:.1f}x liquidity), {self.age_hours:.0f}h old, "
            f"mint+freeze revoked, top-10 holders "
            f"{self.security.get('top10_holder_pct'):.1f}% of supply."
        )


def screen_pool(pool, security, rules, now):
    """Apply every rule to one pool. Returns a Verdict.

    ``security=None`` means token security has not been fetched yet:
    only the pool-level rules (age, liquidity, volume ratio, trades)
    are applied. That is the prefilter that decides which pools are
    worth a token-info API call. A pool screened this way can only be
    *rejected* for good; "passing" the prefilter is not a PASS — the
    caller must fetch security and re-screen before reporting.
    """
    r = {**DEFAULT_RULES, **(rules or {})}
    reasons = []

    created = pool.get("created_at")
    age_hours = ((now - created).total_seconds() / 3600.0) if created else -1.0
    if created is None:
        reasons.append("pool creation time unknown — cannot verify age")
    elif age_hours < r["min_age_hours"]:
        reasons.append(
            f"too new: {age_hours:.1f}h old (minimum {r['min_age_hours']:.0f}h "
            "of trading history required)")
    elif age_hours > r["max_age_hours"]:
        reasons.append(
            f"not new anymore: {age_hours:.0f}h old "
            f"(window is {r['max_age_hours']:.0f}h)")

    liq = pool.get("liquidity_usd") or 0.0
    if liq < r["min_liquidity_usd"]:
        reasons.append(
            f"thin liquidity: ${liq:,.0f} "
            f"(minimum ${r['min_liquidity_usd']:,.0f})")

    if security is not None and r["require_mint_revoked"] \
            and security.get("mint_authority"):
        who = security["mint_authority"]
        detail = "" if who == "live" else f" ({who[:8]}…)"
        reasons.append(
            f"mint authority still live{detail} — supply can be inflated")
    if security is not None and r["require_freeze_revoked"] \
            and security.get("freeze_authority"):
        who = security["freeze_authority"]
        detail = "" if who == "live" else f" ({who[:8]}…)"
        reasons.append(
            f"freeze authority still live{detail} — holder wallets can be frozen")

    top10 = security.get("top10_holder_pct") if security else None
    if security is not None and top10 is None:
        reasons.append("holder concentration unverified — top-10 share unknown")
    elif top10 is not None and top10 > r["max_top10_holder_pct"]:
        reasons.append(
            f"holder concentration too high: top 10 hold {top10:.1f}% of supply "
            f"(cap {r['max_top10_holder_pct']:.0f}%)")

    volume = pool.get("volume_24h_usd") or 0.0
    ratio = (volume / liq) if liq > 0 else 0.0
    if liq > 0 and ratio < r["min_volume_ratio"]:
        reasons.append(
            f"dead pool: 24h volume is only {ratio:.2f}x liquidity "
            f"(minimum {r['min_volume_ratio']:.1f}x)")
    if ratio > r["max_volume_ratio"]:
        reasons.append(
            f"suspicious volume: 24h volume is {ratio:.1f}x liquidity "
            f"(cap {r['max_volume_ratio']:.0f}x — wash-trading smell)")

    tx = (pool.get("buys_24h") or 0) + (pool.get("sells_24h") or 0)
    traders = (pool.get("buyers_24h") or 0) + (pool.get("sellers_24h") or 0)
    if tx < r["min_tx_24h"]:
        reasons.append(
            f"too few trades: {tx} in 24h (minimum {r['min_tx_24h']})")
    if traders < r["min_unique_traders_24h"]:
        reasons.append(
            f"too few distinct traders: {traders} buyers+sellers in 24h "
            f"(minimum {r['min_unique_traders_24h']})")

    verdict = Verdict(pool=pool, security=security, passed=not reasons,
                      reasons=reasons, age_hours=max(age_hours, 0.0),
                      volume_ratio=ratio)
    if verdict.passed and security is not None:
        verdict.highlights = [
            f"liquidity ${liq:,.0f}, volume {ratio:.1f}x liquidity",
            f"{tx:,} trades from {traders:,} distinct traders in 24h",
            "mint and freeze authority both revoked",
            f"top-10 holders {top10:.1f}% of supply",
        ]
    return verdict


def screen_pools(pools_with_security, rules, now):
    """Screen [(pool, security), ...]; return (passed, rejected), best first."""
    verdicts = [screen_pool(p, s, rules, now) for p, s in pools_with_security]
    passed = sorted((v for v in verdicts if v.passed),
                    key=lambda v: v.pool["liquidity_usd"], reverse=True)
    rejected = [v for v in verdicts if not v.passed]
    return passed, rejected


# Reason categories for the brief's "rejected by reason" summary. Order is
# display order; a pool can count in several categories.
REASON_CATEGORIES = [
    ("mint authority live", "mint authority"),
    ("freeze authority live", "freeze authority"),
    ("thin liquidity", "thin liquidity"),
    ("holder data unverified", "holder concentration unverified"),
    ("holder concentration", "holder concentration"),
    ("suspicious volume (wash smell)", "suspicious volume"),
    ("dead pool (low volume)", "dead pool"),
    ("too new / too old", "too new"),
    ("too new / too old", "not new anymore"),
    ("too few trades/traders", "too few"),
    ("age unverified", "creation time unknown"),
]


def rejection_summary(rejected):
    """Count rejected pools per reason category: {category: count}."""
    counts = {}
    for verdict in rejected:
        seen = set()
        for reason in verdict.reasons:
            for category, needle in REASON_CATEGORIES:
                if needle in reason:
                    # First matching category wins: "holder concentration
                    # unverified" must not also count as concentration.
                    if category not in seen:
                        counts[category] = counts.get(category, 0) + 1
                        seen.add(category)
                    break
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def funnel_counts(verdicts, rules, now, discovered=None):
    """Sequential funnel: how many pools survive each rule stage.

    Returns [(stage, surviving_count), ...] in rule order. Stages are
    cumulative — a pool counted at a stage passed every stage above it.
    Token-security stages only count pools whose security was fetched
    (pools killed by pool-level rules never cost a token-info call).
    ``discovered`` optionally prepends the raw discovery count before
    de-duplication by token mint.
    """
    r = {**DEFAULT_RULES, **(rules or {})}

    def age_ok(v):
        created = v.pool.get("created_at")
        if created is None:
            return False
        age = (now - created).total_seconds() / 3600.0
        return r["min_age_hours"] <= age <= r["max_age_hours"]

    def liq_ok(v):
        return (v.pool.get("liquidity_usd") or 0.0) >= r["min_liquidity_usd"]

    def volume_ok(v):
        return r["min_volume_ratio"] <= v.volume_ratio <= r["max_volume_ratio"]

    def activity_ok(v):
        p = v.pool
        tx = (p.get("buys_24h") or 0) + (p.get("sells_24h") or 0)
        traders = (p.get("buyers_24h") or 0) + (p.get("sellers_24h") or 0)
        return tx >= r["min_tx_24h"] and traders >= r["min_unique_traders_24h"]

    def authorities_ok(v):
        s = v.security
        return (s is not None
                and not (r["require_mint_revoked"] and s.get("mint_authority"))
                and not (r["require_freeze_revoked"]
                         and s.get("freeze_authority")))

    def holders_ok(v):
        s = v.security
        top10 = s.get("top10_holder_pct") if s else None
        return top10 is not None and top10 <= r["max_top10_holder_pct"]

    stages = [
        (f"age {r['min_age_hours']:.0f}–{r['max_age_hours']:.0f}h", age_ok),
        (f"liquidity ≥ ${r['min_liquidity_usd']:,.0f}", liq_ok),
        (f"volume/liquidity {r['min_volume_ratio']:.1f}–"
         f"{r['max_volume_ratio']:.0f}x", volume_ok),
        (f"≥{r['min_tx_24h']} trades, "
         f"≥{r['min_unique_traders_24h']} traders", activity_ok),
        ("mint + freeze authority revoked", authorities_ok),
        (f"top-10 holders known and ≤ {r['max_top10_holder_pct']:.0f}%",
         holders_ok),
    ]
    funnel = []
    if discovered is not None:
        funnel.append(("pools discovered (megafilter)", discovered))
    funnel.append(("unique tokens screened", len(verdicts)))
    survivors = list(verdicts)
    for label, predicate in stages:
        survivors = [v for v in survivors if predicate(v)]
        funnel.append((label, len(survivors)))
    funnel.append(("passed every rule", sum(1 for v in verdicts if v.passed)))
    return funnel
