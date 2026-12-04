#!/usr/bin/env bash
# Brings the tailnet back unless tailscaled is already Running. Runs as root, every 3 minutes, from
# tailscale-ensure.service through routine-run.py. Every run says how it went, since
# routine-deliver.py closes this routine's ticket only on a run whose log it reads as ok; when the
# tailnet is still down after `tailscale up` it says so and exits 1, so the wrapper files a ticket.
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
