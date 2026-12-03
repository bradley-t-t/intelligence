#!/usr/bin/env bash
# Moves a ~/work checkout to its remote branch, tagging any left-behind tip as archive/<branch>-...
# Exit codes: 0 synced, 2 tracked files changed, 3 local commits kept, 1 git failed, 64 bad args.
set -uo pipefail

DIR=${1:-}
BRANCH=${2:-}

if [ -z "$DIR" ] || [ -z "$BRANCH" ]; then
  echo "usage: work-sync.sh <checkout> <branch>" >&2
  exit 64
fi
if ! git -C "$DIR" rev-parse --git-dir >/dev/null 2>&1; then
  echo "work-sync: $DIR is not a git checkout" >&2
  exit 64
fi

git() { command git -C "$DIR" "$@"; }

git fetch --prune --quiet origin || { echo "work-sync: fetch failed in $DIR" >&2; exit 1; }

REMOTE="origin/$BRANCH"
TARGET=$(git rev-parse -q --verify "$REMOTE^{commit}") || {
  echo "work-sync: $DIR has no $REMOTE" >&2
  exit 1
}

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "work-sync: $DIR has modified tracked files; left alone" >&2
  git status --short --untracked-files=no >&2
  exit 2
fi

LOCAL=$(git rev-parse -q --verify "refs/heads/$BRANCH") || LOCAL=""

if [ -z "$LOCAL" ]; then
  git checkout -q -B "$BRANCH" "$TARGET" || exit 1
  echo "work-sync: $DIR created $BRANCH at ${TARGET:0:7}"
  exit 0
fi

if [ "$LOCAL" = "$TARGET" ]; then
  git checkout -q "$BRANCH" || exit 1
  echo "work-sync: $DIR $BRANCH already at ${TARGET:0:7}"
  exit 0
fi

if git merge-base --is-ancestor "$LOCAL" "$TARGET"; then
  git checkout -q "$BRANCH" && git merge --ff-only --quiet "$TARGET" || exit 1
  echo "work-sync: $DIR $BRANCH fast-forwarded ${LOCAL:0:7} -> ${TARGET:0:7}"
  exit 0
fi

# The branch is not on origin's line. Anything committed here and still on the
# branch is the one thing this script will not decide.
AUTHORED=()
while read -r sha subject; do
  # A fast-forward writes "merge <ref>: Fast-forward" and creates no commit, so
  # the verb alone would read every pull on the branch as work done here.
  case "$subject" in
    *": Fast-forward") continue ;;
  esac
  case "$subject" in
    commit*|merge*|rebase*|cherry-pick*|am*|revert*) ;;
    *) continue ;;
  esac
  git merge-base --is-ancestor "$sha" "$TARGET" && continue
  git merge-base --is-ancestor "$sha" "$LOCAL" || continue
  AUTHORED+=("$sha")
done < <(git reflog show "$BRANCH" --format='%H %gs' 2>/dev/null)

if [ ${#AUTHORED[@]} -gt 0 ]; then
  echo "work-sync: $DIR $BRANCH carries commits made here that $REMOTE does not have:" >&2
  git log --no-walk --format='  %h %cs %s' "${AUTHORED[@]}" >&2
  echo "work-sync: nothing moved; this one is a person's call" >&2
  exit 3
fi

TAG="archive/$BRANCH-$(git log -1 --format=%cs "$LOCAL")-${LOCAL:0:7}"
git tag -f "$TAG" "$LOCAL" >/dev/null || exit 1
git checkout -q -B "$BRANCH" "$TARGET" || exit 1

if git merge-base "$LOCAL" "$TARGET" >/dev/null 2>&1; then
  WHY="diverged from"
else
  WHY="shared no history with"
fi
echo "work-sync: $DIR $BRANCH $WHY $REMOTE; ${LOCAL:0:7} kept as $TAG, branch resynced to ${TARGET:0:7}"
exit 0
