#!/usr/bin/env python3
"""
fetch_news.py - Multi-source Market & World News aggregator for Lenovo Smart Display.
Fetches RSS feeds concurrently, deduplicates headlines, and generates both
news_data.json and news_dashboard.html with a sleek Bloomberg-style dark theme.
"""

import os
import sys
import time
import html
import json
import re
import argparse
import email.utils
from datetime import datetime, timezone
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import concurrent.futures

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(SCRIPT_DIR, "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_HTML = os.path.join(OUTPUT_DIR, "news_dashboard.html")
OUTPUT_JSON = os.path.join(OUTPUT_DIR, "news_data.json")

# Publishers accepted from Google News for the markets panel
MARKET_PUBLISHERS = {
    "Reuters", "Bloomberg", "WSJ", "Financial Times", "CNBC", "AP", "Barron's",
    "MarketWatch", "The Economist", "New York Times", "Washington Post", "Axios",
    "BBC", "CNN", "NPR", "Politico", "Fox Business", "CBS News", "NBC News", "ABC News",
}

MARKETS_SEARCH_URL = "https://news.google.com/rss/search?" + urllib.parse.urlencode({
    "q": "when:1d (site:reuters.com OR site:bloomberg.com OR site:wsj.com OR site:ft.com "
         "OR site:cnbc.com OR site:apnews.com OR site:barrons.com) "
         "(stocks OR markets OR economy OR Fed OR inflation OR earnings)",
    "hl": "en-US", "gl": "US", "ceid": "US:en",
})

# "google" feeds carry the real publisher in <source> and list related
# headlines (not a summary) in <description>.
FEEDS = [
    # Markets & Financial
    {"url": "https://www.cnbc.com/id/100003114/device/rss/rss.html", "source": "CNBC", "category": "markets"},
    {"url": "https://feeds.content.dowjones.io/public/rss/mw_topstories", "source": "MarketWatch", "category": "markets"},
    {"url": "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", "source": "WSJ", "category": "markets"},
    {"url": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
     "source": "Google Business", "category": "markets", "google": True, "publishers": MARKET_PUBLISHERS},
    {"url": MARKETS_SEARCH_URL,
     "source": "Google Markets", "category": "markets", "google": True, "publishers": MARKET_PUBLISHERS},
    # World News
    {"url": "https://feeds.bbci.co.uk/news/world/rss.xml", "source": "BBC", "category": "world"},
    {"url": "https://news.google.com/rss/topics/CAAqJggKIiBDQkFTRWdvSUwyMHZNRGx1YlY4U0FtVnVHZ0pWVXlnQVAB?hl=en-US&gl=US&ceid=US:en",
     "source": "Google World", "category": "world", "google": True},
    {"url": "https://feeds.npr.org/1004/rss.xml", "source": "NPR", "category": "world"},
]

PUBLISHER_ALIASES = {
    "bloomberg.com": "Bloomberg", "the wall street journal": "WSJ", "wsj.com": "WSJ",
    "ap news": "AP", "associated press": "AP", "bbc news": "BBC", "barrons.com": "Barron's",
    "the new york times": "New York Times", "the washington post": "Washington Post",
    "euronews.com": "Euronews", "dw.com": "DW", "ft.com": "Financial Times",
}

PUBLISHER_COLORS = {
    "CNBC": "#38bdf8", "MarketWatch": "#10b981", "WSJ": "#a78bfa", "Bloomberg": "#c084fc",
    "Reuters": "#f97316", "AP": "#fb7185", "BBC": "#ef4444", "NPR": "#06b6d4",
    "Financial Times": "#fda4af", "Barron's": "#d4af37",
}
DEFAULT_BADGE_COLOR = "#94a3b8"

MAX_ITEMS_PER_PANEL = 15
MAX_AGE_HOURS = 36

# Quote pages, stock-pick listicles and advice columns
JUNK_PATTERNS = re.compile("|".join([
    r"stock price, news, quote", r"stock quote", r"price, news, quote",
    r"^\W*\d+\s+(?:[\w()&'’.-]+\s+){0,6}(?:stocks?|etfs?|funds?)\b",
    r"\b\d+\s+(?:[\w()&'’.-]+\s+){0,4}stocks?\s+(?:to|that|with|for|you|under)\b",
    r"stocks? to (?:buy|watch|own|double up)", r"make you rich", r"unanimous buy",
    r"how to trade it", r"moneyist", r"what's open and closed", r"no precious metals market report",
    r"^[‘'“\"]?(?:I|I[’']m|I[’']ve|My|We|We[’']re)\s.*\?",
    r"^[‘“].*[’”]:?\s+(?:I|My|We|Should I|Do I|Am I)\b",
    r"\b(?:should|do|can|am) I\b.*\?", r"^is it (?:fair|ok|okay|wrong|rude)\b",
    r"property portfolio", r"^photos?:",
]), re.IGNORECASE)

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

def get_cached_indexes():
    global _INDEXES_CACHE
    if _INDEXES_CACHE:
        return _INDEXES_CACHE
    if os.path.exists(OUTPUT_JSON):
        try:
            with open(OUTPUT_JSON, "r", encoding="utf-8") as f:
                d = json.load(f)
                if "indexes" in d and d["indexes"]:
                    _INDEXES_CACHE = d["indexes"]
                    return _INDEXES_CACHE
        except Exception:
            pass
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
                "arrow": arrow
            }
    except Exception:
        return None

def fetch_indexes():
    global _INDEXES_CACHE
    cached = {item["symbol"]: item for item in get_cached_indexes()}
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

def clean_text(raw):
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()

def normalize_publisher(name):
    name = clean_text(name)
    return PUBLISHER_ALIASES.get(name.lower(), name)

def shorten(text, limit=180):
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"

STOPWORDS = set("""a an the and or but of to in on at for from by with as is are was were be been it its
this that his her their he she they who will would could can may has have had not no new says say said
after before over into amid up down out about than more most what why how when where year day us u s""".split())

def title_tokens(title):
    words = re.findall(r"[a-z0-9]+", re.sub(r"[’']s\b|[’']", "", title.lower()))
    tokens = set()
    for w in words:
        if w in STOPWORDS or len(w) < 2:
            continue
        if len(w) > 4:
            w = re.sub(r"(?:ing|ed|es|s)$", "", w)
        tokens.add(w[:7])
    return tokens

def same_story(a, b):
    shared = len(a & b)
    return shared >= 3 and shared / min(len(a), len(b)) >= 0.5

def format_relative_time(dt_utc):
    now = datetime.now(timezone.utc)
    delta = (now - dt_utc).total_seconds()
    if delta < 60:
        return "Just now"
    elif delta < 3600:
        mins = int(delta / 60)
        return f"{mins}m ago"
    elif delta < 86400:
        hours = int(delta / 3600)
        return f"{hours}h ago"
    else:
        # Convert to local time for friendly display
        dt_local = dt_utc.astimezone()
        return dt_local.strftime("%b %d, %I:%M %p")

def parse_item(item, feed_cfg):
    """Turn one RSS <item> into a story dict, or None if it should be skipped."""
    title = clean_text(item.findtext("title"))
    source = feed_cfg["source"]
    related = []
    desc = ""
    if feed_cfg.get("google"):
        raw_source = clean_text(item.findtext("source"))
        if raw_source:
            title = title.removesuffix(f" - {raw_source}").strip()
            source = normalize_publisher(raw_source)
        allowed = feed_cfg.get("publishers")
        if allowed and source not in allowed:
            return None
        links = re.findall(r"<a [^>]*>(.*?)</a>", item.findtext("description") or "", re.DOTALL)
        related = [clean_text(t) for t in links]
    else:
        desc = clean_text(item.findtext("description"))
        if title.lower() in desc.lower():
            desc = ""
        desc = shorten(desc)

    if len(title) < 10 or JUNK_PATTERNS.search(title):
        return None

    try:
        dt = email.utils.parsedate_to_datetime(item.findtext("pubDate"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    ts = min(dt.timestamp(), time.time())
    if time.time() - ts > MAX_AGE_HOURS * 3600:
        return None

    return {
        "title": title,
        "desc": desc,
        "source": source,
        "category": feed_cfg["category"],
        "badge_color": PUBLISHER_COLORS.get(source, DEFAULT_BADGE_COLOR),
        "timestamp": ts,
        "time_str": format_relative_time(datetime.fromtimestamp(ts, timezone.utc)),
        "link": item.findtext("link") or "",
        "related": related,
    }

def parse_single_feed(feed_cfg):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        req = urllib.request.Request(feed_cfg["url"], headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            root = ET.fromstring(resp.read())
    except Exception as e:
        print(f"WARNING: feed '{feed_cfg['source']}' failed: {e}")
        return []
    entries = root.findall(".//item")[:40]
    items = [it for it in (parse_item(e, feed_cfg) for e in entries) if it]
    if not items:
        print(f"WARNING: feed '{feed_cfg['source']}' gave no usable items ({len(entries)} received)")
    return items

def merge_stories(items):
    """Group items covering the same story; keep the best headline of each group."""
    groups = []
    for it in sorted(items, key=lambda x: x["timestamp"], reverse=True):
        tokens = title_tokens(it["title"])
        related = [title_tokens(t) for t in it["related"]]
        for g in groups:
            if any(same_story(tokens, t) for t in g["tokens"]) or any(same_story(g["tokens"][0], t) for t in related):
                break
        else:
            g = {"items": [], "tokens": []}
            groups.append(g)
        g["items"].append(it)
        g["tokens"].append(tokens)
        g["tokens"].extend(related)

    stories = []
    for g in groups:
        members = g["items"]
        # Prefer the newest headline that has a real summary
        best = next((m for m in members if m["desc"]), members[0])
        votes = [m["category"] for m in members]
        story = {k: v for k, v in best.items() if k != "related"}
        story["category"] = max(("world", "markets"), key=votes.count)
        story["outlets"] = len({m["source"] for m in members})
        stories.append(story)
    return stories

def select_panel(stories, category):
    """Newest stories first, led by the most widely covered recent one."""
    panel = sorted((s for s in stories if s["category"] == category),
                   key=lambda s: s["timestamp"], reverse=True)
    if not panel:
        return []
    now = time.time()
    lead = max(panel, key=lambda s: s["outlets"] - (now - s["timestamp"]) / 3600 / 6)
    rest = [s for s in panel if s is not lead]
    return [lead] + rest[:MAX_ITEMS_PER_PANEL - 1]

def build_dashboard_html(markets, world, generated_time_str, indexes=None, rotate=90):
    if indexes is None:
        indexes = []

    rot = int(rotate) % 360
    is_portrait = rot in (90, 270)
    root_cls = "news-root portrait" if is_portrait else "news-root"
    if rot == 90:
        root_css = (
            "position: fixed; top: 0; left: 0; width: 100vh; height: 100vw; "
            "transform-origin: top left; transform: translateX(100vw) rotate(90deg);"
        )
    elif rot == 270:
        root_css = (
            "position: fixed; top: 0; left: 0; width: 100vh; height: 100vw; "
            "transform-origin: top left; transform: translateY(100vh) rotate(-90deg);"
        )
    elif rot == 180:
        root_css = (
            "position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; "
            "transform-origin: center center; transform: rotate(180deg);"
        )
    else:
        root_css = "width: 100vw; height: 100vh;"

    def render_items(items):
        html_cards = []
        for i, it in enumerate(items):
            lead = i == 0
            lead_tag = '<span class="lead-tag">Top story</span>' if lead else ""
            outlets = f'<span class="outlets">{it["outlets"]} outlets</span>' if it.get("outlets", 1) > 1 else ""
            desc_html = f'<div class="card-desc">{html.escape(it["desc"])}</div>' if it["desc"] else ""
            card = f"""
            <div class="news-card{' lead' if lead else ''}">
                <div class="card-meta">
                    <div class="meta-left">{lead_tag}<span class="source-badge" style="background: {it['badge_color']}20; color: {it['badge_color']}; border: 1px solid {it['badge_color']}50;">{html.escape(it['source'])}</span>{outlets}</div>
                    <span class="card-time" data-ts="{it['timestamp']:.0f}">{it['time_str']}</span>
                </div>
                <div class="card-title">{html.escape(it['title'])}</div>
                {desc_html}
            </div>
            """
            html_cards.append(card)
        return "\n".join(html_cards)

    def render_indexes(indexes_list):
        if not indexes_list:
            return ""
        cards = []
        for idx in indexes_list:
            direction = idx.get("direction", "flat")
            arrow = idx.get("arrow", "―")
            card = f"""
            <div class="index-card {direction}">
                <span class="index-name">{html.escape(idx['name'])}</span>
                <span class="index-price">{html.escape(idx['price_str'])}</span>
                <span class="index-change {direction}">
                    <span class="index-arrow">{arrow}</span>
                    <span>{html.escape(idx['change_str'])} ({html.escape(idx['pct_str'])})</span>
                </span>
            </div>
            """
            cards.append(card)
        return "\n".join(cards)

    markets_cards = render_items(markets)
    world_cards = render_items(world)
    indexes_cards = render_indexes(indexes)
    ticker_duration = max(35, round(len(indexes) * 3.8))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Global Intelligence - Markets & World Desk</title>
    <style>
        :root {{
            --bg-color: #07090e;
            --header-bg: #0d121d;
            --border-color: #1a2234;
            --market-accent: #10b981;
            --world-accent: #38bdf8;
            --text-primary: #f8fafc;
            --text-secondary: #94a3b8;
            --card-bg: rgba(15, 23, 42, 0.7);
        }}

        * {{
            box-sizing: border-box;
            margin: 0;
            padding: 0;
            -webkit-font-smoothing: antialiased;
        }}

        html, body {{
            background-color: var(--bg-color);
            color: var(--text-primary);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
            width: 100vw;
            height: 100vh;
            overflow: hidden;
        }}

        .news-root {{
            {root_css}
            background-color: var(--bg-color);
            display: flex;
            flex-direction: column;
            overflow: hidden;
        }}

        /* Top Header */
        header {{
            background: var(--header-bg);
            border-bottom: 2px solid var(--border-color);
            padding: 12px 24px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            z-index: 100;
            box-shadow: 0 4px 20px rgba(0, 0, 0, 0.5);
        }}

        .brand {{
            display: flex;
            align-items: center;
            gap: 12px;
        }}

        .live-dot {{
            width: 10px;
            height: 10px;
            background: #ef4444;
            border-radius: 50%;
            box-shadow: 0 0 10px #ef4444;
            animation: pulse 1.5s infinite;
        }}

        @keyframes pulse {{
            0% {{ transform: scale(0.95); opacity: 0.7; }}
            50% {{ transform: scale(1.15); opacity: 1; }}
            100% {{ transform: scale(0.95); opacity: 0.7; }}
        }}

        .brand-title {{
            font-size: 1.25rem;
            font-weight: 800;
            letter-spacing: 1.5px;
            text-transform: uppercase;
            background: linear-gradient(90deg, #ffffff, #94a3b8);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }}

        .brand-sub {{
            font-size: 0.85rem;
            color: var(--text-secondary);
            font-weight: 500;
            letter-spacing: 0.5px;
            border-left: 2px solid var(--border-color);
            padding-left: 12px;
            margin-left: 4px;
        }}

        .clock-container {{
            display: flex;
            align-items: center;
            gap: 16px;
        }}

        .clock {{
            font-family: "SF Mono", Monaco, Consolas, monospace;
            font-size: 1.35rem;
            font-weight: 700;
            color: #38bdf8;
            letter-spacing: 0.5px;
        }}

        .date-badge {{
            font-size: 0.9rem;
            color: var(--text-secondary);
            font-weight: 500;
        }}

        /* Market Indexes Ticker Bar */
        .indices-bar {{
            display: flex;
            align-items: center;
            background: #090d16;
            border-bottom: 2px solid var(--border-color);
            height: 44px;
            overflow: hidden;
            position: relative;
            z-index: 50;
        }}

        .ticker-header-badge {{
            display: flex;
            align-items: center;
            gap: 7px;
            background: #0f172a;
            border-right: 2px solid var(--border-color);
            padding: 0 16px;
            height: 100%;
            font-size: 0.78rem;
            font-weight: 800;
            letter-spacing: 1.5px;
            color: #38bdf8;
            text-transform: uppercase;
            flex-shrink: 0;
            z-index: 10;
            box-shadow: 4px 0 12px rgba(0, 0, 0, 0.4);
        }}

        .badge-dot {{
            width: 8px;
            height: 8px;
            background: #10b981;
            border-radius: 50%;
            box-shadow: 0 0 8px #10b981;
            animation: pulse 1.5s infinite;
        }}

        .ticker-viewport {{
            flex: 1;
            overflow: hidden;
            position: relative;
            display: flex;
            align-items: center;
            height: 100%;
            mask-image: linear-gradient(to right, transparent, black 16px, black calc(100% - 16px), transparent);
            -webkit-mask-image: linear-gradient(to right, transparent, black 16px, black calc(100% - 16px), transparent);
        }}

        .ticker-track {{
            display: flex;
            align-items: center;
            width: max-content;
            animation: ticker-slide {ticker_duration}s linear infinite;
            will-change: transform;
        }}

        .ticker-viewport:hover .ticker-track,
        .ticker-viewport:active .ticker-track {{
            animation-play-state: paused;
        }}

        @keyframes ticker-slide {{
            0% {{ transform: translate3d(0, 0, 0); }}
            100% {{ transform: translate3d(-50%, 0, 0); }}
        }}

        .index-card {{
            display: inline-flex;
            align-items: center;
            gap: 8px;
            background: rgba(15, 23, 42, 0.65);
            border: 1px solid rgba(30, 41, 59, 0.9);
            border-radius: 6px;
            padding: 4px 12px;
            margin-right: 12px;
            white-space: nowrap;
            user-select: none;
            transition: background 0.15s ease, border-color 0.15s ease;
        }}

        .index-card:hover {{
            background: rgba(30, 41, 59, 0.9);
            border-color: rgba(56, 189, 248, 0.5);
        }}

        .index-name {{
            font-size: 0.76rem;
            font-weight: 800;
            letter-spacing: 0.6px;
            color: #94a3b8;
            text-transform: uppercase;
        }}

        .index-price {{
            font-family: "SF Mono", Monaco, Consolas, monospace;
            font-size: 0.88rem;
            font-weight: 700;
            color: #f8fafc;
            letter-spacing: 0.2px;
        }}

        .index-change {{
            display: inline-flex;
            align-items: center;
            gap: 3px;
            font-family: "SF Mono", Monaco, Consolas, monospace;
            font-size: 0.8rem;
            font-weight: 600;
        }}

        .index-change.up {{
            color: #10b981;
        }}

        .index-change.down {{
            color: #f43f5e;
        }}

        .index-change.flat {{
            color: #94a3b8;
        }}

        .index-arrow {{
            font-size: 0.72rem;
            line-height: 1;
        }}

        /* Main Split View */
        main {{
            flex: 1;
            display: flex;
            min-height: 0;
            position: relative;
        }}

        .column {{
            flex: 1;
            display: flex;
            flex-direction: column;
            min-height: 0;
            border-right: 2px solid var(--border-color);
            overflow: hidden;
            position: relative;
        }}

        .column:last-child {{
            border-right: none;
        }}

        .column-header {{
            background: rgba(13, 18, 29, 0.95);
            padding: 10px 20px;
            border-top: 4px solid var(--accent);
            border-bottom: 2px solid var(--border-color);
            display: flex;
            align-items: center;
            justify-content: space-between;
            z-index: 20;
            backdrop-filter: blur(8px);
        }}

        .col-title {{
            font-size: 1rem;
            font-weight: 800;
            letter-spacing: 1.5px;
            text-transform: uppercase;
            display: flex;
            align-items: center;
            gap: 8px;
        }}

        .col-title.markets {{
            color: var(--market-accent);
        }}

        .col-title.world {{
            color: var(--world-accent);
        }}

        .col-count {{
            font-size: 0.75rem;
            background: #1e293b;
            color: #94a3b8;
            padding: 2px 8px;
            border-radius: 12px;
            font-weight: 600;
        }}

        /* Smooth Auto-Scroll Viewport */
        .scroll-viewport {{
            flex: 1;
            overflow-y: hidden;
            position: relative;
            padding: 16px 20px;
        }}

        /* Bottom fade as an overlay: cheaper than a mask over moving content */
        .scroll-viewport::after {{
            content: "";
            position: absolute;
            left: 0;
            right: 0;
            bottom: 0;
            height: 48px;
            background: linear-gradient(to bottom, transparent, var(--bg-color));
            z-index: 5;
        }}

        .reel {{
            will-change: transform;
        }}

        .cards-track {{
            display: flex;
            flex-direction: column;
            gap: 16px;
        }}

        /* News Card */
        .news-card {{
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            border-radius: 10px;
            padding: 16px 20px;
            box-shadow: 0 4px 12px rgba(0, 0, 0, 0.3);
            transition: border-color 0.2s ease;
        }}

        .card-meta {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            margin-bottom: 8px;
        }}

        .source-badge {{
            font-size: 0.8rem;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 4px;
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }}

        .card-time {{
            font-size: 0.85rem;
            color: var(--text-secondary);
            font-weight: 500;
            font-family: monospace;
        }}

        .card-title {{
            font-size: 1.25rem;
            font-weight: 700;
            line-height: 1.3;
            color: #f1f5f9;
            margin-bottom: 6px;
        }}

        .card-desc {{
            font-size: 1rem;
            line-height: 1.4;
            color: #94a3b8;
        }}

        .meta-left {{
            display: flex;
            align-items: center;
            gap: 10px;
        }}

        .lead-tag {{
            font-size: 0.8rem;
            font-weight: 800;
            letter-spacing: 0.5px;
            text-transform: uppercase;
            padding: 2px 8px;
            border-radius: 4px;
            background: #f8fafc;
            color: #07090e;
        }}

        .outlets {{
            font-size: 0.85rem;
            color: var(--text-secondary);
        }}

        .news-card.lead {{
            background: #16213a;
            border-color: #3b4f78;
        }}

        .news-root .news-card.lead .card-title {{
            font-size: 1.55rem;
            line-height: 1.22;
        }}

        /* Portrait Mode Layout (800x1280 stacked Markets & World feeds) */
        .news-root.portrait header {{
            padding: 10px 16px;
        }}

        .news-root.portrait .brand {{
            gap: 10px;
        }}

        .news-root.portrait .brand-title {{
            font-size: 1.05rem;
            letter-spacing: 1px;
        }}

        .news-root.portrait .brand-sub {{
            display: none;
        }}

        .news-root.portrait .clock-container {{
            gap: 10px;
        }}

        .news-root.portrait .clock {{
            font-size: 1.15rem;
        }}

        .news-root.portrait .date-badge {{
            font-size: 0.82rem;
        }}

        .news-root.portrait .indices-bar {{
            height: 40px;
        }}

        .news-root.portrait main {{
            flex-direction: column;
        }}

        .news-root.portrait main {{
            gap: 14px;
            background: #000;
        }}

        .news-root.portrait .column {{
            border-right: none;
            background: var(--bg-color);
        }}

        .news-root.portrait .column-header {{
            padding: 8px 16px;
        }}

        .news-root.portrait .scroll-viewport {{
            padding: 12px 16px;
        }}

        .news-root.portrait .cards-track {{
            gap: 12px;
        }}

        .news-root.portrait .news-card {{
            padding: 13px 16px;
        }}

        .news-root.portrait .card-title {{
            font-size: 1.3rem;
        }}

        .news-root.portrait .card-desc {{
            font-size: 1rem;
        }}
    </style>
    <!-- Ha-catt fix to maintain DashCast keep-alive natively -->
    <script src="/ha-catt-fix.js"></script>
</head>
<body>
    <!-- DashCast background video keep-alive -->
    <video autoplay loop muted playsinline style="position:absolute; width:1px; height:1px; opacity:0; z-index:-1;">
        <source src="https://storage.googleapis.com/gtv-videos-bucket/sample/ForBiggerBlazes.mp4" type="video/mp4">
    </video>

    <div class="{root_cls}">
    <header>
        <div class="brand">
            <div class="live-dot"></div>
            <div class="brand-title">LUNA GLOBAL INTELLIGENCE</div>
            <div class="brand-sub">MARKETS & WORLD DESK</div>
        </div>
        <div class="clock-container">
            <div class="date-badge" id="live-date">--</div>
            <div class="clock" id="live-clock">--:--:-- ET</div>
        </div>
    </header>

    <div class="indices-bar">
        <div class="ticker-header-badge">
            <span class="badge-dot"></span>
            <span>INDEXES</span>
        </div>
        <div class="ticker-viewport">
            <div class="ticker-track" id="ticker-track">
                {indexes_cards}
                {indexes_cards}
            </div>
        </div>
    </div>

    <main>
        <!-- Left: Markets -->
        <section class="column" style="--accent: var(--market-accent)">
            <div class="column-header">
                <div class="col-title markets">
                    <span>📈</span> MARKETS & FINANCE
                </div>
                <div class="col-count" id="count-markets">{len(markets)} HEADLINES</div>
            </div>
            <div class="scroll-viewport" id="viewport-markets">
                <div class="cards-track" id="track-markets">
                    {markets_cards}
                </div>
            </div>
        </section>

        <!-- Right: World -->
        <section class="column" style="--accent: var(--world-accent)">
            <div class="column-header">
                <div class="col-title world">
                    <span>🌍</span> WORLD & GEOPOLITICS
                </div>
                <div class="col-count" id="count-world">{len(world)} HEADLINES</div>
            </div>
            <div class="scroll-viewport" id="viewport-world">
                <div class="cards-track" id="track-world">
                    {world_cards}
                </div>
            </div>
        </section>
    </main>
    </div>

    <script>
        // 1. Live Digital Clock (Eastern)
        function updateClock() {{
            const now = new Date();
            const timeStr = now.toLocaleTimeString('en-US', {{
                timeZone: 'America/New_York',
                hour: '2-digit',
                minute: '2-digit',
                second: '2-digit',
                hour12: true,
                timeZoneName: 'short'
            }});
            const dateStr = now.toLocaleDateString('en-US', {{
                timeZone: 'America/New_York',
                weekday: 'short',
                month: 'short',
                day: 'numeric'
            }});
            document.getElementById('live-clock').textContent = timeStr;
            document.getElementById('live-date').textContent = dateStr;
        }}
        setInterval(updateClock, 1000);
        updateClock();

        // 2. Relative times, kept current between data refreshes
        function updateAges() {{
            const now = Date.now() / 1000;
            document.querySelectorAll('.card-time[data-ts]').forEach(el => {{
                const mins = Math.floor((now - Number(el.dataset.ts)) / 60);
                const text = mins < 1 ? 'Just now'
                    : mins < 60 ? mins + 'm ago'
                    : mins < 1440 ? Math.floor(mins / 60) + 'h ago'
                    : Math.floor(mins / 1440) + 'd ago';
                if (el.textContent !== text) el.textContent = text;
            }});
        }}
        setInterval(updateAges, 30000);

        // 3. Continuous glide. A transform animation runs on the compositor with
        // sub-pixel steps, so it stays smooth on the display's slow CPU.
        // Speeds differ clearly so the panels read as two separate lists.
        const PX_PER_SECOND = {{ markets: 28, world: 20 }};
        const pending = {{}};

        function setupScroller(name) {{
            const viewport = document.getElementById('viewport-' + name);
            const track = document.getElementById('track-' + name);
            const gapPx = parseFloat(getComputedStyle(track).rowGap) || 16;
            const reel = document.createElement('div');
            reel.className = 'reel';
            track.parentNode.insertBefore(reel, track);
            const clone = track.cloneNode(true);
            clone.removeAttribute('id');
            clone.style.marginTop = gapPx + 'px';
            reel.append(track, clone);

            let anim = null;
            let distance = 0;
            let staged = null;

            // Load new headlines into the copy while it is still off screen, so they
            // glide in from below rather than changing under the reader.
            function stage() {{
                if (!pending[name] || staged) return;
                const pos = anim ? anim.effect.getComputedTiming().progress * distance : 0;
                if (anim && pos + viewport.clientHeight >= distance) return;
                staged = pending[name];
                delete pending[name];
                clone.innerHTML = staged.cards;
                updateAges();
            }}

            function run() {{
                if (staged) {{
                    track.innerHTML = staged.cards;
                    document.getElementById('count-' + name).textContent = staged.count;
                    staged = null;
                    updateAges();
                }}
                if (anim) anim.cancel();
                anim = null;
                const fits = track.offsetHeight <= viewport.clientHeight;
                clone.style.display = fits ? 'none' : '';
                if (fits) {{
                    stage();
                    setTimeout(run, 5000);
                    return;
                }}
                distance = track.offsetHeight + gapPx;
                anim = reel.animate(
                    [{{ transform: 'translate3d(0, 0, 0)' }},
                     {{ transform: 'translate3d(0, ' + -distance + 'px, 0)' }}],
                    {{ duration: distance / PX_PER_SECOND[name] * 1000, easing: 'linear', fill: 'forwards' }}
                );
                anim.onfinish = run;
            }}

            run();
            setInterval(stage, 1000);
        }}

        window.addEventListener('load', () => {{
            updateAges();
            setupScroller('markets');
            setupScroller('world');
        }});

        // 4. In-place refresh: re-read this page every 60s and lift out the new content
        setInterval(() => {{
            fetch(window.location.pathname + '?t=' + Date.now(), {{ cache: 'no-store' }})
                .then(r => {{
                    if (!r.ok) throw new Error(r.status);
                    return r.text();
                }})
                .then(text => {{
                    const doc = new DOMParser().parseFromString(text, 'text/html');
                    for (const name of ['markets', 'world']) {{
                        const track = doc.getElementById('track-' + name);
                        if (track && track.children.length) {{
                            pending[name] = {{
                                cards: track.innerHTML,
                                count: doc.getElementById('count-' + name).textContent
                            }};
                        }}
                    }}
                    const ticker = doc.getElementById('ticker-track');
                    if (ticker && ticker.children.length) {{
                        document.getElementById('ticker-track').innerHTML = ticker.innerHTML;
                    }}
                }})
                .catch(() => {{}});
        }}, 60000);
    </script>
</body>
</html>
"""

def write_atomic(path, content):
    """Replace the file in one step so the display never fetches a partial page."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)

def fetch_and_generate(rotate=90):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Fetching RSS feeds & market indexes...")
    all_raw = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(parse_single_feed, cfg) for cfg in FEEDS]
        for f in concurrent.futures.as_completed(futures):
            try:
                all_raw.extend(f.result())
            except Exception:
                pass

    stories = merge_stories(all_raw)
    markets = select_panel(stories, "markets")
    world = select_panel(stories, "world")
    if not markets and not world and os.path.exists(OUTPUT_HTML):
        print("WARNING: no headlines from any feed; keeping the previous dashboard.")
        return

    indexes = fetch_indexes()

    now_dt = datetime.now().astimezone()
    gen_time_str = now_dt.strftime("%I:%M %p %Z")

    data = {
        "updated_ts": time.time(),
        "updated_str": gen_time_str,
        "indexes": indexes,
        "markets_count": len(markets),
        "world_count": len(world),
        "markets": markets,
        "world": world
    }

    write_atomic(OUTPUT_JSON, json.dumps(data, indent=2))

    html_content = build_dashboard_html(markets, world, gen_time_str, indexes, rotate=rotate)
    write_atomic(OUTPUT_HTML, html_content)

    print(f"Successfully generated {OUTPUT_HTML} ({len(indexes)} indexes, {len(markets)} market, {len(world)} world items, rotate={rotate}deg).")

def main():
    parser = argparse.ArgumentParser(description="Fetch market and world news RSS feeds.")
    parser.add_argument("--daemon", action="store_true", help="Run continuously in background.")
    parser.add_argument("--interval", type=int, default=300, help="Refresh interval in seconds (default: 300).")
    parser.add_argument("--rotate", type=int, default=90, help="Rotate news dashboard output in degrees (0, 90, 180, 270, or -90). Default: 90 (portrait).")
    args = parser.parse_args()

    if not args.daemon:
        fetch_and_generate(rotate=args.rotate)
    else:
        print(f"Starting news generator daemon (refreshing every {args.interval}s, rotate={args.rotate}deg)...")
        while True:
            try:
                fetch_and_generate(rotate=args.rotate)
            except Exception as e:
                print(f"Error in fetch cycle: {e}")
            time.sleep(args.interval)

if __name__ == "__main__":
    main()
