#!/usr/bin/env bash
# Run Tailscale and the adb server; when either stops, the container stops and Docker starts it again.
set -eu
umask 077
mkdir -p /var/run/tailscale /root/.android
[ -s /root/.android/adbkey ] || adb keygen /root/.android/adbkey
tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/var/run/tailscale/tailscaled.sock --port="${TS_PORT:-0}" &
adb nodaemon server &
trap 'kill $(jobs -p) 2>/dev/null; exit 0' TERM INT
wait -n
exit 1
