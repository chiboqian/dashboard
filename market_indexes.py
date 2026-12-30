"""Shared Yahoo Finance market index quote fetcher for Smart Display dashboards."""

import concurrent.futures
import json
import os
import urllib.parse
import urllib.request

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_CACHE_FILES = (
    os.path.join(_BASE_DIR, "output", "usage_data.json"),
    os.path.join(_BASE_DIR, "output", "news_data.json"),
)

INDEX_SYMBOLS = [
    # US Stock Indexes
    {"name": "S&P 500", "symbol": "^GSPC", "format": "{:,.2f}"},
    {"name": "NASDAQ", "symbol": "^IXIC", "format": "{:,.2f}"},
    {"name": "DOW", "symbol": "^DJI", "format": "{:,.2f}"},
    {"name": "RUSSELL 2000", "symbol": "^RUT", "format": "{:,.2f}"},
    # Europe Stock Indexes
    {"name": "EURO STOXX 50", "symbol": "^STOXX50E", "format": "{:,.2f}"},
    {"name": "FTSE 100", "symbol": "^FTSE", "format": "{:,.2f}"},
    {"name": "DAX", "symbol": "^GDAXI", "format": "{:,.2f}"},
    {"name": "CAC 40", "symbol": "^FCHI", "format": "{:,.2f}"},
    # Asia-Pacific Stock Indexes
    {"name": "NIKKEI 225", "symbol": "^N225", "format": "{:,.2f}"},
    {"name": "HANG SENG", "symbol": "^HSI", "format": "{:,.2f}"},
    {"name": "SHANGHAI", "symbol": "000001.SS", "format": "{:,.2f}"},
    {"name": "KOSPI", "symbol": "^KS11", "format": "{:,.2f}"},
    {"name": "TAIEX", "symbol": "^TWII", "format": "{:,.2f}"},
    {"name": "NIFTY 50", "symbol": "^NSEI", "format": "{:,.2f}"},
    {"name": "ASX 200", "symbol": "^AXJO", "format": "{:,.2f}"},
    # Rates, Volatility, Crypto & Commodities
    {"name": "10Y YIELD", "symbol": "^TNX", "format": "{:.2f}%", "is_yield": True},
    {"name": "VIX", "symbol": "^VIX", "format": "{:.2f}", "is_vix": True},
    {"name": "BITCOIN", "symbol": "BTC-USD", "format": "${:,.0f}"},
    {"name": "CRUDE OIL", "symbol": "CL=F", "format": "${:.2f}"},
    {"name": "GOLD", "symbol": "GC=F", "format": "${:,.1f}"},
]

_INDEXES_CACHE = []


def get_cached_indexes(cache_files=_DEFAULT_CACHE_FILES):
    """Return cached index quotes from memory or the newest available output JSON."""
    global _INDEXES_CACHE
    if _INDEXES_CACHE:
        return _INDEXES_CACHE

    candidates = []
    for path in cache_files:
        if path and os.path.exists(path):
            try:
                mtime = os.path.getmtime(path)
                candidates.append((mtime, path))
            except OSError:
                continue

    for _, path in sorted(candidates, reverse=True):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            indexes = data.get("indexes")
            if isinstance(indexes, list) and indexes:
                _INDEXES_CACHE = indexes
                return _INDEXES_CACHE
        except Exception:
            continue

    return []


def previous_close(result):
    """Close of the session before the one regularMarketPrice belongs to.

    chartPreviousClose is unreliable here: for some symbols (VIX, futures, yields)
    Yahoo returns the current price, which shows up as a false 0.00% change.
    """
    meta = result["meta"]
    closes = result.get("indicators", {}).get("quote", [{}])[0].get("close") or []
    bars = [(t, c) for t, c in zip(result.get("timestamp") or [], closes) if c is not None]
    if not bars:
        return None
    # Compare by exchange-local day: Yahoo can return two bars for the latest session
    offset = meta.get("gmtoffset", 0)
    market_day = (meta.get("regularMarketTime", bars[-1][0]) + offset) // 86400
    earlier = [c for t, c in bars if (t + offset) // 86400 < market_day]
    return earlier[-1] if earlier else None


def fetch_single_index(cfg):
    """Fetch a single index/asset quote from Yahoo Finance."""
    symbol = cfg["symbol"]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval=1d&range=5d"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            result = data["chart"]["result"][0]
            meta = result["meta"]
            price = meta.get("regularMarketPrice")
            prev = previous_close(result)
            if price is None:
                return None
            prev = prev if prev else price
            chg = price - prev
            pct = (chg / prev) * 100 if prev else 0.0

            fmt = cfg.get("format", "{:,.2f}")
            price_str = fmt.format(price)
            if cfg.get("is_yield"):
                chg_str = f"{chg * 100:+.1f}bp"
            elif price >= 1000:
                chg_str = f"{chg:+,.1f}"
            else:
                chg_str = f"{chg:+.2f}"
            pct_str = f"{pct:+.2f}%"

            direction = "up" if chg > 0.0001 else ("down" if chg < -0.0001 else "flat")
            arrow = "▲" if direction == "up" else ("▼" if direction == "down" else "―")

            return {
                "name": cfg["name"],
                "symbol": cfg["symbol"],
                "price": price,
                "price_str": price_str,
                "change": chg,
                "change_str": chg_str,
                "pct": pct,
                "pct_str": pct_str,
                "direction": direction,
                "arrow": arrow,
            }
    except Exception:
        return None


def fetch_indexes(cache_files=_DEFAULT_CACHE_FILES):
    """Concurrently fetch all configured market indexes with per-symbol fallback cache."""
    global _INDEXES_CACHE
    cached = {item["symbol"]: item for item in get_cached_indexes(cache_files)}
    results = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(INDEX_SYMBOLS)) as executor:
        futs = {executor.submit(fetch_single_index, cfg): cfg for cfg in INDEX_SYMBOLS}
        for fut in concurrent.futures.as_completed(futs):
            cfg = futs[fut]
            try:
                res = fut.result()
                if res:
                    results.append(res)
                elif cfg["symbol"] in cached:
                    results.append(cached[cfg["symbol"]])
            except Exception:
                if cfg["symbol"] in cached:
                    results.append(cached[cfg["symbol"]])

    symbol_order = {cfg["symbol"]: i for i, cfg in enumerate(INDEX_SYMBOLS)}
    results.sort(key=lambda x: symbol_order.get(x["symbol"], 999))
    if results:
        _INDEXES_CACHE = results
    return results
