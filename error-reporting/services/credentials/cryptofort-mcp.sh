#!/usr/bin/env bash
# Launch the CryptoFort MCP server. routine-install.sh installs this at
# /home/sunday/.claude/tools/cryptofort-mcp.sh, which is where Claude's MCP settings
# call it, so it is changed here and not on the Pi.
# Reads the vault environment (master key, adapter, Supabase credentials) one
# assignment at a time rather than sourcing the file, so a line that is not a
# shell assignment is ignored with a warning instead of aborting the launcher
# and taking every credential on this machine down with it. Arguments from the
# caller are forwarded after --allow-write, which is how with-credential.py
# asks for its own session.
set -e
ENV=/home/sunday/.cryptofort.env
if [ -f "$ENV" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line#"${line%%[![:space:]]*}"}
    case "$line" in
      ''|'#'*) continue ;;
    esac
    line=${line#export }
    name=${line%%=*}
    value=${line#*=}
    if [ "$name" = "$line" ]; then
      printf 'cryptofort-mcp: ignoring a line of %s that is not NAME=VALUE\n' "$ENV" >&2
      continue
    fi
    case "$name" in
      ''|[0-9]*|*[!A-Za-z0-9_]*)
        printf 'cryptofort-mcp: ignoring %s from %s: not a usable environment variable name\n' "$name" "$ENV" >&2
        continue
        ;;
    esac
    case "$value" in
      \"*\") value=${value#\"}; value=${value%\"} ;;
      \'*\') value=${value#\'}; value=${value%\'} ;;
    esac
    export "$name=$value"
  done < "$ENV"
fi
exec /usr/bin/cryptofort-mcp --allow-write "$@"
