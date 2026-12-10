"""CoinGecko API client for the New-pool scout agent.

The scout lives on CoinGecko's onchain data: newly created Solana pools,
their liquidity/volume, and token security fields (mint authority, freeze
authority, holder concentration). This module is the only place that talks
to CoinGecko; everything downstream works on plain dicts.

API key handling
----------------
The key is read from the COINGECKO_API_KEY environment variable.

* Analyst / Pro plan key  -> pro base URL, header ``x-cg-pro-api-key``.
  This is what hackathon builders get free until 31 Dec.
* Demo key (prefix ``CG-`` is used by both; set COINGECKO_PLAN=demo to
  force the public base URL with header ``x-cg-demo-api-key``).
* No key -> public base URL with no auth header. Some onchain endpoints
  answer, most are rate-limited or return 401; the client raises a clear
  CoinGeckoError instead of crashing with a stack trace.

Mock mode
---------
``MockCoinGecko`` serves realistic fixture data with a fixed clock, so the
whole pipeline runs end-to-end with no key and no network, deterministically.
That is what ``python3 main.py --mock`` uses, and what the tests use.

Endpoint paths are constants at the top of this file. They follow the
CoinGecko onchain API (GeckoTerminal-powered) as documented at
https://docs.coingecko.com/reference/onchain-intro . If CoinGecko moves a
path, fix it here and nowhere else.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import requests

# ---------------------------------------------------------------------------
# Endpoint constants (CoinGecko onchain API)
# ---------------------------------------------------------------------------
PRO_BASE_URL = "https://pro-api.coingecko.com/api/v3"
PUBLIC_BASE_URL = "https://api.coingecko.com/api/v3"

NETWORK = "solana"

# Newest pools on a network, sorted by creation time.
# Supports include=base_token,dex.
EP_NEW_POOLS = "/onchain/networks/{network}/new_pools"
# Megafilter: server-side filtered pool discovery across networks
# (Analyst plan and above). Verified live Dec 2026: the path is
# /onchain/pools/megafilter with networks=solana — there is no
# per-network variant. Filter params include pool_created_hour_min/max,
# reserve_in_usd_min/max, h24_volume_usd_min/max, fdv_usd_min/max, sort.
EP_MEGAFILTER = "/onchain/pools/megafilter"
# Token detail incl. security fields (mint/freeze authority, holders).
EP_TOKEN_INFO = "/onchain/networks/{network}/tokens/{address}/info"
# Top holders of a token (concentration check).
EP_TOKEN_TOP_HOLDERS = "/onchain/networks/{network}/tokens/{address}/top_holders"

DEFAULT_TIMEOUT = 20  # seconds


class CoinGeckoError(RuntimeError):
    """Raised when CoinGecko cannot serve a request; message is user-facing."""


def _f(value, default=0.0):
    """Best-effort float conversion; CoinGecko sends numbers as strings."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _i(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _authority(value):
    """Normalize a CoinGecko authority flag.

    The live onchain API reports mint/freeze authority as the strings
    "yes" (authority still live) / "no" (revoked), not as an address or
    null (verified against the Analyst API, Dec 2026). Downstream code
    treats None as revoked and any truthy value as live, so map "no" to
    None and "yes" to the sentinel "live". An actual address (if the API
    ever sends one) passes through unchanged.
    """
    if value is None:
        return None
    text = str(value).strip()
    if text.lower() in ("", "no", "none", "null", "false"):
        return None
    if text.lower() in ("yes", "true"):
        return "live"
    return text


def _num(value):
    """Format a numeric query param without a trailing '.0'."""
    value = float(value)
    return int(value) if value.is_integer() else value


def parse_iso(ts):
    """Parse an ISO-8601 timestamp into an aware UTC datetime (or None)."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


class CoinGecko:
    """Live client. Construct with no args to read the key from the env."""

    def __init__(self, api_key=None, plan=None, session=None):
        self.api_key = api_key if api_key is not None else os.environ.get("COINGECKO_API_KEY", "")
        self.plan = (plan or os.environ.get("COINGECKO_PLAN", "")).lower()
        self.session = session or requests.Session()
        if self.api_key and self.plan != "demo":
            self.base_url = PRO_BASE_URL
            self._auth_header = {"x-cg-pro-api-key": self.api_key}
            self.auth_mode = "analyst/pro key"
        elif self.api_key:
            self.base_url = PUBLIC_BASE_URL
            self._auth_header = {"x-cg-demo-api-key": self.api_key}
            self.auth_mode = "demo key"
        else:
            self.base_url = PUBLIC_BASE_URL
            self._auth_header = {}
            self.auth_mode = "no key (public, rate-limited)"

    # -- low level ---------------------------------------------------------
    def _get(self, path, params=None):
        url = self.base_url + path
        headers = {"accept": "application/json", **self._auth_header}
        try:
            resp = self.session.get(url, params=params or {}, headers=headers,
                                    timeout=DEFAULT_TIMEOUT)
        except requests.RequestException as exc:
            raise CoinGeckoError(f"network error calling CoinGecko: {exc}") from exc
        if resp.status_code in (401, 403):
            raise CoinGeckoError(
                f"CoinGecko returned HTTP {resp.status_code} for {path} "
                f"(auth mode: {self.auth_mode}). Onchain endpoints need an API "
                "key: set COINGECKO_API_KEY to your Analyst plan key, or run "
                "with --mock to use fixture data."
            )
        if resp.status_code == 429:
            raise CoinGeckoError(
                "CoinGecko rate limit hit (HTTP 429). Wait a minute, or use an "
                "Analyst plan key via COINGECKO_API_KEY for higher limits."
            )
        if resp.status_code != 200:
            raise CoinGeckoError(
                f"CoinGecko returned HTTP {resp.status_code} for {path}: "
                f"{resp.text[:200]}"
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise CoinGeckoError(f"CoinGecko returned non-JSON for {path}") from exc

    # -- pools -------------------------------------------------------------
    def new_pools(self, network=NETWORK, limit=50):
        """Newest pools on the network, normalized to plain dicts.

        The API serves 20 pools per page; page through until `limit`
        pools are collected or a short page says the list is exhausted.
        """
        pools = []
        page = 1
        while len(pools) < limit:
            payload = self._get(
                EP_NEW_POOLS.format(network=network),
                params={"include": "base_token,dex", "page": page},
            )
            included = {item.get("id"): item
                        for item in payload.get("included", [])}
            batch = payload.get("data", [])
            for item in batch:
                pools.append(self._normalize_pool(item, included))
            if len(batch) < 20:
                break
            page += 1
        return pools[:limit]

    def megafilter_pools(self, network=NETWORK, limit=50, *,
                         min_age_hours=1.0, max_age_hours=48.0,
                         min_liquidity_usd=25_000.0,
                         max_liquidity_usd=5_000_000.0,
                         min_volume_24h_usd=7_500.0):
        """Pools matching the scout's age/liquidity window, server-side.

        Why not just new_pools? The newest Solana pools are minutes-old
        launches: a live run screening the 40 newest rejected all 40
        (under the 1h minimum age, thin liquidity, holder data not yet
        computed). Megafilter pushes the age and liquidity window to
        CoinGecko so screening starts from plausible candidates.

        Discovery bounds vs rules: min_age/max_age/min_liquidity mirror
        the screening rules. The extra bounds are discovery-only and
        documented as such: reserve_in_usd_max caps out spoofed-token
        pools quoting hundreds of millions in fake reserve (they crowd
        out every reserve-sorted page otherwise), and the volume floor
        is the rules' minimum volume/liquidity ratio applied to the
        minimum liquidity. Sorting by reserve descending surfaces
        calmer, deeper pools first; sorting by volume surfaces
        wash-traded pools whose volume is 20-80x liquidity.

        20 pools per page; page until `limit` collected or a short page.
        """
        pools = []
        page = 1
        while len(pools) < limit:
            payload = self._get(EP_MEGAFILTER, params={
                "networks": network,
                "include": "base_token,dex",
                "pool_created_hour_min": _num(min_age_hours),
                "pool_created_hour_max": _num(max_age_hours),
                "reserve_in_usd_min": _num(min_liquidity_usd),
                "reserve_in_usd_max": _num(max_liquidity_usd),
                "h24_volume_usd_min": _num(min_volume_24h_usd),
                "sort": "reserve_in_usd_desc",
                "page": page,
            })
            included = {item.get("id"): item
                        for item in payload.get("included", [])}
            batch = payload.get("data", [])
            for item in batch:
                pools.append(self._normalize_pool(item, included))
            if len(batch) < 20:
                break
            page += 1
        return pools[:limit]

    @staticmethod
    def _normalize_pool(item, included):
        attrs = item.get("attributes", {}) or {}
        rels = item.get("relationships", {}) or {}

        def rel_id(name):
            return ((rels.get(name) or {}).get("data") or {}).get("id")

        base = included.get(rel_id("base_token"), {})
        base_attrs = base.get("attributes", {}) or {}
        dex = included.get(rel_id("dex"), {})
        dex_attrs = dex.get("attributes", {}) or {}

        tx = (attrs.get("transactions") or {}).get("h24") or {}
        volume = attrs.get("volume_usd") or {}
        return {
            "pool_address": attrs.get("address") or item.get("id", ""),
            "name": attrs.get("name") or base_attrs.get("symbol") or "?",
            "dex": dex_attrs.get("name") or "unknown DEX",
            "base_symbol": base_attrs.get("symbol") or "?",
            "base_name": base_attrs.get("name") or "",
            "base_mint": base_attrs.get("address") or "",
            "created_at": parse_iso(attrs.get("pool_created_at")),
            "liquidity_usd": _f(attrs.get("reserve_in_usd")),
            "volume_24h_usd": _f(volume.get("h24")),
            "price_usd": _f(attrs.get("base_token_price_usd")),
            "price_change_24h_pct": _f((attrs.get("price_change_percentage") or {}).get("h24")),
            "buys_24h": _i(tx.get("buys")),
            "sells_24h": _i(tx.get("sells")),
            "buyers_24h": _i(tx.get("buyers")),
            "sellers_24h": _i(tx.get("sellers")),
        }

    # -- token security ----------------------------------------------------
    def token_security(self, mint, network=NETWORK):
        """Security view of one token: authorities + holder concentration.

        Returns a dict with mint_authority / freeze_authority as either None
        (revoked — the safe state) or the authority address string, plus
        top10_holder_pct (share of supply held by the 10 largest holders,
        0-100) when the API provides it, else None.
        """
        info = self._get(EP_TOKEN_INFO.format(network=network, address=mint))
        attrs = (info.get("data") or {}).get("attributes") or {}
        holders = attrs.get("holders") if isinstance(attrs.get("holders"), dict) else {}
        result = {
            "mint": mint,
            "symbol": attrs.get("symbol"),
            "mint_authority": _authority(attrs.get("mint_authority")),
            "freeze_authority": _authority(attrs.get("freeze_authority")),
            "top10_holder_pct": None,
            # holders is {"count": int|None, "distribution_percentage":
            # {...}|None}; count is reported even when the distribution
            # is not yet computed for a fresh token.
            "holder_count": _i(holders.get("count"), default=None)
            if holders.get("count") is not None else None,
        }
        # Holder concentration: prefer the distribution percentage
        # (top_10 arrives as a string like "42.9194"), otherwise sum the
        # top-holders list.
        dist = holders.get("distribution_percentage")
        if isinstance(dist, dict) and dist.get("top_10") is not None:
            result["top10_holder_pct"] = _f(dist.get("top_10"), default=None)
        if result["top10_holder_pct"] is None:
            try:
                top = self._get(
                    EP_TOKEN_TOP_HOLDERS.format(network=network, address=mint))
                # Live shape: data is an object whose attributes.holders
                # is the list (verified Dec 2026); some tokens return
                # data as a bare empty list instead. Handle both.
                data = top.get("data")
                if isinstance(data, dict):
                    rows = (data.get("attributes") or {}).get("holders") or []
                elif isinstance(data, list):
                    rows = data
                else:
                    rows = []
                pcts = []
                for row in rows[:10]:
                    attrs = row.get("attributes") or row
                    pct = None
                    for field in ("percentage", "share_percentage", "pct"):
                        if attrs.get(field) is not None:
                            pct = _f(attrs.get(field), default=None)
                            break
                    if pct is not None:
                        pcts.append(pct)
                if pcts:
                    result["top10_holder_pct"] = round(sum(pcts), 2)
            except CoinGeckoError:
                pass  # concentration unknown; scout treats None as "unverified"
        return result


# ---------------------------------------------------------------------------
# Connector client: same live data, key held by Muse's Secure Vault
# ---------------------------------------------------------------------------
# Optional mode for running inside Muse, where the Analyst key is stored
# as the custom.coingecko connector credential and is not readable as an
# env var. Requests shell out to the connector helper, which carries a
# surrogate the runtime swaps for the real key. Judges and other users
# don't need this: plain COINGECKO_API_KEY mode above is the default.
DEFAULT_CONNECTOR_HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.coingecko/bin/cg.py")


class ConnectorCoinGecko(CoinGecko):
    """Live client routed through the custom.coingecko connector helper."""

    def __init__(self, helper_path=None):
        self.helper_path = (helper_path
                            or os.environ.get("CG_CONNECTOR_HELPER")
                            or DEFAULT_CONNECTOR_HELPER)
        self.api_key = ""
        self.plan = "analyst (via connector)"
        self.auth_mode = "Analyst key via custom.coingecko connector"
        self.base_url = PRO_BASE_URL
        self._auth_header = {}

    def _get(self, path, params=None):
        import json
        import subprocess
        import time

        cmd = ["python3", self.helper_path, "get", "/api/v3" + path]
        for key, value in (params or {}).items():
            cmd += ["--query", f"{key}={value}"]
        # Each connector call can wait on a user approval card, and the
        # helper's own HTTP timeout is 30s, so a slow approval surfaces
        # as a timeout. Reads are safe to retry; do so twice.
        proc = None
        for attempt in range(3):
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True,
                                      timeout=60)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise CoinGeckoError(
                    f"connector helper failed to run "
                    f"({self.helper_path}): {exc}") from exc
            if proc.returncode == 0:
                break
            detail = (proc.stderr or proc.stdout).strip()
            if "timed out" not in detail or attempt == 2:
                raise CoinGeckoError(
                    f"CoinGecko via connector failed for {path}: "
                    f"{detail[:300]}")
            time.sleep(5)
        try:
            return json.loads(proc.stdout)
        except ValueError as exc:
            raise CoinGeckoError(
                f"connector helper returned non-JSON for {path}") from exc


# ---------------------------------------------------------------------------
# Mock client: deterministic fixtures, no key, no network
# ---------------------------------------------------------------------------
# Fixed clock for mock mode so ages (and therefore the brief) never drift.
MOCK_NOW = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)


def _pool(hours_ago, **kw):
    pool = {
        "pool_address": "", "name": "", "dex": "", "base_symbol": "",
        "base_name": "", "base_mint": "",
        "created_at": MOCK_NOW - timedelta(hours=hours_ago),
        "liquidity_usd": 0.0, "volume_24h_usd": 0.0, "price_usd": 0.0,
        "price_change_24h_pct": 0.0, "buys_24h": 0, "sells_24h": 0,
        "buyers_24h": 0, "sellers_24h": 0,
    }
    pool.update(kw)
    return pool


_MOCK_POOLS = [
    _pool(6, pool_address="7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN9pQ2rS5tV",
          name="TIDE / SOL", dex="Raydium", base_symbol="TIDE",
          base_name="Tidepool", base_mint="TiDE7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN9pQ",
          liquidity_usd=184_200, volume_24h_usd=412_000, price_usd=0.00421,
          price_change_24h_pct=38.4, buys_24h=1240, sells_24h=981,
          buyers_24h=812, sellers_24h=640),
    _pool(14, pool_address="3mN8pQ2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4k",
          name="KELP / USDC", dex="Orca", base_symbol="KELP",
          base_name="Kelp Finance", base_mint="KeLP3mN8pQ2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG",
          liquidity_usd=62_400, volume_24h_usd=95_300, price_usd=0.118,
          price_change_24h_pct=12.1, buys_24h=640, sells_24h=592,
          buyers_24h=431, sellers_24h=388),
    _pool(22, pool_address="9pQ2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN",
          name="MIST / SOL", dex="Meteora", base_symbol="MIST",
          base_name="Mistral Cat", base_mint="MiST9pQ2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ",
          liquidity_usd=27_500, volume_24h_usd=41_000, price_usd=0.000873,
          price_change_24h_pct=64.9, buys_24h=388, sells_24h=301,
          buyers_24h=264, sellers_24h=201),
    _pool(3, pool_address="5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN9pQ2rS",
          name="MOONX / SOL", dex="PumpSwap", base_symbol="MOONX",
          base_name="Moon X1000", base_mint="MoON5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN",
          liquidity_usd=96_000, volume_24h_usd=388_000, price_usd=0.0021,
          price_change_24h_pct=210.0, buys_24h=2010, sells_24h=1440,
          buyers_24h=1330, sellers_24h=902),
    _pool(9, pool_address="2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN9pQ",
          name="GLACIER / SOL", dex="Raydium", base_symbol="GLCR",
          base_name="Glacier", base_mint="GLCR2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7",
          liquidity_usd=54_800, volume_24h_usd=61_200, price_usd=0.031,
          price_change_24h_pct=-8.2, buys_24h=402, sells_24h=377,
          buyers_24h=290, sellers_24h=251),
    _pool(5, pool_address="8sT2wY5nB3cD6fG1hJ4kL7mN9pQ2rS5tV7xKz9mQp4vR",
          name="PUDDLE / SOL", dex="PumpSwap", base_symbol="PUDL",
          base_name="Puddle", base_mint="PUDL8sT2wY5nB3cD6fG1hJ4kL7mN9pQ2rS5tV7xKz9",
          liquidity_usd=3_200, volume_24h_usd=900, price_usd=0.000041,
          price_change_24h_pct=15.0, buys_24h=96, sells_24h=71,
          buyers_24h=70, sellers_24h=52),
    _pool(11, pool_address="4vR8sT2wY5nB3cD6fG1hJ4kL7mN9pQ2rS5tV7xKz9mQp",
          name="WHALE / USDC", dex="Orca", base_symbol="WHAL",
          base_name="Whale Watch", base_mint="WHAL4vR8sT2wY5nB3cD6fG1hJ4kL7mN9pQ2rS5tV7x",
          liquidity_usd=121_000, volume_24h_usd=150_000, price_usd=0.55,
          price_change_24h_pct=4.4, buys_24h=510, sells_24h=466,
          buyers_24h=322, sellers_24h=289),
    _pool(96, pool_address="6fG1hJ4kL7mN9pQ2rS5tV7xKz9mQp4vR8sT2wY5nB3cD",
          name="OLDIE / SOL", dex="Raydium", base_symbol="OLD",
          base_name="Oldie But Goldie", base_mint="OLDi6fG1hJ4kL7mN9pQ2rS5tV7xKz9mQp4vR8sT2wY",
          liquidity_usd=210_000, volume_24h_usd=260_000, price_usd=1.92,
          price_change_24h_pct=2.0, buys_24h=900, sells_24h=855,
          buyers_24h=601, sellers_24h=570),
    _pool(7, pool_address="1hJ4kL7mN9pQ2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG",
          name="WASHY / SOL", dex="Meteora", base_symbol="WASH",
          base_name="Washy", base_mint="WASH1hJ4kL7mN9pQ2rS5tV7xKz9mQp4vR8sT2wY5nB",
          liquidity_usd=48_000, volume_24h_usd=864_000, price_usd=0.0077,
          price_change_24h_pct=1.1, buys_24h=41, sells_24h=39,
          buyers_24h=12, sellers_24h=11),
]

_MOCK_SECURITY = {
    "TiDE7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN9pQ": dict(
        mint_authority=None, freeze_authority=None,
        top10_holder_pct=18.2, holder_count=4210),
    "KeLP3mN8pQ2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG": dict(
        mint_authority=None, freeze_authority=None,
        top10_holder_pct=24.6, holder_count=1980),
    "MiST9pQ2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ": dict(
        mint_authority=None, freeze_authority=None,
        top10_holder_pct=31.4, holder_count=864),
    "MoON5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN": dict(
        mint_authority="MoON5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7mN9p",
        freeze_authority=None, top10_holder_pct=22.0, holder_count=3105),
    "GLCR2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7": dict(
        mint_authority=None,
        freeze_authority="GLCR2rS5tV7xKz9mQp4vR8sT2wY5nB3cD6fG1hJ4kL7m",
        top10_holder_pct=19.8, holder_count=1204),
    "PUDL8sT2wY5nB3cD6fG1hJ4kL7mN9pQ2rS5tV7xKz9": dict(
        mint_authority=None, freeze_authority=None,
        top10_holder_pct=28.9, holder_count=402),
    "WHAL4vR8sT2wY5nB3cD6fG1hJ4kL7mN9pQ2rS5tV7x": dict(
        mint_authority=None, freeze_authority=None,
        top10_holder_pct=67.3, holder_count=733),
    "OLDi6fG1hJ4kL7mN9pQ2rS5tV7xKz9mQp4vR8sT2wY": dict(
        mint_authority=None, freeze_authority=None,
        top10_holder_pct=15.1, holder_count=9022),
    "WASH1hJ4kL7mN9pQ2rS5tV7xKz9mQp4vR8sT2wY5nB": dict(
        mint_authority=None, freeze_authority=None,
        top10_holder_pct=26.5, holder_count=318),
}


class MockCoinGecko:
    """Same interface as CoinGecko, fixture data, fixed clock."""

    auth_mode = "mock fixtures (no key, no network)"
    now = MOCK_NOW

    def new_pools(self, network=NETWORK, limit=50):
        return [dict(p) for p in _MOCK_POOLS[:limit]]

    def megafilter_pools(self, network=NETWORK, limit=50, **_filters):
        # Fixtures already span the age/liquidity window (including
        # pools the rules must reject), so mock discovery returns them
        # unfiltered and the brief stays byte-identical.
        return self.new_pools(network=network, limit=limit)

    def token_security(self, mint, network=NETWORK):
        base = _MOCK_SECURITY.get(mint, dict(
            mint_authority=None, freeze_authority=None,
            top10_holder_pct=None, holder_count=None))
        return {"mint": mint, "symbol": None, **base}
