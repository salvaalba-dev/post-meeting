#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
repo="$tmp/repo"
export LOCAL_TREE="$tmp/local tree"
mkdir -p "$repo/tools" "$LOCAL_TREE"
cp "$root/tools/parity-check.sh" "$repo/tools/"
printf 'repo-only\ttools/parity-check.sh\nrepo-only\ttools/parity.manifest\nsame\tshared.txt\n' > "$repo/tools/parity.manifest"
printf 'shared\n' > "$repo/shared.txt"
cp "$repo/shared.txt" "$LOCAL_TREE/"
touch "$LOCAL_TREE/config"
bash "$repo/tools/parity-check.sh"

printf 'changed\n' > "$LOCAL_TREE/shared.txt"
status=0
bash "$repo/tools/parity-check.sh" > "$tmp/result" || status=$?
[[ $status == 1 ]]
grep -Eq '^DIVERGE +shared\.txt' "$tmp/result"
