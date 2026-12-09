#!/usr/bin/env bash
# Brings the tailnet back unless tailscaled is Running; root, every 3 min, via routine-run.py.
# Always prints a status, and exits 1 if still down, since tickets close only on a readable ok run.
running() { tailscale status --json 2>/dev/null | grep -q '"BackendState": *"Running"'; }
running && { echo "ROUTINE-STATUS: ok the tailnet is up, so nothing needed doing"; exit 0; }
echo "$(date -Iseconds) the tailnet is not running, so tailscale up was run"
timeout 60 tailscale up --ssh --hostname=sunday 2>&1 | tail -n 3
if running; then
  echo "ROUTINE-STATUS: ok the tailnet is back up"
  exit 0
fi
echo "ROUTINE-STATUS: attention the tailnet is still not running after tailscale up"
exit 1
