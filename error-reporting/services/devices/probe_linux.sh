#!/bin/sh
# Read-only device guard probe for the Pi and the cube. Prints @list/@fact/@info/@alert.
# Plain POSIX sh: the cube has no bash and no sudo. The Pi reads root's files through `sudo -n`.
S=""
[ "$(id -u)" = 0 ] || S="sudo -n"

item() { printf '@list %s %s\n' "$1" "$2"; }
fact() { printf '@fact %s %s\n' "$1" "$2"; }
info() { printf '@info %s %s\n' "$1" "$2"; }
alert() { printf '@alert %s\n' "$1"; }
has() { which "$1" >/dev/null 2>&1; }

# Who can log in, and who can become root.
awk -F: '$7 !~ /(nologin|false|sync|halt|shutdown)$/ {print $1}' /etc/passwd | while read -r u; do item users "$u"; done
awk -F: '$1 == "sudo" || $1 == "wheel" || $1 == "admin" {print $4}' /etc/group | tr ',' '\n' | sed '/^$/d' \
  | while read -r u; do item admins "$u"; done
for f in /etc/sudoers.d/*; do [ -e "$f" ] && item sudoers.d "$(basename "$f")"; done

# Every key that opens an account: its type, the key's tail and its comment.
for d in /root /home/*; do
  f="$d/.ssh/authorized_keys"
  $S test -f "$f" 2>/dev/null || continue
  $S cat "$f" 2>/dev/null \
    | awk '{for (i = 1; i <= NF; i++) if ($i ~ /^(ssh-|ecdsa-|sk-)/) {c = ""; for (j = i + 2; j <= NF; j++) {if (c != "") c = c " "; c = c $j}; print $i " ..." substr($(i+1), length($(i+1)) - 11) " " c; break}}' \
    | while read -r k; do item authorized-keys "$(basename "$d"): $k"; done
done

# Everything scheduled: every account's crontab, /etc/crontab and /etc/cron.d.
for u in $(awk -F: '{print $1}' /etc/passwd); do
  $S crontab -l -u "$u" 2>/dev/null | grep -v -E '^[[:space:]]*(#|$)|^[A-Z_]+=' \
    | while read -r line; do item cron "$u: $(printf '%s' "$line" | cut -c1-160)"; done
done
for f in /etc/crontab /etc/cron.d/*; do
  [ -f "$f" ] || continue
  grep -v -E '^[[:space:]]*(#|$)|^[A-Z_]+=' "$f" | while read -r line; do item cron "$(basename "$f"): $(printf '%s' "$line" | cut -c1-160)"; done
done

# Everything that starts at boot.
if [ -d /run/systemd/system ]; then
  systemctl list-unit-files --state=enabled --no-legend --type=service,timer 2>/dev/null \
    | awk '{print $1}' | while read -r u; do item startup "$u"; done
else
  for f in /etc/init.d/S*; do [ -e "$f" ] && item startup "$(basename "$f")"; done
fi

# What answers from outside the machine itself. The program, not the port,
# because the Pi's preview servers move between ports on their own. One bound to this machine's own
# tailnet address alone is left out: only the owner's devices are on the tailnet, never the house network.
if has ss; then
  tail4=$(ip -4 -o addr show dev tailscale0 2>/dev/null | awk '{sub(/\/.*/, "", $4); print $4; exit}')
  $S ss -Htlnp 2>/dev/null | awk -v tail4="$tail4" '{a = $4; sub(/:[0-9]+$/, "", a); if (a ~ /^(127\.|\[::1\]|::1)/ || (tail4 != "" && a == tail4)) next; p = $6; sub(/^users:\(\("/, "", p); sub(/".*/, "", p); print (p == "" ? "unknown" : p)}' \
    | sort -u | while read -r p; do item listening "$p"; done
else
  netstat -tln 2>/dev/null | awk '$6 == "LISTEN" {a = $4; port = a; sub(/.*:/, "", port); sub(/:[0-9]+$/, "", a); if (a ~ /^(127\.|::1)/) next; print port}' \
    | sort -u | while read -r p; do item listening "port $p"; done
fi

# What Tailscale Funnel publishes to the whole internet: each route on a port Funnel is on, and where it
# leads. A route is a way in that no listening program shows, since tailscaled answers it for the target.
if has tailscale && has python3; then
  $S tailscale serve status --json 2>/dev/null | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
on = {k.rsplit(":", 1)[-1] for k, v in (d.get("AllowFunnel") or {}).items() if v}
for port, tcp in sorted((d.get("TCP") or {}).items()):
    if port in on and tcp.get("TCPForward"):
        print("tcp:%s -> %s" % (port, tcp["TCPForward"]))
for hostport, web in sorted((d.get("Web") or {}).items()):
    if hostport.rsplit(":", 1)[-1] in on:
        for path, h in sorted((web.get("Handlers") or {}).items()):
            print("https:%s %s -> %s" % (hostport.rsplit(":", 1)[-1], path, h.get("Proxy") or h.get("Path") or h.get("Text") and "text" or "?"))
' | while read -r r; do item funnel "$r"; done
fi

# Where SSH logins came from in the last week, by network: a /24 or a /64.
# Tailscale SSH logs to tailscaled rather than sshd, and the Pi is reached that way.
if [ -d /run/systemd/system ]; then
  $S journalctl -t sshd -t sshd-session --since "7 days ago" --no-pager -o cat 2>/dev/null \
    | sed -n 's/.*Accepted [a-z-]* for \([^ ]*\) from \([0-9a-fA-F.:]*\).*/\1 \2/p'
  $S journalctl -u tailscaled --since "7 days ago" --no-pager -o cat 2>/dev/null \
    | sed -n 's/.*ssh-session.*starting.*--local-user=\([^ ]*\) .*--remote-ip=\([0-9a-fA-F.:]*\).*/\1 \2/p'
else
  cat /var/log/messages.0 /var/log/messages 2>/dev/null \
    | sed -n "s/.*auth succeeded for '\([^']*\)'.* from \([0-9a-fA-F.:]*\):[0-9]*.*/\1 \2/p"
fi | awk '{ip = $2; if (ip ~ /:/) {n = split(ip, h, ":"); net = h[1] ":" h[2] ":" h[3] ":" h[4] "::/64"} else {split(ip, o, "."); net = o[1] "." o[2] "." o[3] ".0/24"} print $1 " from " net}' \
  | sort -u | while read -r l; do item ssh-logins "$l"; done

# Programs left where nothing installs one. Not /tmp: agent sessions on the Pi
# write their scratch scripts there all day.
for d in /var/tmp /dev/shm; do
  find "$d" -maxdepth 1 -type f -perm -100 2>/dev/null | while read -r f; do item temp-executables "$f"; done
done
[ -s /etc/ld.so.preload ] && alert "/etc/ld.so.preload loads code into every program: $(head -c 120 /etc/ld.so.preload)"

# Patching, where there is a package manager to do it.
if [ -x /usr/bin/apt-get ]; then
  ua=off
  if [ -x /usr/bin/unattended-upgrade ] && grep -q 'Unattended-Upgrade "1"' /etc/apt/apt.conf.d/20auto-upgrades 2>/dev/null; then ua=on; fi
  fact security-updates "$ua"
  [ "$ua" = on ] || alert "Security updates are not installing automatically"
  info pending-upgrades "$(apt-get -s upgrade 2>/dev/null | grep -c '^Inst')"
  if [ -f /var/run/reboot-required ]; then
    days=$(( ($(date +%s) - $(stat -c %Y /var/run/reboot-required)) / 86400 ))
    info reboot-required "$days days"
    [ "$days" -ge 7 ] && alert "Installed security updates have waited $days days for a reboot"
  fi
fi
info kernel "$(uname -r)"
exit 0
