#!/bin/bash
#
# submit_submitter.sh - Keep the runner's Slurm job (launcher/launch_submitter.sh) going, with a
# standby queued before the running one reaches its time limit. Run by the crontab every minute.
#
# - With no DANDI-Compute-Submitter job pending or running, it submits one.
# - With exactly one, running with no more than STANDBY_LEAD_MINUTES left, it submits a standby.
#   The standby waits its turn in the queue while the runner still works. Once it starts, it
#   waits on the runner's lock (flocks/submitter.lock) and takes over seconds after the old job
#   ends, so a relaunch at the time limit no longer leaves the runner offline for the queue wait.
# - Otherwise it submits nothing. With two, the standby is already there.
#
# The lead covers the queue wait. From November to December 2026 the job waited no more than about
# 17 minutes. A standby that starts early only holds its 1 CPU and 4 GB idle until the lock frees.
# A preempted runner is requeued by Slurm under its own job ID. That is still a pending job of this
# name, so nothing else is submitted, and the gap after a preemption is still the queue wait.
#
# This script's own lock, flocks/submitter-cron.lock, is separate from the runner's. Before, the
# cron entry took the runner's lock for its check, so a runner job that started in the same seconds
# found the lock held and exited, and the next one had to wait in the queue again.

set -uo pipefail

JOB_NAME=DANDI-Compute-Submitter
STANDBY_LEAD_MINUTES=${STANDBY_LEAD_MINUTES:-30}
SCRIPT=/orcd/data/dandi/001/dandi-compute/dandi-compute-runner/launcher/launch_submitter.sh

# Seconds in a squeue %L time: [days-][hours:]minutes:seconds. UNLIMITED, NOT_SET and INVALID
# give nothing.
seconds_left() {
    local time=$1 days=0 parts
    [[ "$time" =~ ^[0-9:-]+$ ]] || return 1
    if [[ "$time" == *-* ]]; then
        days=${time%%-*}
        time=${time#*-}
    fi
    IFS=: read -r -a parts <<< "$time"
    while [ "${#parts[@]}" -lt 3 ]; do
        parts=(0 "${parts[@]}")
    done
    echo $((10#$days * 86400 + 10#${parts[0]} * 3600 + 10#${parts[1]} * 60 + 10#${parts[2]}))
}

if ! jobs=$(squeue --me --noheader --name="$JOB_NAME" --states=PD,CF,R --format="%T %L"); then
    echo "$(date): squeue failed, submitting nothing"
    exit 1
fi
count=$(printf '%s\n' "$jobs" | grep -c .)

if [ "$count" -eq 1 ]; then
    read -r state left <<< "$jobs"
    if [ "$state" != RUNNING ] || ! seconds=$(seconds_left "$left") \
        || [ "$seconds" -gt $((STANDBY_LEAD_MINUTES * 60)) ]; then
        exit 0
    fi
    echo "$(date): ${JOB_NAME} has ${left} left, submitting a standby"
elif [ "$count" -gt 1 ]; then
    exit 0
fi

exec sbatch --output=/dev/null --error=/dev/null "$SCRIPT"
