#!/bin/bash
# Navigate to the reporting directory
cd "$(dirname "$(readlink -f "$0")")"

# Ensure output and logs directories exist
mkdir -p output logs

# Ensure user binaries (~/.local/bin for claude, agy) and project venv are in PATH
export PATH="$HOME/.local/bin:$PWD/venv/bin:$PATH"

# Parse arguments (default: portrait 90deg to match Office Display upright)
ROTATE=90
CLI_DEVICE=""
while [ $# -gt 0 ]; do
    case "$1" in
        --landscape)
            ROTATE=0
            ;;
        --portrait)
            ROTATE=90
            ;;
        --rotate)
            shift
            if [ -n "$1" ]; then
                ROTATE="$1"
            fi
            ;;
        -d|--device)
            shift
            if [ -n "$1" ]; then
                CLI_DEVICE="$1"
            fi
            ;;
    esac
    shift
done

# Extract domain, Cloudflare token, and display config from .env safely
if [ -f .env ]; then
    set -a
    source .env
    set +a
fi

DEVICE_NAME="${CLI_DEVICE:-${DISPLAY_NAME:-Office Display}}"

# Terminate any previously running instances cleanly
./stop_dashboard.sh -d "$DEVICE_NAME" > /dev/null 2>&1
sleep 1

if [ -n "$CADDY_CLOUDFLARE_API_TOKEN" ]; then
    export CLOUDFLARE_API_TOKEN=$CADDY_CLOUDFLARE_API_TOKEN
fi

# Start native Caddy reverse proxy
if [ -f "./caddy" ] && [ -n "$DOMAIN" ] && [ -n "$CLOUDFLARE_API_TOKEN" ]; then
    echo "Starting native Caddy reverse proxy for $DOMAIN on port 8443..."
    ./caddy start --config Caddyfile > logs/caddy.log 2>&1
    export PUBLIC_URL="https://$DOMAIN:8443"
else
    echo "Warning: Caddy requirements not met. Falling back to local HTTP IP."
    export PUBLIC_URL=""
fi

# 1. Pre-generate fresh market & world news before casting
echo "Pre-generating fresh market & world news headlines..."
PYTHON_BIN="./venv/bin/python3"
if [ ! -x "$PYTHON_BIN" ]; then
    PYTHON_BIN="python3"
fi

"$PYTHON_BIN" ./fetch_news.py --rotate "$ROTATE"

# 2. Start background news updater daemon (every 2 minutes / 120s)
echo "Starting background news fetcher daemon (rotate=${ROTATE}deg)..."
setsid "$PYTHON_BIN" -u ./fetch_news.py --daemon --interval 120 --rotate "$ROTATE" > logs/news.log 2>&1 < /dev/null &
echo $! > .news_fetcher.pid

# 3. Start cast_media streaming news_dashboard.html
echo "----------------------------------------"
echo "Starting news display cast to $DEVICE_NAME at $(date)"
echo "----------------------------------------"
if [ -n "$PUBLIC_URL" ]; then
    setsid "$PYTHON_BIN" -u ./cast_media.py -d "$DEVICE_NAME" \
        "output/news_dashboard.html" \
        --public-url "$PUBLIC_URL" > logs/cast_media.log 2>&1 < /dev/null &
else
    setsid "$PYTHON_BIN" -u ./cast_media.py -d "$DEVICE_NAME" \
        "output/news_dashboard.html" > logs/cast_media.log 2>&1 < /dev/null &
fi
echo $! > .cast_media.pid
disown -a 2>/dev/null || true

echo "News dashboard successfully launched in the background!"
