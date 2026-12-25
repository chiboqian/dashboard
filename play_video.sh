#!/bin/bash
cd "$(dirname "$(readlink -f "$0")")"

CLI_DEVICE=""
URL=""
while [ $# -gt 0 ]; do
    case "$1" in
        -d|--device)
            shift
            if [ -n "$1" ]; then
                CLI_DEVICE="$1"
            fi
            ;;
        *)
            if [ -z "$URL" ]; then
                URL="$1"
            fi
            ;;
    esac
    shift
done

if [ -f .env ]; then
    set -a
    source .env
    set +a
fi

DEVICE_NAME="${CLI_DEVICE:-${DISPLAY_NAME:-Office Display}}"

# Kill any background dashboards so they don't fight for the screen
./stop_dashboard.sh -d "$DEVICE_NAME" > /dev/null 2>&1
sleep 1

# If a URL is passed, play it. Otherwise, default to Bloomberg TV HLS stream
URL=${URL:-"https://www.bloomberg.com/media-manifest/streams/us.m3u8"}

echo "Starting full-screen video stream on $DEVICE_NAME..."
venv/bin/python3 play_video.py "$URL" -d "$DEVICE_NAME"
