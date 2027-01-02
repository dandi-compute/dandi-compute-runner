#!/bin/bash
#
# publish_checksum_mismatches.sh - keep the ledger of checksum mismatches of the S3 backup on the
# checksum-mismatches branch of the global logs repository.
#
# Usage: publish_checksum_mismatches.sh [not-in-bucket|blob-copy-repeats|backup-status|evictions|job-coverage]
#
# With `not-in-bucket`, it publishes instead the record of mirrored blobs no longer in the bucket,
# which the same job keeps (each is deleted from the mirror 183 days after it was first found
# missing), to not-in-bucket.tsv on the not-in-bucket branch, the same way.
#
# With `blob-copy-repeats`, it publishes every copy the blob backup made of a blob it had copied
# before, with the copy before it and why it was copied again, or `unexplained`, to
# blob-copy-repeats.tsv on the blob-copy-repeats branch. The Check backup workflow writes that file
# from the ledger of every blob copy (`dandicompute backup copies report --repeats`), which, at
# about 120 bytes a copy, stays on the cluster.
#
# With `backup-status`, it publishes the backup's dashboard instead, which the dashboard job
# (`dandicompute backup dashboard`) writes every morning to /orcd/data/dandi/001/backup/status/: its
# README.md and data/disk.json, data/content.json and data/blob_heads.json, to the backup-status branch,
# with data/checksums.json (the checksum coverage of each blob head) once the dashboard writes it.
# That branch carries on the history of https://github.com/dandi/backup-status, where the dashboard was
# pushed until December 2026; the Check backup workflow reads the bucket's growth from it, and the
# Status page of dandi-compute-page reads data/blob_heads.json.
#
# With `evictions`, it publishes what the eviction job (`dandicompute backup evict`) keeps off the mirror to
# the evictions branch: eviction_plan.tsv, the blobs of the latest plan to evict or never copy, and
# evicted.tsv, every blob it deleted and when. The plan is rewritten every day.
#
# With `job-coverage`, it publishes how many of each pipeline's qualifying assets have a successful job,
# one JSON file per pipeline, to the job-coverage branch. launcher/job_coverage.sh makes the files and
# runs this itself, so that one has no line of its own in the crontab.
#
# The dc-Verify-Checksums job (see launcher/backup.sh), and any `dandicompute backup verify-checksums`
# run by hand, appends to LEDGER every mirrored blob found not to match the bucket and what became
# of it. This puts a copy of the ledger, passed through launcher/redact.sed, at
# checksum-mismatches.tsv on the checksum-mismatches branch: a single branch, never deleted, unlike
# the day branches of record.sh, so the ledger always has the same address. The branch's history
# keeps every version.
#
# Run by the crontab every hour. It does nothing while there is no ledger, or while the ledger is as
# it was last published (PUBLISHED holds that copy). Otherwise it records itself under logs/, through
# record.sh like the other launchers, and publishes. A publication that fails leaves PUBLISHED as it
# was, so the next hour tries again.

set -uo pipefail

LEDGER=/orcd/data/dandi/001/backup/checksum_mismatches.tsv
LOG_REPOSITORY=/orcd/data/dandi/001/dandi-compute/dandi-compute-global-logs
RUNNER_REPOSITORY=/orcd/data/dandi/001/dandi-compute/dandi-compute-runner
BRANCH=checksum-mismatches
FILE=checksum-mismatches.tsv
DESCRIPTION="checksum mismatches"
# A directory to publish instead of LEDGER, and the files of it to publish, by their path in it.
SOURCE_DIRECTORY=""
SOURCE_FILES=()
# Files of SOURCE_DIRECTORY published when they are there, which do not hold back the others when not.
OPTIONAL_FILES=()
case "${1:-}" in
    "") ;;
    not-in-bucket)
        LEDGER=/orcd/data/dandi/001/backup/not_in_bucket.tsv
        BRANCH=not-in-bucket
        FILE=not-in-bucket.tsv
        DESCRIPTION="blobs not in the bucket"
        ;;
    blob-copy-repeats)
        LEDGER=/orcd/data/dandi/001/backup/blob_copy_repeats.tsv
        BRANCH=blob-copy-repeats
        FILE=blob-copy-repeats.tsv
        DESCRIPTION="blobs copied again"
        ;;
    backup-status)
        SOURCE_DIRECTORY=/orcd/data/dandi/001/backup/status
        SOURCE_FILES=(README.md data/disk.json data/content.json data/blob_heads.json)
        OPTIONAL_FILES=(data/checksums.json)
        BRANCH=backup-status
        DESCRIPTION="backup dashboard"
        ;;
    evictions)
        SOURCE_DIRECTORY=/orcd/data/dandi/001/backup
        SOURCE_FILES=(eviction_plan.tsv evicted.tsv)
        BRANCH=evictions
        # What the commit message counts: the blobs deleted so far.
        FILE=evicted.tsv
        DESCRIPTION="blob evictions"
        ;;
    job-coverage)
        SOURCE_DIRECTORY="$LOG_REPOSITORY/untracked/job-coverage"
        # One pipeline without a file yet does not hold back the others.
        for path in "$SOURCE_DIRECTORY"/*.json; do
            [ -f "$path" ] && SOURCE_FILES+=("${path##*/}")
        done
        [ "${#SOURCE_FILES[@]}" -gt 0 ] || { echo "No job coverage to publish." >&2; exit 0; }
        BRANCH=job-coverage
        DESCRIPTION="job coverage"
        ;;
    *) echo "Unknown record '$1'; the others besides the default are 'not-in-bucket', 'blob-copy-repeats', 'backup-status', 'evictions' and 'job-coverage'." >&2; exit 2 ;;
esac
PUBLISHED="$LOG_REPOSITORY/untracked/$BRANCH.published"
# This script's own worktree of the shared checkout, and its own lock, so it never waits on the
# deliveries of record.sh nor they on it.
WORKTREE="$LOG_REPOSITORY/untracked/worktrees/$BRANCH"
LOCK_FILE="$LOG_REPOSITORY/.git/dandi-compute-$BRANCH.lock"
LOCK_TIMEOUT_SECONDS=600
REDACT_SCRIPT="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/redact.sed"

WORK_DIRECTORY=$(mktemp -d "${TMPDIR:-/tmp}/dandi-compute-ledger-XXXXXX") || exit 1
trap 'rm -rf "$WORK_DIRECTORY"' EXIT
# What is published, by its path on the branch, passed through redact.sed.
STAGED="$WORK_DIRECTORY/staged"
stage() {
    mkdir -p "$STAGED/$(dirname "$2")" || return 1
    if [ -f "$REDACT_SCRIPT" ]; then
        sed -E -f "$REDACT_SCRIPT" "$1" > "$STAGED/$2"
    else
        sed -E -e 's#(://)[^/@[:space:]]+@#\1***@#g' "$1" > "$STAGED/$2"
    fi
}
if [ -n "$SOURCE_DIRECTORY" ]; then
    for path in "${SOURCE_FILES[@]}"; do
        [ -f "$SOURCE_DIRECTORY/$path" ] || exit 0
    done
    for path in "${SOURCE_FILES[@]}"; do
        stage "$SOURCE_DIRECTORY/$path" "$path" || exit 1
    done
    for path in "${OPTIONAL_FILES[@]}"; do
        if [ -f "$SOURCE_DIRECTORY/$path" ]; then
            stage "$SOURCE_DIRECTORY/$path" "$path" && SOURCE_FILES+=("$path") || exit 1
        fi
    done
else
    [ -f "$LEDGER" ] || exit 0
    SOURCE_FILES=("$FILE")
    stage "$LEDGER" "$FILE" || exit 1
fi
# PUBLISHED is a copy of the staged files as last published.
diff -rq "$STAGED" "$PUBLISHED" > /dev/null 2>&1 && exit 0

if [ -z "${DANDI_COMPUTE_RECORDED:-}" ]; then
    exec "$RUNNER_REPOSITORY/launcher/record.sh" logs "publish-$BRANCH" -- "$0" "$@"
fi

# Commits need an identity even where git has none configured.
git config user.email > /dev/null 2>&1 || export GIT_AUTHOR_NAME="DANDI Compute" GIT_AUTHOR_EMAIL="dandi-compute@users.noreply.github.com" \
    GIT_COMMITTER_NAME="DANDI Compute" GIT_COMMITTER_EMAIL="dandi-compute@users.noreply.github.com"

exec 9> "$LOCK_FILE" || { echo "Cannot open $LOCK_FILE." >&2; exit 1; }
if ! flock -w "$LOCK_TIMEOUT_SECONDS" 9; then
    echo "Timed out waiting for $LOCK_FILE; the next run publishes the ledger." >&2
    exit 1
fi

# The worktree, made afresh when it is missing or broken; whatever it held is on GitHub.
if ! top=$(git -C "$WORKTREE" rev-parse --show-toplevel 2> /dev/null) || [ "$top" != "$(cd "$WORKTREE" && pwd -P)" ]; then
    rm -rf "$WORKTREE"
    git -C "$LOG_REPOSITORY" worktree prune
    mkdir -p "$(dirname "$WORKTREE")" && git -C "$LOG_REPOSITORY" worktree add -q --detach "$WORKTREE" \
        || { echo "Could not make the worktree $WORKTREE." >&2; exit 1; }
fi
cd "$WORKTREE" || exit 1

runner_commit=$(git -C "$RUNNER_REPOSITORY" rev-parse --short HEAD 2> /dev/null || echo unknown)
case "$BRANCH" in
    backup-status) summary="as of $(grep -m 1 '^Last update:' "$STAGED/README.md" | sed 's/^Last update: //')" ;;
    job-coverage)
        summary=$(cd "$STAGED" && for path in *.json; do
            echo "${path%.json} as of $(grep -m 1 '"generated_at"' "$path" | cut -d '"' -f 4 | cut -c 1-16)"
        done | paste -s -d ';' | sed 's/;/, /g')
        ;;
    *) summary="$(($(wc -l < "$STAGED/$FILE") - 1)) events" ;;
esac
mark_published() {
    rm -rf "$PUBLISHED" && cp -r "$STAGED" "$PUBLISHED"
}
# The ledger is the whole content of the file, so a push GitHub turns down is redone from GitHub's
# branch as it is then, rather than merged.
for attempt in 1 2 3; do
    git cherry-pick --abort > /dev/null 2>&1
    git rebase --abort > /dev/null 2>&1
    git reset -q --hard
    git fetch -q origin "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH" 2> /dev/null
    if git rev-parse --verify -q "refs/remotes/origin/$BRANCH" > /dev/null; then
        git checkout -q -B "$BRANCH" "origin/$BRANCH"
    else
        # The first publication starts the branch from main, as every branch of the repository is.
        git fetch -q origin "+refs/heads/main:refs/remotes/origin/main" && git checkout -q -B "$BRANCH" origin/main
    fi || { echo "Could not check out $BRANCH in $WORKTREE." >&2; sleep $((attempt * 5)); continue; }

    cp -r "$STAGED"/. . && git add -- "${SOURCE_FILES[@]}" || exit 1
    if git diff --cached --quiet; then
        echo "$BRANCH already holds the $DESCRIPTION as it is."
        mark_published
        exit 0
    fi
    git commit -q -m "[DANDI Compute] $DESCRIPTION: $summary (runner $runner_commit)" || exit 1
    if git push -q origin "$BRANCH"; then
        mark_published
        echo "Published the $DESCRIPTION, $summary, to $BRANCH:"
        case "$BRANCH" in
            backup-status | job-coverage) git show --stat --format= HEAD ;;
            *) tail -n +2 "$STAGED/$FILE" | tail -n 20 ;;
        esac
        exit 0
    fi
    sleep $((attempt * 5))
done
echo "Could not push $BRANCH to GitHub; the next run tries again." >&2
exit 1
