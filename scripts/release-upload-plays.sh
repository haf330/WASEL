#!/usr/bin/env bash
# Attach a run's saved plays to a GitHub Release as one archive, without opening them
# (docs/release.md). The release pipeline reads them back to re-score or re-grade.
#
#   scripts/release-upload-plays.sh <tag> <run-folder> <asset-name> [story/try-N ...]
#
# With no plays named, the whole run folder is packed. With plays named, only the run's
# results.json (and question_grades.json if present) and those try folders are packed.
# Creates the GitHub Release for <tag> if the tag has none yet. Needs `gh` signed in.
set -euo pipefail

tag="${1:?Usage: scripts/release-upload-plays.sh <tag> <run-folder> <asset-name> [plays...]}"
run="${2:?run folder}"
name="${3:?asset name, e.g. plays.tar.gz}"
shift 3
[ -f "$run/results.json" ] || { echo "No results.json in $run" >&2; exit 1; }

items=()
if [ $# -eq 0 ]; then
  items=(.)
else
  items=(results.json)
  [ -f "$run/question_grades.json" ] && items+=(question_grades.json)
  for play in "$@"; do
    [ -d "$run/$play" ] || { echo "No play folder $run/$play" >&2; exit 1; }
    items+=("$play")
  done
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
tar -czf "$work/$name" -C "$run" "${items[@]}"
echo "Packed $(du -h "$work/$name" | cut -f1) into $name"

if ! gh release view "$tag" >/dev/null 2>&1; then
  gh release create "$tag" --verify-tag --title "$tag" \
    --notes "Release $tag. Scores and saved plays are attached by the release pipeline."
fi
gh release upload "$tag" "$work/$name" --clobber
echo "Uploaded $name to release $tag"
