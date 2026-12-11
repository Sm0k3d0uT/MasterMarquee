#!/usr/bin/env sh
set -eu

# Canonical state writer for BitMarquee across frontends
# Usage: bitmarquee_state.sh <mode> <system> <rom_or_path>

MODE="${1:-browse}"
SYS_RAW="${2:-}"
ROM_RAW="${3:-}"
HOST_URL="${BITMARQUEE_HOST_URL:-http://127.0.0.1:8123}"
STATE_FILE="${BITMARQUEE_STATE_FILE:-/dev/shm/bitmarquee/current_game.txt}"

clean_id() {
    printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+//g'
}

SYS_CLEAN="$(clean_id "$SYS_RAW")"
ROM_BASE="$(basename "$ROM_RAW" 2>/dev/null || printf '%s' "$ROM_RAW")"
ROM_CLEAN="$(clean_id "${ROM_BASE%.*}")"

mkdir -p "$(dirname "$STATE_FILE")"
tmp_file="${STATE_FILE}.tmp.$$"
printf '%s|%s|%s
' "$MODE" "$SYS_CLEAN" "$ROM_CLEAN" > "$tmp_file"
mv -f "$tmp_file" "$STATE_FILE"

if command -v curl >/dev/null 2>&1; then
    curl -fsS -m 1.5 -X POST "${HOST_URL}/state" \
        -H "Content-Type: application/json" \
        -d "{\"mode\":\"${MODE}\",\"system\":\"${SYS_CLEAN}\",\"rom\":\"${ROM_CLEAN}\"}" >/dev/null 2>&1 || true
fi
