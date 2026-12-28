#!/usr/bin/env bash
#
# Does this release have notes a user can act on?
#
# GitHub's generated change list names the merged pull requests. It does not
# say what broke, or what to do before `docker compose up`: a database
# migration, a new required .env key. Those live in docs/releases/<vX.Y.Z>.md,
# written in the release commit, and release.yml puts them at the top of the
# GitHub Release. This refuses to publish a release that has none.
#
# A prerelease uses its final version's notes: v1.3.0-rc1 reads
# docs/releases/v1.3.0.md, so the notes are written once and corrected
# between candidates.
#
# A FILE rather than a `run:` block, so it is tested without pushing a tag
# (editor/tests/test_ci_release_commits.py).
#
#   ./check-release-notes.sh v1.2.3 [notes-directory]
#
# Prints the notes file's path on success.
set -euo pipefail

TAG="${1:?usage: check-release-notes.sh <vX.Y.Z> [notes-directory]}"
DIR="${2:-docs/releases}"
FINAL="${TAG%%-*}"                 # v1.3.0-rc1 → v1.3.0
NOTES="${DIR}/${FINAL}.md"

if [ ! -s "$NOTES" ]; then
  echo "::error::no release notes for ${TAG}: write ${NOTES} in the release" \
       "commit (copy docs/releases/TEMPLATE.md; see RELEASING.md)." >&2
  exit 1
fi

# The three sections a user needs. "None." is a fine answer; a missing
# section is not, because nobody can tell "none" from "forgot".
MISSING=0
for heading in "## What changed" "## Breaking changes" "## Upgrading"; do
  if ! grep -qx "${heading}" "$NOTES"; then
    echo "::error::${NOTES} has no '${heading}' section" >&2
    MISSING=$((MISSING + 1))
  fi
done
[ "$MISSING" -eq 0 ] || exit 1

echo "$NOTES"
