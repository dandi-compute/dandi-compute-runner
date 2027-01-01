#!/bin/bash
#
# Measure how much space each folder of the shared work directory takes, once a day. Run by the
# crontab on the login node. The work directory holds the Nextflow work directory of every job
# capsule (job-{id}/), which is kept after the job has ended until the monthly Clean work directory
# workflow, and caches such as Apptainer's.
#
# The result is one table, with a row per folder, largest first. Files directly in the work
# directory are left out. disk.sh puts the newest table into each of its snapshots, from where the
# Status page can read it.
#
# Going through every file takes long and loads the filesystem, so it runs at low priority and not
# with the disk usage snapshot, which is taken every 30 minutes. A run that takes over
# DU_TIMEOUT_SECONDS is stopped. Then, or when the directory cannot be read, the earlier table
# stays and the run fails. Jobs delete files while it runs, and some folders in it cannot be read,
# which `du` reports as errors. Those do not fail the run, but what is in such a folder is not counted.
#
# Run on its own it records itself in the global logs repository (see launcher/record.sh).
if [ -z "${DANDI_COMPUTE_RECORDED:-}" ]; then
    exec /orcd/data/dandi/001/dandi-compute/dandi-compute-runner/launcher/record.sh logs work-usage -- "$0"
fi

set -uo pipefail

WORK=/orcd/data/dandi/001/dandi-compute/work
# disk.sh reads the table from here. What du could not read is kept beside it until the next run.
TABLE=/orcd/data/dandi/001/dandi-compute/dandi-compute-global-logs/untracked/work-usage.tsv
ERRORS="$TABLE.errors"
DU_TIMEOUT_SECONDS=21600

# `du` still prints a total for a directory it cannot list, so that is checked first.
if [ ! -d "$WORK" ] || [ ! -r "$WORK" ] || [ ! -x "$WORK" ]; then
    echo "$WORK: not a directory this user can read; the earlier table stays" >&2
    exit 1
fi

measured_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
usage=$(nice -n 19 ionice -c 3 timeout --kill-after=60 "$DU_TIMEOUT_SECONDS" \
    du --block-size=1 --max-depth=1 "$WORK" 2> "$ERRORS")
status=$?

# `du` exits with 1 when a file it was about to read is gone. It prints the directory itself last,
# so without that line it did not get through.
total=$(awk -F '\t' -v work="$WORK" '$2 == work { print $1 }' <<< "$usage")
if [ "$status" -gt 1 ] || [ -z "$total" ]; then
    tail -n 5 "$ERRORS" >&2
    echo "$WORK: not measured (du exited with $status, 124 is the ${DU_TIMEOUT_SECONDS}s limit); the earlier table stays" >&2
    exit 1
fi

# Moved into place in one step, so that disk.sh never copies half a table.
{
    printf 'folder\tbytes\tmeasured_at\n'
    awk -F '\t' -v OFS='\t' -v work="$WORK" -v at="$measured_at" \
        '$2 != work { print substr($2, length(work) + 2), $1, at }' <<< "$usage" |
        sort -t "$(printf '\t')" -k 2,2nr
} > "$TABLE.new" && mv "$TABLE.new" "$TABLE" || exit 1

echo "$WORK: $(numfmt --to=iec "$total") in $(($(wc -l < "$TABLE") - 1)) folders"
echo "Files that could not be read: $(wc -l < "$ERRORS")"
