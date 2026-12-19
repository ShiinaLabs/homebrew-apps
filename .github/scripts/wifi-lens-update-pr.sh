#!/usr/bin/env bash
# check: print "needed" if a Mac check is required. publish: land the exact checked
# blob on the automation PR, never on main. No force rewrites of an existing branch.
set -euo pipefail
mode="$1" version="$2" sha="$3" blob="$4"
[[ "$mode" == check || "$mode" == publish ]]
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$sha" =~ ^[0-9a-f]{64}$ && "$blob" =~ ^[0-9a-f]{40}$ ]]
branch="automation/update-wifi-lens-$version"
cask=Casks/wifi-lens.rb
abort() { echo "$*" >&2; exit 1; }
main="$(git rev-parse HEAD)"
if [[ "$mode" == publish ]]; then
  git fetch --no-tags origin refs/heads/main
  main="$(git rev-parse FETCH_HEAD)"
  baseline="$(git rev-parse "HEAD:$cask")"
  current="$(git rev-parse "$main:$cask")"
  if [[ "$baseline" != "$current" ]]; then
    echo "The main cask changed during validation; leaving it for the next check."
    exit 0
  fi
fi

# Never mistake a similarly named fork PR or a PR to a different base for this one.
pr="$(gh pr list --base main --head "$branch" --state open --json isCrossRepository,headRefOid \
  --jq '[.[] | select(.isCrossRepository == false) | .headRefOid] | join(",")')"
[[ -z "$pr" || "$pr" =~ ^[0-9a-f]{40}$ ]] || abort "Ambiguous PR head."
remote="$(git ls-remote --heads origin "refs/heads/$branch")"
head="${remote%%$'\t'*}"
[[ -z "$pr" || "$head" == "$pr" ]] || abort "The open PR branch changed."
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
if [[ -n "$head" ]]; then
  git fetch --no-tags origin "refs/heads/$branch"
  fetched="$(git rev-parse FETCH_HEAD)"
  [[ "$fetched" == "$head" ]] || abort "The branch changed during fetch."
  base="$(git merge-base "$main" "$head")"
  target="$(git rev-parse "$head:$cask")"
  if [[ -z "$pr" ]]; then
    # Resume a verified push whose PR creation was interrupted. Do not adopt
    # (or overwrite) a user's unrelated same-name branch.
    changes="$(git diff --name-only "$base" "$head")"
    [[ "$changes" == "$cask" && "$target" == "$blob" ]] || abort "Existing branch has no matching automation PR; leaving it untouched."
  fi
  # A matching PR blob alone is insufficient (#6): it must actually merge into main.
  if merged="$(git merge-tree --write-tree --name-only --no-messages "$main" "$head")"; then
    combined="$(git rev-parse "$merged:$cask")"
    if [[ -n "$pr" && "$target" == "$blob" && "$combined" == "$blob" ]]; then
      echo "The open PR already merges to the exact candidate." >&2
      exit 0
    fi
  else
    status=$?
    [[ "$status" == 1 && "${merged#*$'\n'}" == "$cask" ]] || abort "Branch cannot merge cleanly outside the cask; leaving it untouched."
  fi
  # Only the two bot-managed fields may be superseded inside this cask.
  git show "$base:$cask" >"$tmp/base"
  git show "$head:$cask" >"$tmp/head"
  scripts/update-wifi-lens-cask.sh --apply "$version" "$sha" "$tmp/base"
  scripts/update-wifi-lens-cask.sh --apply "$version" "$sha" "$tmp/head"
  cmp -s "$tmp/base" "$tmp/head" || abort "PR contains independent cask edits; leaving it untouched."
fi
if [[ "$mode" == check ]]; then echo needed; exit 0; fi

git show "$main:$cask" >"$tmp/candidate"
scripts/update-wifi-lens-cask.sh --apply "$version" "$sha" "$tmp/candidate"
actual="$(git hash-object "$tmp/candidate")"
[[ "$actual" == "$blob" ]] || abort "Candidate differs from the file validated on macOS."
git config user.name "ShiinaLabs Homebrew Bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git worktree add --detach "$tmp/tree" "${head:-$main}"
trap 'git worktree remove --force "$tmp/tree"; rm -rf -- "$tmp"' EXIT
if [[ -n "$head" ]]; then
  if git -C "$tmp/tree" merge --no-commit --no-ff "$main"; then
    :
  else
    status=$?
    [[ "$status" == 1 ]] || exit "$status"
    unresolved="$(git -C "$tmp/tree" diff --name-only --diff-filter=U)"
    [[ "$unresolved" == "$cask" ]] || abort "Unexpected merge conflict; leaving the remote branch untouched."
  fi
fi
cp "$tmp/candidate" "$tmp/tree/$cask"
git -C "$tmp/tree" add -- "$cask"
# A matching orphan PR branch needs no new commit; a conflict repair needs a
# two-parent merge even when the resolved blob matches the old branch.
if git -C "$tmp/tree" rev-parse -q --verify MERGE_HEAD >/dev/null; then
  git -C "$tmp/tree" commit -m "chore: reconcile WiFi Lens $version with main"
elif git -C "$tmp/tree" diff --cached --quiet; then
  :
else
  status=$?
  [[ "$status" == 1 ]] || exit "$status"
  git -C "$tmp/tree" commit -m "chore: update WiFi Lens Cask to $version"
fi
tip="$(git -C "$tmp/tree" rev-parse HEAD)"
stored="$(git rev-parse "$tip:$cask")"
[[ "$stored" == "$blob" ]] || abort "Final Git tree does not contain the Mac-validated file."
[[ -z "$head" ]] || git merge-base --is-ancestor "$head" "$tip"
# Check the release again immediately before publication. A newer latest, or a
# replaced same-tag DMG while the Mac was queued, invalidates earlier validation.
scripts/update-wifi-lens-cask.sh --verify-current "$version" "$sha" "${TAG_INPUT:-}"
# Atomic create-only (empty lease) or fast-forward from the just-inspected head.
git push --force-with-lease="refs/heads/$branch:$head" origin "$tip:refs/heads/$branch"
if [[ -z "$pr" ]]; then
  gh pr create --base main --head "$branch" --title "chore: update WiFi Lens Cask to $version" \
    --body "Updates the WiFi Lens Cask to the published GitHub Release artifact for $version (SHA-256: $sha)."
fi
