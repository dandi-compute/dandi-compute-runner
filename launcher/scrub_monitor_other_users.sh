#!/bin/bash
#
# scrub_monitor_other_users.sh - remove other users' job IDs and accounts from the monitor
# snapshots already on GitHub.
#
# The first monitor.sh to record priority_all.txt and fairshare_all.txt kept every pending job's
# ID, which anyone on the cluster can look up to find the job's user, and the Account column of
# sshare, which can name a user's group. monitor.sh now leaves both out. This rewrites the
# monitor/YYYY-MM-DD day branches that hold the older tables the same way: in priority_all.txt,
# the JOBID of every row that is not this user's is blanked, and fairshare_all.txt loses its
# Account column. Then it force-pushes each rewritten branch.
#
# Run it once on the login node, as the user the snapshots run as, after the monitor.sh that
# leaves them out has been deployed, or new snapshots bring the IDs back. It holds record.sh's
# lock for the monitor worktree while it works, so no snapshot is delivered in between, and it
# rewrites the shared checkout's own branch, so record.sh does not push the old commits back.
# Only file versions that change are swapped, through each commit's index; nothing is checked out.
#
# GitHub keeps the old commits reachable by their hash until it garbage-collects them; only GitHub
# Support can purge them sooner.

set -euo pipefail

LOG_REPOSITORY=${SCRUB_LOG_REPOSITORY:-/orcd/data/dandi/001/dandi-compute/dandi-compute-global-logs}
UNTRACKED="$LOG_REPOSITORY/untracked"
ME="${USER:-$(id -un)}"
MONITOR_SCRIPT="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/monitor.sh"

if ! grep -q "Other users' job IDs are left blank" "$MONITOR_SCRIPT"; then
    echo "$MONITOR_SCRIPT still records other users' job IDs; deploy the one that does not first." >&2
    exit 1
fi

cd "$LOG_REPOSITORY"
echo "Waiting for the monitor worktree, which record.sh locks while it delivers a snapshot..."
exec 8> .git/dandi-compute-record-monitor.lock
flock 8

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# Writes FILE (named NAME in its record) as it should be: priority_all.txt without other users'
# job IDs, fairshare_all.txt without its Account column.
scrub_file() {
    local name="$1" file="$2"
    case "$name" in
        priority_all.txt)
            awk -F'|' -v OFS='|' -v me="$ME" 'NR > 1 && $2 != me { $1 = "" } { print }' "$file"
            ;;
        fairshare_all.txt)
            awk -F'|' -v OFS='|' 'NR == 1 && $1 != "Account" { keep = 1 } keep { print; next } {
                line = $0; sub(/^[^|]*\|/, "", line); print line }' "$file"
            ;;
    esac
}

# Writes "old new" to $WORK/map for every version of the two tables in $1..$2 that scrubbing changes.
map_scrubbed_blobs() {
    git rev-list --objects "$1..$2" \
        | git cat-file --batch-check='%(objecttype) %(objectname) %(rest)' \
        | while read -r type object path; do
            [ "$type" = blob ] || continue
            name=$(basename "$path")
            [ "$name" = priority_all.txt ] || [ "$name" = fairshare_all.txt ] || continue
            git cat-file blob "$object" > "$WORK/original"
            scrub_file "$name" "$WORK/original" > "$WORK/scrubbed"
            scrubbed=$(git hash-object -w "$WORK/scrubbed")
            [ "$scrubbed" = "$object" ] || echo "$object $scrubbed"
        done | sort -u > "$WORK/map"
}

git fetch -q --prune origin "+refs/heads/main:refs/remotes/origin/main" "+refs/heads/monitor/*:refs/remotes/origin/monitor/*"
rewritten=0
for remote in $(git for-each-ref --format='%(refname:short)' 'refs/remotes/origin/monitor/[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'); do
    branch=${remote#origin/}
    published=$(git rev-parse "$remote")
    # The shared checkout's own branch may hold snapshots not pushed yet; it is rewritten with them.
    if git rev-parse --verify -q "refs/heads/$branch" > /dev/null; then
        if git merge-base --is-ancestor "$published" "refs/heads/$branch"; then
            tip=$(git rev-parse "refs/heads/$branch")
        elif git merge-base --is-ancestor "refs/heads/$branch" "$published"; then
            tip=$published
        else
            echo "$branch: the shared checkout and GitHub have diverged; left as it is." >&2
            continue
        fi
    else
        tip=$published
    fi
    base=$(git merge-base origin/main "$tip")
    map_scrubbed_blobs "$base" "$tip"
    if [ ! -s "$WORK/map" ]; then
        echo "$branch: nothing to scrub"
        continue
    fi
    echo "$branch: $(wc -l < "$WORK/map") file version(s) to scrub"
    git update-ref "refs/heads/$branch" "$tip"
    FILTER_BRANCH_SQUELCH_WARNING=1 git filter-branch -f \
        --index-filter "git ls-files -s | awk 'NR == FNR { scrubbed[\$1] = \$2; next }
            { split(\$0, entry, \"\\t\"); split(entry[1], field, \" \")
              if (field[2] in scrubbed) printf \"%s %s\\t%s\\n\", field[1], scrubbed[field[2]], entry[2] }' '$WORK/map' - \
            | git update-index --index-info" \
        -- "$base..$branch" > /dev/null
    if git push -q --force-with-lease="$branch:$published" origin "$branch"; then
        git update-ref "refs/remotes/origin/$branch" "refs/heads/$branch"
        rewritten=$((rewritten + 1))
    else
        echo "$branch: could not push the scrubbed branch; run this again." >&2
    fi
done
git for-each-ref --format='%(refname)' refs/original/ | xargs -r -n 1 git update-ref -d
# The monitor worktree may have a rewritten branch checked out; its files follow the new commits.
[ -d "$UNTRACKED/worktrees/monitor" ] && git -C "$UNTRACKED/worktrees/monitor" reset -q --hard

# Snapshots parked for a later delivery, and the cached fair-share table, are scrubbed as well.
if [ -d "$UNTRACKED/unpushed" ]; then
    find "$UNTRACKED/unpushed" -type f \( -name priority_all.txt -o -name fairshare_all.txt \) | while read -r file; do
        scrub_file "$(basename "$file")" "$file" > "$WORK/scrubbed" && cat "$WORK/scrubbed" > "$file"
    done
fi
rm -f "$UNTRACKED/monitor-fairshare-all.txt"
echo "Done: $rewritten branch(es) rewritten and pushed."
