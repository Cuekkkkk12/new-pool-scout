# New-pool scout

An AI agent that screens **newly created Solana liquidity pools** with
CoinGecko onchain data, throws out the ones with obvious rug mechanics,
cross-checks the survivors' token authorities **directly on Solana**, and
writes a short daily brief with reasons for every decision.

Built for the Superteam × CoinGecko **Long Tail** hackathon, **AI Agents**
track ("New-pool scout" — screens new Solana pools against your rules,
drops obvious risks, posts a short daily brief with its reasons).

## Why

Hundreds of pools launch on Solana every day. Most are not worth touching:
mint authority still live (supply can inflate), freeze authority live
(wallets can be frozen), top-10 holders owning two-thirds of supply,
liquidity so thin one sell ends it, or volume that is obviously wash
trading. Checking each pool by hand takes minutes; the dangerous ones look
exactly like the good ones in a trending list.

The scout does the boring, checkable part automatically and shows its work:
every number in the brief traces back to CoinGecko data or to the chain
itself, and every rejection names the rule and the measured value.

## Quick start

Requires Python 3.10+ and `requests` (`pip install requests`).

```bash
# 1. Run the full pipeline on built-in fixture data — no API key needed.
python3 main.py --mock

# 2. Run the self-tests.
python3 test_scout.py

# 3. Live run with your CoinGecko Analyst plan key.
export COINGECKO_API_KEY="CG-..."        # Analyst/Pro key
python3 main.py
```

The brief is printed to the terminal and written to
`output/brief-YYYY-MM-DD.md`.

Without a key, live mode stops with a clear message (CoinGecko's onchain
endpoints require one) — use `--mock` until your key arrives. A Demo-plan
key also works: `COINGECKO_PLAN=demo COINGECKO_API_KEY=CG-... python3 main.py`.

## Example output (mock mode)

```text
NEW-POOL SCOUT — 2026-12-11 00:00 UTC
Screened 9 new Solana pools: 3 passed, 6 rejected.

1. TIDE / SOL on Raydium: $184,200 liquidity, $412,000 24h volume (2.2x liquidity), 6h old, mint+freeze revoked, top-10 holders 18.2% of supply.
2. KELP / USDC on Orca: $62,400 liquidity, $95,300 24h volume (1.5x liquidity), 14h old, mint+freeze revoked, top-10 holders 24.6% of supply.
3. MIST / SOL on Meteora: $27,500 liquidity, $41,000 24h volume (1.5x liquidity), 22h old, mint+freeze revoked, top-10 holders 31.4% of supply.

Rejected by reason: mint authority live x1, freeze authority live x1,
thin liquidity x1, dead pool (low volume) x1, holder concentration x1,
too new / too old x1, suspicious volume (wash smell) x1,
too few trades/traders x1
```

The Markdown brief adds per-pool detail, the rules applied, and sources.

Configuration lives in environment variables — see
[`.env.example`](.env.example) for the full list (`COINGECKO_API_KEY`,
optional `COINGECKO_PLAN=demo`, optional `SOLANA_RPC_URL`). Copy it to
`.env` or export the variables in your shell; never commit a real key.

## Screenshots

Live screening funnel — 60 pools discovered via CoinGecko megafilter,
3 passed every rule (2026-12-11 run):

![Screening funnel](docs/screenshots/funnel.png)

The daily brief — passing pools with on-chain cross-check results:

![Daily brief](docs/screenshots/daily-brief.png)

The screening rules and rejection reasons:

![Rules](docs/screenshots/rules.png)

Reproducibility — mock mode and the self-test suite, no key required:

![Reproducibility](docs/screenshots/reproducibility.png)

## How it works

```
CoinGecko onchain API ──► coingecko.py ──► scout.py ──► brief.py ──► brief
   new pools, token        normalize       rules with     Markdown +
   security, holders       to dicts        reasons        plain text
                                              │
Solana mainnet RPC ─────► solana.py ──────────┘
   getAccountInfo on        parse SPL mint
   the mint account         layout, compare
                            authorities
```

| Module | Job |
|---|---|
| `coingecko.py` | CoinGecko client (Analyst/Demo/no-key modes) + deterministic mock fixtures. Endpoint paths are constants at the top. |
| `scout.py` | Transparent rules engine. Every verdict carries human-readable reasons with measured values vs thresholds. |
| `solana.py` | Read-only on-chain verification: parses the SPL mint account and compares mint/freeze authority with CoinGecko's flags. No keys, no transactions. |
| `brief.py` | Renders the daily brief (Markdown + plain text) with theses, rejection counts, rules, and sources. |
| `main.py` | CLI: `--mock`, `--limit`, `--max-token-lookups`, rule overrides, cross-check toggle. Discovery, de-duplication, prefilter, funnel. |
| `test_scout.py` | Self-tests: rule edge cases, mint parsing, base58, mock determinism. |

### CoinGecko data at work

- **Megafilter discovery** (`/onchain/pools/megafilter`,
  `networks=solana`): server-side filtering by pool age
  (`pool_created_hour_min/max`), reserve (`reserve_in_usd_min/max`) and
  24h volume, sorted by reserve. Liquidity, volume, price change,
  buy/sell counts and distinct buyers/sellers come back per pool.
- **Token info** (`/onchain/networks/solana/tokens/{address}/info`):
  mint authority, freeze authority, holder count and distribution.
- **Top holders** (`.../tokens/{address}/top_holders`): concentration
  fallback when the distribution percentage is absent.

Unknown data is never treated as safe: if holder concentration cannot be
determined, the pool is rejected as *unverified*.

### The screening funnel (why discovery is not "newest pools")

The first live version screened the 40 newest Solana pools
(`/onchain/networks/solana/new_pools`) and rejected **all 40**: the
newest pools are minutes-old launches — under the 1h minimum age, thin
liquidity, holder distribution not yet computed. Discovery now pushes
the age/liquidity window to CoinGecko's megafilter so screening starts
from plausible candidates:

1. **Discover** — megafilter: Solana pools aged 1–48h, reserve
   $25k–$5M, 24h volume ≥ $7.5k, sorted by reserve descending,
   3 pages (60 pools). The $5M reserve cap and volume floor are
   *discovery bounds*, not rules: without the cap, spoofed-token pools
   quoting hundreds of millions in fake reserve fill every
   reserve-sorted page; sorting by volume instead surfaces wash-traded
   pools at 20–80x volume/liquidity. (Megafilter needs an Analyst plan
   or above; on a Demo key the scout falls back to newest-pools
   discovery and says so in the brief.)
2. **De-duplicate** by token mint — one pool per token, deepest first.
3. **Pool-level prefilter** — age, liquidity, volume/liquidity ratio,
   trade/trader counts, all from the discovery payload. Only survivors
   earn a token-info API call, which keeps a run at roughly
   3 discovery calls + one call per surviving token (capped by
   `--max-token-lookups`, default 40).
4. **Token security** — mint/freeze authority revoked, top-10 holder
   concentration known and ≤ 40%.
5. **On-chain cross-check** of survivors against Solana RPC.

Every live brief prints the funnel — how many pools survived each
stage — so a zero-pass day shows exactly where candidates died instead
of just saying "nothing passed". First megafilter run
(2026-12-10 19:31 UTC, committed in `output/brief-2026-12-10.md`):

```text
pools discovered (megafilter) 60 → unique tokens screened 59
→ age 1–48h 59 → liquidity ≥ $25,000 59
→ volume/liquidity 0.3–12x 39 → ≥100 trades, ≥50 traders 26
→ mint + freeze authority revoked 26
→ top-10 holders known and ≤ 40% 4 → passed every rule 4
```

The binding constraint is holder data: 22 of 26 pool-level survivors
had no holder distribution computed yet and were rejected as
unverified. Authorities, by contrast, were revoked on every survivor.
The brief also flags when passing pools share a symbol across distinct
mints (that run: three different `AU79` mints) — same symbol is not
the same token.

### Solana integration

Indexers lag. For every passing pool, the scout fetches the token's mint
account from a public Solana RPC (`getAccountInfo`) and parses the SPL
Token Mint layout itself (mint authority COption at offset 0, freeze
authority at offset 46). The brief reports **agree / disagree /
unverified** next to each pool. Disagreement means: trust the chain.
RPC failure degrades to "unverified", never a crash. Set `SOLANA_RPC_URL`
to use your own endpoint.

## Rules

Defaults (override with CLI flags, e.g. `--min-liquidity 50000`):

| Rule | Default | Why |
|---|---|---|
| Pool age | 1–48h | Too new = no track record; older = not "new" |
| Liquidity | ≥ $25,000 | Below this, one sell can drain the pool |
| Mint authority | revoked | Live mint = supply can inflate under you |
| Freeze authority | revoked | Live freeze = your wallet can be frozen |
| Top-10 holders | ≤ 40% of supply | Above this, a few wallets control the exit |
| Volume / liquidity (24h) | 0.3–12x | Too low = dead; absurdly high = wash smell |
| Trades (24h) | ≥ 100 | Real pools get traded |
| Distinct traders (24h) | ≥ 50 buyers+sellers | One wallet round-tripping is not a market |

## Track fit (AI Agents)

- **Acts on its own:** one command screens the newest pools and produces
  the brief; designed to run daily from cron.
- **Grounded:** every figure in the brief comes from CoinGecko onchain
  data or a Solana RPC read — nothing is invented, and rejections show
  the measured value next to the threshold.
- **CoinGecko drives it:** pool discovery, liquidity/volume, security
  flags, and holder concentration are all CoinGecko fields; remove the
  API and there is no product.
- **Solana-native:** screens Solana pools and verifies authorities
  on-chain via Solana RPC.
- **Runnable from this README:** `--mock` needs no key and is
  deterministic; live mode needs only `COINGECKO_API_KEY`.

## Notes

- Screening output is not financial advice. Passing every rule means
  "no obvious rug mechanics", not "good investment".
- Mock fixture tokens/pools are fictional; the field shapes mirror the
  real API so live mode is a drop-in.

## Attribution

Pool discovery, liquidity/volume, token security flags, and holder data
are provided by the [CoinGecko API](https://www.coingecko.com/en/api)
(onchain endpoints). Data by CoinGecko. On-chain authority verification
reads Solana mainnet directly via JSON-RPC `getAccountInfo`.
