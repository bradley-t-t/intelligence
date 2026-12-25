#!/usr/bin/env bash
# The git a repair turn finds first on its PATH. A routine's own checkout holds that routine's
# uncommitted work while it runs, so a command that moves HEAD or rewrites the tree is refused in
# any checkout outside the repair's own folders; reading, and everything in ~/repair-work, passes.
# routine-install.sh resets its own checkout to origin/main on every run and keeps no work there,
# so a repair turn running the install it is told to run is not refused its fetch.
REAL=${REPAIR_REAL_GIT:-/usr/bin/git}
OWN_ROOTS=("$HOME/repair-work" "${TMPDIR:-/tmp}" "${ROUTINE_INSTALL_BASE:-$HOME/routine-install}")

args=("$@")
dir_args=()
i=0
while [ $i -lt ${#args[@]} ]; do
  case "${args[$i]}" in
    -C) dir_args+=(-C "${args[$((i + 1))]}"); i=$((i + 2)) ;;
    -c|--git-dir|--work-tree|--namespace) i=$((i + 2)) ;;
    --git-dir=*|--work-tree=*|--namespace=*|-c*|--no-pager|--bare|-P|-p|--paginate|--no-replace-objects) i=$((i + 1)) ;;
    -*) i=$((i + 1)) ;;
    *) break ;;
  esac
done
sub=${args[$i]:-}

case "$sub" in
  checkout|switch|reset|clean|restore|stash|rebase|merge|pull|cherry-pick|revert|am|bisect)
    top=$("$REAL" "${dir_args[@]}" rev-parse --show-toplevel 2>/dev/null) || exec "$REAL" "$@"
    for root in "${OWN_ROOTS[@]}"; do
      case "$top/" in "$(readlink -f "$root")"/*) exec "$REAL" "$@" ;; esac
    done
    echo "repair-git-guard: refused 'git $sub' in $top: that checkout belongs to a routine and may hold its uncommitted work. Clone or add a worktree under ~/repair-work and run it there." >&2
    exit 1
    ;;
esac
exec "$REAL" "$@"
