#!/usr/bin/env bash
# Merge an official upstream release into a sync/<tag> branch and open a PR into master.
#
# Guarantees:
#   - only stable (non-draft, non-prerelease) upstream releases, newer than the current one
#   - the tag commit is verified against the GitHub API
#   - upstream tags are fetched into refs/rafflabs/upstream/*, never pushed as tags
#     (upstream docker.yml runs on v* tag pushes)
#   - every .github/workflows file not listed in .rafflabs/workflows.allow is removed
#     before anything is pushed, so upstream workflows never run in this repo
#   - `upstream` branch = pristine release commit (fast-forward only)
#
# Env: TAG (optional; default = latest stable), CANDIDATE_ONLY, GH_TOKEN, GITHUB_OUTPUT
set -euo pipefail

UPSTREAM_REPO=paperclipai/paperclip
UPSTREAM_URL=https://github.com/$UPSTREAM_REPO.git
out() { echo "$1=$2" >> "${GITHUB_OUTPUT:-/dev/null}"; }
die() { echo "::error::$*"; exit 1; }

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

TAG=${TAG:-}
[ "${CANDIDATE_ONLY:-false}" != true ] || [ -n "$TAG" ] || die "Candidate-only runs require an explicit release tag"
[ -n "$TAG" ] || TAG=$(gh api "repos/$UPSTREAM_REPO/releases/latest" --jq .tag_name)
[[ "$TAG" =~ ^v[0-9]{4}\.[0-9]+\.[0-9]+$ ]] || die "'$TAG' is not a stable release tag (vYYYY.MMDD.N)"

rel=$(gh api "repos/$UPSTREAM_REPO/releases/tags/$TAG")
[ "$(jq -r .draft <<<"$rel")" = false ]      || die "$TAG is a draft release"
[ "$(jq -r .prerelease <<<"$rel")" = false ] || die "$TAG is a prerelease"
published_at=$(jq -r .published_at <<<"$rel")

PREV=$(tr -d '[:space:]' < .rafflabs/upstream-version)
out tag "$TAG"; out previous_tag "$PREV"; out published_at "$published_at"

if [ "$PREV" = "$TAG" ]; then echo "Already on $TAG."; out skip true; exit 0; fi
[ "$(printf '%s\n%s\n' "$PREV" "$TAG" | sort -V | tail -1)" = "$TAG" ] || die "$TAG is older than current $PREV"

if git ls-remote --exit-code --heads origin "sync/$TAG" >/dev/null; then
  echo "sync/$TAG already exists; close/delete it to re-sync."; out skip true; exit 0
fi

# Fetch release commits into private refs (no tags created locally or remotely).
git fetch --no-tags -q "$UPSTREAM_URL" \
  "+refs/tags/$TAG:refs/rafflabs/upstream/$TAG" \
  "+refs/tags/$PREV:refs/rafflabs/upstream/$PREV"
new_sha=$(git rev-parse "refs/rafflabs/upstream/$TAG^{commit}")

# Cross-check the tag against the API (lightweight or annotated).
api_obj=$(gh api "repos/$UPSTREAM_REPO/git/ref/tags/$TAG" --jq '.object.type + " " + .object.sha')
if [[ "$api_obj" == tag* ]]; then
  api_sha=$(gh api "repos/$UPSTREAM_REPO/git/tags/${api_obj#tag }" --jq .object.sha)
else
  api_sha=${api_obj#commit }
fi
[ "$api_sha" = "$new_sha" ] || die "tag $TAG: fetched $new_sha but API says $api_sha"

prev_ref="refs/rafflabs/upstream/$PREV"
upstream_update="fast-forward"
if [ "${CANDIDATE_ONLY:-false}" = true ]; then
  upstream_update="skipped (candidate only)"
  git diff --quiet "$prev_ref" origin/master -- . \
    ':(top,exclude).rafflabs' ':(top,exclude).github/workflows' \
    || die "master differs from $PREV outside fork CI; review those changes before replacing the release tree"
else
  git merge-base --is-ancestor "$prev_ref" "$new_sha" \
    || die "$TAG does not descend from $PREV; refusing to move 'upstream' (consider an explicit candidate-only run)"
  git push -q origin "$new_sha:refs/heads/upstream"
fi

# Merge into a sync branch based on master.
git switch -q -c "sync/$TAG" origin/master
if [ "${CANDIDATE_ONLY:-false}" = true ]; then
  # Keep both parents while staging the official release tree with only our CI overlay.
  git merge --no-ff --no-commit -s ours "$new_sha"
  git rev-parse --verify -q MERGE_HEAD >/dev/null || die "release commit is already in master history"
  git read-tree --reset "$new_sha"
  git rm -qr -f --cached --ignore-unmatch -- .github/workflows .rafflabs
  git restore --source=HEAD --staged -- .github/workflows .rafflabs
else
  git merge --no-ff --no-commit "$new_sha" >/dev/null 2>&1 || true

  # Upstream workflow edits conflict with our deletions: resolve by deleting.
  remaining=()
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    if [[ "$f" == .github/workflows/* ]]; then git rm -q -f -- "$f"; else remaining+=("$f"); fi
  done < <(git diff --name-only --diff-filter=U)
  if [ "${#remaining[@]}" -gt 0 ]; then
    git merge --abort || true
    die "merge conflicts outside .github/workflows: ${remaining[*]}"
  fi

  # Strip every workflow that is not ours.
  while IFS= read -r -d '' wf; do
    if ! grep -qxF "$(basename "$wf")" .rafflabs/workflows.allow; then
      git rm -q -f -- "$wf"
    fi
  done < <(find .github/workflows -maxdepth 1 -type f -print0 2>/dev/null)
fi

echo "$TAG" > .rafflabs/upstream-version
git add .rafflabs/upstream-version
git commit -q -m "Merge upstream release $TAG" -m "Upstream commit: $new_sha
Previous: $PREV
Upstream branch update: $upstream_update"

# Final safety check before pushing.
workflow_paths=$(git ls-tree -r --name-only HEAD -- .github/workflows)
while IFS= read -r path; do
  [ -n "$path" ] || continue
  grep -qxF "${path#.github/workflows/}" .rafflabs/workflows.allow \
    || die "non-allowlisted workflow still present: $path"
done <<< "$workflow_paths"

git push -q origin "sync/$TAG"
sync_sha=$(git rev-parse HEAD)
out sha "$sync_sha"

rafflabs_version="$TAG+r.1"
pr_url=$(gh pr create --base master --head "sync/$TAG" --title "Paperclip $rafflabs_version" --body "RaffLabs release candidate: \`$rafflabs_version\`.

Upstream release: [$TAG](https://github.com/$UPSTREAM_REPO/releases/tag/$TAG) (published $published_at).

- Previous: \`$PREV\`
- Upstream commit: \`$new_sha\`
- Upstream branch update: $upstream_update
- Candidate workflows restricted to the fork allowlist.

Public scan results will be posted below. The private review decides whether this merges.")
out pr "${pr_url##*/}"
echo "Opened $pr_url"
