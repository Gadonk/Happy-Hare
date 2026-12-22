#!/usr/bin/env bash
# Only run from the fork's default branch. The candidate lives in a separate
# worktree so neither the merge nor its tests can replace this script.
set -euo pipefail

branch=feat/spool-id-automap
upstream=https://github.com/moggieuk/Happy-Hare.git
tag=$1
[[ $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
    echo "::error::Expected a stable Happy Hare release tag (vX.Y.Z)."
    exit 1
}

git fetch --quiet --no-tags origin "refs/heads/$branch"
base=$(git rev-parse FETCH_HEAD)
tag_on_fork=$(git ls-remote --refs origin "refs/tags/$tag")
git fetch --quiet --no-tags "$upstream" \
    "refs/heads/main:refs/remotes/moggieuk/main" "refs/tags/$tag:refs/tags/$tag"
release=$(git rev-parse "refs/tags/$tag^{commit}")
if ! git merge-base --is-ancestor "$release" refs/remotes/moggieuk/main; then
    echo "::error::Release $tag is not part of moggieuk/main."
    exit 1
fi

git worktree add --quiet --detach "$RUNNER_TEMP/candidate" "$base"
cd "$RUNNER_TEMP/candidate"
if git merge-base --is-ancestor "$release" HEAD; then
    echo "Already up to date with $tag." >> "$GITHUB_STEP_SUMMARY"
    if [[ -z $tag_on_fork ]]; then
        echo "action=tag" >> "$GITHUB_OUTPUT"
    else
        echo "action=none" >> "$GITHUB_OUTPUT"
    fi
else
    git config user.name 'github-actions[bot]'
    git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
    # Keep fork automation independent of upstream CI and its private GitHub App.
    # All conflicts outside the workflow directory must stop publication.
    if ! git merge --no-ff --no-commit "$release"; then
        if ! git rev-parse --verify --quiet MERGE_HEAD >/dev/null ||
           ! git diff --quiet --diff-filter=U -- . ':(exclude).github/workflows'; then
            echo "::error::Cannot merge $tag into $branch. Resolve the conflicts manually."
            exit 1
        fi
    fi
    git restore --source=HEAD --staged --worktree -- .github/workflows
    git commit -q -m "chore(sync): merge Happy Hare $tag into $branch"
    echo "Prepared $tag for $branch." >> "$GITHUB_STEP_SUMMARY"
    echo "action=merge" >> "$GITHUB_OUTPUT"
fi

# Commit timestamps may differ across jobs. Compare both parents and the
# complete resulting file tree, including file modes, before publishing.
tree=$(git rev-parse 'HEAD^{tree}')
echo "candidate=$base:$release:$tree" >> "$GITHUB_OUTPUT"
