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
| `main.py` | CLI: `--mock`, `--limit`, rule overrides, cross-check toggle. |
| `test_scout.py` | Self-tests: rule edge cases, mint parsing, base58, mock determinism. |

### CoinGecko data at work

- **New pools** (`/onchain/networks/solana/new_pools`, the megafilter view
  sorted by creation time): liquidity (`reserve_in_usd`), 24h volume,
  price change, buy/sell counts and distinct buyers/sellers, pool age.
- **Token info** (`/onchain/networks/solana/tokens/{address}/info`):
  mint authority, freeze authority, holder count and distribution.
- **Top holders** (`.../tokens/{address}/top_holders`): concentration
  fallback when the distribution percentage is absent.

Unknown data is never treated as safe: if holder concentration cannot be
determined, the pool is rejected as *unverified*.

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
