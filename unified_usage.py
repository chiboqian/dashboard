#!/usr/bin/env python3
import concurrent.futures
import html
import json
import os
from datetime import datetime, timedelta, timezone

from market_indexes import fetch_indexes


def fmt_local_dt(dt):
    hour_12 = dt.hour % 12
    if hour_12 == 0:
        hour_12 = 12
    am_pm = "am" if dt.hour < 12 else "pm"
    return f"{dt.strftime('%b')} {dt.day}, {hour_12}:{dt.minute:02d}{am_pm}"


def fmt_local_time(dt):
    hour_12 = dt.hour % 12
    if hour_12 == 0:
        hour_12 = 12
    am_pm = "am" if dt.hour < 12 else "pm"
    return f"{hour_12}:{dt.minute:02d}{am_pm}"


def fmt_count(n):
    if n >= 1_000_000:
        val = n / 1_000_000
        return f"{val:.0f}M" if val.is_integer() else f"{val:.1f}M"
    if n >= 1_000:
        val = n / 1_000
        return f"{val:.0f}K" if val >= 100 or val.is_integer() else f"{val:.1f}K"
    return str(int(n))


def fmt_bytes(b):
    if b >= 1024 ** 3:
        val = b / (1024 ** 3)
        return f"{val:.0f}GB" if val.is_integer() else f"{val:.2f}GB"
    if b >= 1024 ** 2:
        val = b / (1024 ** 2)
        return f"{val:.0f}MB" if val >= 100 else f"{val:.1f}MB"
    if b >= 1024:
        return f"{b / 1024:.0f}KB"
    return f"{int(b)}B"


def status_level(pct):
    if pct >= 85:
        return "crit"
    if pct >= 60:
        return "warn"
    return "ok"


def get_cloudflare_usage():
    storage_data = []
    ops_data = []
    resets_meta = {}
    env_vars = {}
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")) as f:
            for line in f:
                if "=" in line and not line.startswith("#"):
                    k, v = line.strip().split("=", 1)
                    env_vars[k] = v
    except FileNotFoundError:
        pass

    account_id = env_vars.get("CLOUDFLARE_ACCOUNT_ID")
    api_token = env_vars.get("CLOUDFLARE_API_TOKEN")
    d1_id = env_vars.get("CLOUDFLARE_D1_DATABASE_ID")
    bucket = env_vars.get("R2_BUCKET_NAME")

    # Free Tier Limits
    D1_CAPACITY_BYTES = 5 * 1024 ** 3   # 5 GB
    R2_CAPACITY_BYTES = 10 * 1024 ** 3  # 10 GB
    D1_READS_LIMIT = 5_000_000
    D1_WRITES_LIMIT = 100_000
    R2_CLASS_A_LIMIT = 1_000_000
    R2_CLASS_B_LIMIT = 10_000_000

    if not account_id or not api_token:
        return [], resets_meta

    import requests

    # Fetch D1 Size using token that has D1 permissions
    if d1_id:
        old_token = api_token
        try:
            # .env of the trading repo, whose CLOUDFLARE_API_TOKEN has D1 permissions
            with open(env_vars["TRADING_ENV_FILE"]) as f:
                for line in f:
                    if line.startswith("CLOUDFLARE_API_TOKEN="):
                        old_token = line.strip().split("=", 1)[1]
        except Exception:
            pass

        headers = {"Authorization": f"Bearer {old_token}", "Content-Type": "application/json"}
        try:
            res = requests.get(
                f"https://api.cloudflare.com/client/v4/accounts/{account_id}/d1/database/{d1_id}",
                headers=headers,
                timeout=15,
            )
            if res.status_code == 200:
                d1_size = res.json()["result"]["file_size"]
                d1_name = res.json()["result"]["name"]
                used_pct = (d1_size / D1_CAPACITY_BYTES) * 100
                storage_data.append({
                    "label": "D1 Storage",
                    "tag": d1_name,
                    "pct": round(used_pct, 1),
                    "pct_str": f"{used_pct:.1f}%",
                    "detail": f"{fmt_bytes(d1_size)} / 5GB",
                    "level": status_level(used_pct),
                })
        except Exception:
            pass

    # Fetch R2 Size via boto3
    if bucket and env_vars.get("R2_ACCESS_KEY_ID") and env_vars.get("R2_SECRET_ACCESS_KEY"):
        try:
            import boto3
            s3 = boto3.client(
                "s3",
                endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
                aws_access_key_id=env_vars.get("R2_ACCESS_KEY_ID"),
                aws_secret_access_key=env_vars.get("R2_SECRET_ACCESS_KEY"),
                region_name="auto",
            )
            total_bytes = 0
            paginator = s3.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=bucket):
                total_bytes += sum(obj["Size"] for obj in page.get("Contents", []))
            used_pct = (total_bytes / R2_CAPACITY_BYTES) * 100
            storage_data.append({
                "label": "R2 Storage",
                "tag": bucket,
                "pct": round(used_pct, 1),
                "pct_str": f"{used_pct:.1f}%",
                "detail": f"{fmt_bytes(total_bytes)} / 10GB",
                "level": status_level(used_pct),
            })
        except Exception:
            pass

    # Fetch Operations via GraphQL
    try:
        now_utc = datetime.now(timezone.utc)
        start_of_day = now_utc.replace(hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
        start_of_month = now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Calculate exact reset times in local timezone
        next_midnight_utc = (now_utc + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        next_midnight_local = next_midnight_utc.astimezone()

        if now_utc.month == 12:
            next_month_utc = now_utc.replace(year=now_utc.year + 1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        else:
            next_month_utc = now_utc.replace(month=now_utc.month + 1, day=1, hour=0, minute=0, second=0, microsecond=0)
        next_month_local = next_month_utc.astimezone()

        resets_meta["d1_reset"] = fmt_local_time(next_midnight_local)
        resets_meta["r2_reset"] = fmt_local_dt(next_month_local)

        q = """
        query {
          viewer {
            accounts(filter: { accountTag: "%s" }) {
              d1AnalyticsAdaptiveGroups(limit: 10, filter: {datetime_geq: "%s"}) {
                sum { rowsRead rowsWritten }
              }
              r2OperationsAdaptiveGroups(limit: 20, filter: {datetime_geq: "%s"}) {
                sum { requests }
                dimensions { actionType }
              }
            }
          }
        }
        """ % (account_id, start_of_day, start_of_month)

        res = requests.post(
            "https://api.cloudflare.com/client/v4/graphql",
            json={"query": q},
            headers={"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"},
            timeout=15,
        )
        resp_json = res.json()
        if res.status_code == 200 and not resp_json.get("errors"):
            acct_data = resp_json["data"]["viewer"]["accounts"][0]

            # D1 Ops
            d1_data = acct_data.get("d1AnalyticsAdaptiveGroups", [])
            d1_reads = sum(d["sum"].get("rowsRead", 0) for d in d1_data) if d1_data else 0
            d1_writes = sum(d["sum"].get("rowsWritten", 0) for d in d1_data) if d1_data else 0

            d1_read_pct = (d1_reads / D1_READS_LIMIT) * 100
            d1_write_pct = (d1_writes / D1_WRITES_LIMIT) * 100

            ops_data.append({
                "label": "D1 Reads",
                "tag": "DAILY",
                "pct": round(d1_read_pct, 1),
                "pct_str": f"{d1_read_pct:.1f}%",
                "detail": f"{fmt_count(d1_reads)} / 5M",
                "level": status_level(d1_read_pct),
            })
            ops_data.append({
                "label": "D1 Writes",
                "tag": "DAILY",
                "pct": round(d1_write_pct, 1),
                "pct_str": f"{d1_write_pct:.1f}%",
                "detail": f"{fmt_count(d1_writes)} / 100K",
                "level": status_level(d1_write_pct),
            })

            # R2 Ops
            r2_data = acct_data.get("r2OperationsAdaptiveGroups", [])
            class_a_types = {"PutObject", "CopyObject", "CreateMultipartUpload", "CompleteMultipartUpload", "UploadPart", "UploadPartCopy", "ListBuckets", "ListObjects", "ListMultipartUploads"}
            class_b_types = {"GetObject", "HeadObject", "HeadBucket"}

            r2_class_a = sum(d["sum"]["requests"] for d in r2_data if d["dimensions"]["actionType"] in class_a_types)
            r2_class_b = sum(d["sum"]["requests"] for d in r2_data if d["dimensions"]["actionType"] in class_b_types)

            a_pct = (r2_class_a / R2_CLASS_A_LIMIT) * 100
            b_pct = (r2_class_b / R2_CLASS_B_LIMIT) * 100

            ops_data.append({
                "label": "R2 Class A",
                "tag": "MONTHLY",
                "pct": round(a_pct, 1),
                "pct_str": f"{a_pct:.1f}%",
                "detail": f"{fmt_count(r2_class_a)} / 1M",
                "level": status_level(a_pct),
            })
            ops_data.append({
                "label": "R2 Class B",
                "tag": "MONTHLY",
                "pct": round(b_pct, 1),
                "pct_str": f"{b_pct:.1f}%",
                "detail": f"{fmt_count(r2_class_b)} / 10M",
                "level": status_level(b_pct),
            })
    except Exception:
        pass

    return ops_data + storage_data, resets_meta


def render_cards_html(metrics):
    cards = []
    for m in metrics:
        pct = min(max(float(m["pct"]), 0.0), 100.0)
        bar_style = f"width: {pct:.1f}%;"
        if pct > 0:
            bar_style += " min-width: 3px;"
        cards.append(
            f"        <div class='card level-{m['level']}'>\n"
            f"            <div class='card-body'>\n"
            f"                <div class='card-top'>\n"
            f"                    <span class='card-label'>{html.escape(m['label'])}</span>\n"
            f"                    <span class='card-tag'>{html.escape(m['tag'])}</span>\n"
            f"                </div>\n"
            f"                <div class='card-mid'>\n"
            f"                    <span class='card-detail'>{html.escape(m['detail'])}</span>\n"
            f"                    <span class='card-pct'>{html.escape(m['pct_str'])}</span>\n"
            f"                </div>\n"
            f"            </div>\n"
            f"            <div class='bar-track'><div class='bar-fill' style='{bar_style}'></div></div>\n"
            f"        </div>"
        )
    return "\n".join(cards)


def render_indexes_html(indexes):
    if not indexes:
        return ""
    cards = []
    for idx in indexes:
        direction = html.escape(idx.get("direction", "flat"))
        arrow = html.escape(idx.get("arrow", "―"))
        symbol = html.escape(idx.get("symbol", ""))
        cards.append(
            f"                <div class='index-card {direction}' data-symbol='{symbol}'>"
            f"<span class='index-name'>{html.escape(idx['name'])}</span>"
            f"<span class='index-price'>{html.escape(idx['price_str'])}</span>"
            f"<span class='index-change {direction}'>"
            f"<span class='index-arrow'>{arrow}</span>"
            f"<span class='index-delta'>{html.escape(idx['change_str'])} ({html.escape(idx['pct_str'])})</span>"
            f"</span>"
            f"</div>"
        )
    return "\n".join(cards)


def build_reset_summary(resets_meta):
    parts = []
    if resets_meta.get("d1_reset"):
        parts.append(f"D1 resets {resets_meta['d1_reset']}")
    if resets_meta.get("r2_reset"):
        parts.append(f"R2 resets {resets_meta['r2_reset']}")
    return " · ".join(parts)


def write_atomic(path, content):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Generate a Cloudflare usage and market indexes report.")
    parser.add_argument("-o", "--output", default="output/usage_report.html", help="Output file path (default: output/usage_report.html)")
    parser.add_argument("-q", "--quiet", action="store_true", help="Do not print to console")
    parser.add_argument("--no-file", action="store_true", help="Do not save the report to a file")
    args = parser.parse_args()

    if not args.quiet:
        print("Fetching Cloudflare usage and market index quotes...\n")

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        cf_fut = executor.submit(get_cloudflare_usage)
        idx_fut = executor.submit(fetch_indexes)
        metrics, resets_meta = cf_fut.result()
        indexes = idx_fut.result()

    output_file = args.output
    if output_file == "usage_report.txt":
        output_file = "output/usage_report.html"
    out_dir = os.path.dirname(output_file)
    data_file = os.path.join(out_dir if out_dir else ".", "usage_data.json")

    if not metrics and os.path.exists(data_file):
        try:
            with open(data_file, "r", encoding="utf-8") as f:
                prev = json.load(f)
            if isinstance(prev.get("metrics"), list) and prev["metrics"]:
                metrics = prev["metrics"]
            if not resets_meta and prev.get("reset_summary"):
                resets_meta["_cached_summary"] = prev["reset_summary"]
        except Exception:
            pass

    fetch_time = fmt_local_dt(datetime.now().astimezone())
    reset_summary = resets_meta.get("_cached_summary") or build_reset_summary(resets_meta)
    cols = max(len(metrics), 1) if metrics else 6
    cards_html = render_cards_html(metrics)
    indexes_cards = render_indexes_html(indexes)
    ticker_duration = max(40, round(len(indexes) * 4.5)) if indexes else 90
    indices_bar_style = "" if indexes else " style='display: none;'"

    payload = {
        "fetch_time": fetch_time,
        "reset_summary": reset_summary,
        "metrics": metrics,
        "indexes": indexes,
    }

    report_text = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset='utf-8'>
    <style>
        :root {{
            --bg: #0f1218;
            --card-bg: #171c26;
            --border: #262e3d;
            --text: #f1f5f9;
            --muted: #94a3b8;
            --ok: #22c55e;
            --warn: #f59e0b;
            --crit: #ef4444;
            --accent: #f38020;
        }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        html, body {{
            width: 100%;
            height: 100%;
            background: var(--bg);
            color: var(--text);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Consolas, monospace;
            overflow: hidden;
        }}
        .page {{
            display: flex;
            flex-direction: column;
            width: 100%;
            height: 100%;
            overflow: hidden;
        }}
        .shell {{
            display: flex;
            flex-direction: column;
            width: 100%;
            flex: 1 1 auto;
            min-height: 0;
            padding: 6px 14px 8px 14px;
            gap: 6px;
        }}
        .header-bar {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 12px;
            flex: 0 0 auto;
            min-height: 20px;
        }}
        .header-left {{
            display: flex;
            align-items: center;
            gap: 10px;
            min-width: 0;
        }}
        .title {{
            font-size: clamp(14px, 1.3vw, 18px);
            font-weight: 700;
            letter-spacing: 0.08em;
            color: var(--accent);
            white-space: nowrap;
        }}
        .resets {{
            font-size: clamp(12px, 1.1vw, 15px);
            color: var(--muted);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}
        .updated {{
            font-size: clamp(12px, 1.1vw, 15px);
            color: var(--muted);
            font-variant-numeric: tabular-nums;
            white-space: nowrap;
        }}
        .grid {{
            display: grid;
            grid-template-columns: repeat({cols}, minmax(0, 1fr));
            gap: 8px;
            flex: 1 1 auto;
            min-height: 0;
        }}
        .card {{
            background: var(--card-bg);
            border: 1px solid var(--border);
            border-radius: 6px;
            padding: 7px 10px;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            gap: 5px;
            min-width: 0;
            min-height: 0;
        }}
        .card-body {{
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            gap: 4px;
            flex: 1 1 auto;
            min-width: 0;
        }}
        .card-top {{
            display: flex;
            align-items: baseline;
            justify-content: space-between;
            gap: 6px;
            min-width: 0;
        }}
        .card-label {{
            font-size: clamp(13px, 1.15vw, 17px);
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.04em;
            color: #e2e8f0;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}
        .card-tag {{
            font-size: clamp(11px, 0.9vw, 13px);
            color: var(--muted);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
            max-width: 48%;
        }}
        .card-mid {{
            display: flex;
            flex-direction: row-reverse;
            align-items: baseline;
            justify-content: space-between;
            gap: 6px;
            font-variant-numeric: tabular-nums;
            min-width: 0;
        }}
        .card-pct {{
            font-size: clamp(22px, min(2.4vw, 24vh), 34px);
            font-weight: 800;
            line-height: 1.05;
            white-space: nowrap;
        }}
        .card-detail {{
            font-size: clamp(12.5px, 1.05vw, 15px);
            color: #cbd5e1;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}
        .level-ok .card-pct {{ color: var(--text); }}
        .level-warn .card-pct {{ color: var(--warn); }}
        .level-crit .card-pct {{ color: var(--crit); }}
        .level-warn {{ border-color: rgba(245, 158, 11, 0.45); }}
        .level-crit {{ border-color: rgba(239, 68, 68, 0.65); }}
        .bar-track {{
            width: 100%;
            height: 6px;
            background: #262e3d;
            border-radius: 3px;
            overflow: hidden;
            flex: 0 0 auto;
        }}
        .bar-fill {{
            height: 100%;
            border-radius: 3px;
            transition: width 0.4s ease;
        }}
        .level-ok .bar-fill {{ background: var(--ok); }}
        .level-warn .bar-fill {{ background: var(--warn); }}
        .level-crit .bar-fill {{ background: var(--crit); }}

        /* Market Indexes Scrolling Ticker Strip */
        @keyframes pulse {{
            0% {{ transform: scale(0.95); opacity: 0.7; }}
            50% {{ transform: scale(1.15); opacity: 1; }}
            100% {{ transform: scale(0.95); opacity: 0.7; }}
        }}
        @keyframes ticker-slide {{
            0% {{ transform: translate3d(0, 0, 0); }}
            100% {{ transform: translate3d(-50%, 0, 0); }}
        }}
        .indices-bar {{
            display: flex;
            align-items: center;
            background: #090d16;
            border-top: 1px solid var(--border);
            height: 50px;
            flex: 0 0 auto;
            overflow: hidden;
            position: relative;
        }}
        .ticker-header-badge {{
            display: flex;
            align-items: center;
            gap: 8px;
            background: #0f172a;
            border-right: 2px solid #1a2234;
            padding: 0 16px;
            height: 100%;
            font-size: 15px;
            font-weight: 800;
            letter-spacing: 1.4px;
            color: #38bdf8;
            text-transform: uppercase;
            flex-shrink: 0;
            z-index: 10;
            box-shadow: 4px 0 12px rgba(0, 0, 0, 0.4);
        }}
        .badge-dot {{
            width: 9px;
            height: 9px;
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
        .index-card {{
            display: inline-flex;
            align-items: center;
            gap: 10px;
            background: rgba(15, 23, 42, 0.75);
            border: 1px solid rgba(38, 51, 74, 0.95);
            border-radius: 7px;
            padding: 5px 14px;
            margin-right: 12px;
            white-space: nowrap;
            user-select: none;
        }}
        .index-name {{
            font-size: 15.5px;
            font-weight: 800;
            letter-spacing: 0.5px;
            color: #cbd5e1;
            text-transform: uppercase;
        }}
        .index-price {{
            font-family: "SF Mono", Monaco, Consolas, monospace;
            font-size: 18.5px;
            font-weight: 700;
            color: #f8fafc;
            letter-spacing: 0.2px;
        }}
        .index-change {{
            display: inline-flex;
            align-items: center;
            gap: 4px;
            font-family: "SF Mono", Monaco, Consolas, monospace;
            font-size: 16.5px;
            font-weight: 700;
        }}
        .index-change.up {{ color: #10b981; }}
        .index-change.down {{ color: #f43f5e; }}
        .index-change.flat {{ color: #94a3b8; }}
        .index-arrow {{
            font-size: 13.5px;
            line-height: 1;
        }}

        /* Portrait width (e.g. 800px rotated portrait display: 3x2 card grid) */
        @media (max-width: 1000px) {{
            .grid {{ grid-template-columns: repeat(3, minmax(0, 1fr)); grid-template-rows: repeat(2, minmax(0, 1fr)); }}
        }}

        /* Compact bottom strip (e.g. 800x217 portrait 83:17 or 1280x136 landscape 83:17) */
        @media (max-height: 250px) {{
            .shell {{ padding: 5px 10px 6px 10px; gap: 5px; }}
            .header-bar {{ min-height: 19px; gap: 10px; }}
            .title {{ font-size: 15px; }}
            .resets, .updated {{ font-size: 13px; }}
            .grid {{ gap: 6px; }}
            .card {{ padding: 5px 10px; gap: 4px; border-radius: 6px; }}
            .card-body {{
                display: grid;
                grid-template-columns: minmax(0, 1fr) auto;
                grid-template-rows: auto auto;
                column-gap: 8px;
                row-gap: 1px;
                align-items: center;
            }}
            .card-top, .card-mid {{ display: contents; }}
            .card-tag {{ display: none; }}
            .card-label {{
                grid-column: 1;
                grid-row: 1;
                align-self: end;
                font-size: 14.5px;
                font-weight: 700;
                letter-spacing: 0.03em;
                line-height: 1.2;
            }}
            .card-detail {{
                grid-column: 1;
                grid-row: 2;
                align-self: start;
                font-size: 13px;
                font-weight: 500;
                color: #94a3b8;
                line-height: 1.2;
            }}
            .card-pct {{
                grid-column: 2;
                grid-row: 1 / span 2;
                align-self: center;
                font-size: 22px;
                font-weight: 800;
                line-height: 1;
                font-variant-numeric: tabular-nums;
            }}
            .bar-track {{ height: 5px; }}
            .indices-bar {{ height: 48px; }}
            .index-name {{ font-size: 15px; }}
            .index-price {{ font-size: 18px; }}
            .index-change {{ font-size: 16px; }}
        }}

        /* Landscape bottom strip (e.g. 1280x136 landscape 83:17) */
        @media (max-height: 155px) {{
            .shell {{ padding: 4px 10px 5px 10px; gap: 4px; }}
            .header-bar {{ min-height: 17px; }}
            .title {{ font-size: 13.5px; }}
            .resets, .updated {{ font-size: 12px; }}
            .card {{ padding: 4px 9px; gap: 4px; }}
            .card-label {{ font-size: 13.5px; }}
            .card-detail {{ font-size: 12px; }}
            .card-pct {{ font-size: 20px; }}
            .indices-bar {{ height: 44px; }}
            .ticker-header-badge {{ padding: 0 14px; font-size: 14px; }}
            .index-card {{ padding: 4px 12px; margin-right: 10px; gap: 9px; }}
            .index-name {{ font-size: 14px; }}
            .index-price {{ font-size: 16.5px; }}
            .index-change {{ font-size: 15px; }}
        }}

        /* Square or narrow/tall panes (e.g. --video split or standalone window: 2x3 card grid) */
        @media (max-aspect-ratio: 2/1) and (min-height: 251px) {{
            .shell {{ padding: 10px 14px; gap: 10px; }}
            .grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); grid-template-rows: repeat(3, minmax(0, 1fr)); gap: 10px; }}
            .title {{ font-size: clamp(15px, 3.0vw, 22px); }}
            .resets, .updated {{ font-size: clamp(13px, 2.2vw, 16px); }}
            .card {{ padding: 10px 12px; }}
            .card-label {{ font-size: clamp(14px, 2.5vw, 18px); }}
            .card-tag {{ font-size: clamp(11px, 1.9vw, 14px); }}
            .card-pct {{ font-size: clamp(24px, 5.0vw, 36px); }}
            .card-detail {{ font-size: clamp(13px, 2.2vw, 16px); }}
        }}
    </style>
</head>
<body>
    <div class='page'>
        <div class='shell'>
            <div class='header-bar'>
                <div class='header-left'>
                    <span class='title'>CLOUDFLARE USAGE</span>
                    <span class='resets' id='cf-resets'>{html.escape(reset_summary)}</span>
                </div>
                <div class='updated' id='cf-updated'>Updated {html.escape(fetch_time)}</div>
            </div>
            <div class='grid' id='cf-grid'>
{cards_html}
            </div>
        </div>
        <div class='indices-bar' id='indices-bar'{indices_bar_style}>
            <div class='ticker-header-badge'>
                <span class='badge-dot'></span>
                <span>INDEXES</span>
            </div>
            <div class='ticker-viewport'>
                <div class='ticker-track' id='ticker-track'>
{indexes_cards}
{indexes_cards}
                </div>
            </div>
        </div>
    </div>
    <script>
        function esc(s) {{
            return String(s).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
        }}
        function buildIndexCards(indexes) {{
            return indexes.map(idx => {{
                const dir = esc(idx.direction || 'flat');
                const arrow = esc(idx.arrow || '―');
                const sym = esc(idx.symbol || '');
                return `<div class='index-card ${{dir}}' data-symbol='${{sym}}'>` +
                    `<span class='index-name'>${{esc(idx.name)}}</span>` +
                    `<span class='index-price'>${{esc(idx.price_str)}}</span>` +
                    `<span class='index-change ${{dir}}'>` +
                        `<span class='index-arrow'>${{arrow}}</span>` +
                        `<span class='index-delta'>${{esc(idx.change_str)}} (${{esc(idx.pct_str)}})</span>` +
                    `</span>` +
                `</div>`;
            }}).join('');
        }}
        function updateIndexCardEl(cardEl, idx) {{
            const dir = idx.direction || 'flat';
            cardEl.className = 'index-card ' + dir;
            const priceEl = cardEl.querySelector('.index-price');
            const chgEl = cardEl.querySelector('.index-change');
            const arrowEl = cardEl.querySelector('.index-arrow');
            const deltaEl = cardEl.querySelector('.index-delta');
            if (priceEl) priceEl.textContent = idx.price_str || '';
            if (chgEl) chgEl.className = 'index-change ' + dir;
            if (arrowEl) arrowEl.textContent = idx.arrow || '―';
            if (deltaEl) deltaEl.textContent = `${{idx.change_str || ''}} (${{idx.pct_str || ''}})`;
        }}
        function renderIndexes(indexes) {{
            if (!Array.isArray(indexes) || indexes.length === 0) return;
            const barEl = document.getElementById('indices-bar');
            const trackEl = document.getElementById('ticker-track');
            if (!barEl || !trackEl) return;
            barEl.style.display = '';

            const cards = trackEl.querySelectorAll('.index-card');
            const n = indexes.length;
            let sameOrder = cards.length === n * 2;
            if (sameOrder) {{
                for (let i = 0; i < n; i++) {{
                    if (cards[i].getAttribute('data-symbol') !== String(indexes[i].symbol || '')) {{
                        sameOrder = false;
                        break;
                    }}
                }}
            }}
            if (sameOrder) {{
                for (let i = 0; i < n; i++) {{
                    updateIndexCardEl(cards[i], indexes[i]);
                    updateIndexCardEl(cards[i + n], indexes[i]);
                }}
            }} else {{
                const half = buildIndexCards(indexes);
                trackEl.innerHTML = half + half;
                trackEl.style.animationDuration = Math.max(40, Math.round(n * 4.5)) + 's';
            }}
        }}
        function renderData(d) {{
            if (!d) return;
            if (Array.isArray(d.metrics) && d.metrics.length > 0) {{
                const resetsEl = document.getElementById('cf-resets');
                const updatedEl = document.getElementById('cf-updated');
                const gridEl = document.getElementById('cf-grid');
                if (resetsEl) resetsEl.textContent = d.reset_summary || '';
                if (updatedEl) updatedEl.textContent = 'Updated ' + (d.fetch_time || '');
                if (gridEl) {{
                    gridEl.innerHTML = d.metrics.map(m => {{
                        const pct = Math.min(Math.max(Number(m.pct) || 0, 0), 100);
                        const minW = pct > 0 ? ' min-width: 3px;' : '';
                        return `
                            <div class='card level-${{esc(m.level || 'ok')}}'>
                                <div class='card-body'>
                                    <div class='card-top'>
                                        <span class='card-label'>${{esc(m.label)}}</span>
                                        <span class='card-tag'>${{esc(m.tag)}}</span>
                                    </div>
                                    <div class='card-mid'>
                                        <span class='card-detail'>${{esc(m.detail)}}</span>
                                        <span class='card-pct'>${{esc(m.pct_str)}}</span>
                                    </div>
                                </div>
                                <div class='bar-track'><div class='bar-fill' style='width: ${{pct.toFixed(1)}}%;${{minW}}'></div></div>
                            </div>`;
                    }}).join('');
                }}
            }}
            if (Array.isArray(d.indexes) && d.indexes.length > 0) {{
                renderIndexes(d.indexes);
            }}
        }}
        setInterval(() => {{
            fetch('usage_data.json?t=' + Date.now(), {{ cache: 'no-store' }})
                .then(r => r.ok ? r.json() : null)
                .then(d => renderData(d))
                .catch(() => {{}});
        }}, 60000);
    </script>
</body>
</html>"""

    if not args.quiet:
        print(f"HTML report generated successfully ({len(metrics)} Cloudflare metrics, {len(indexes)} market indexes).")

    if not args.no_file and args.output:
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        try:
            write_atomic(output_file, report_text + "\n")
            write_atomic(data_file, json.dumps(payload, indent=2) + "\n")
            if not args.quiet:
                print(f"\nReport successfully saved to: {output_file}")
        except Exception as e:
            if not args.quiet:
                print(f"\nError saving to {output_file}: {e}")


if __name__ == "__main__":
    main()
