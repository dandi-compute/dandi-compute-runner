#!/bin/bash
#
# Record a snapshot of this user's SLURM jobs in the global logs repository, under monitor/ on
# the day's branch. Run by the crontab on the login node every 5 minutes; it is a script rather
# than a crontab line because cron cannot take the `%` in squeue's format. `--me` makes every job
# this user's, so the format leaves out the USER column. squeue cuts every field to its width, and
# a pending job array's ID carries its task range and throttle (28331361_[5-1000%10]), so JOBID is
# kept wide enough for one. PRIORITY is the job's priority, and QOS the quality of service whose
# limits hold it when its reason is one of the QOSMax... ones.
#
# Beside the output, in the record's own directory, go five tables the Status page of
# dandi-compute-page reads. Each is "|"-separated with a header line, and a table that could not
# be made is left out, with its command's error in {name}.stderr.
#   priority.txt  sprio for this user's pending jobs: the weighted parts their priority adds up to
#   fairshare.txt sshare for this user: shares, usage and the fair-share factor
#   limits.txt    the limits of the partitions the jobs run on and of every QOS this user's jobs
#                 can run under, from scontrol and sacctmgr. They seldom change, so they are asked
#                 for at most once an hour and kept in between.
#   priority_all.txt     sprio for every pending job in the partitions this user's jobs queue in
#                        (QUEUE_PARTITIONS), with its user: where this user's jobs, and the runner's
#                        own job (dc-man), rank among everyone's. Only this user's
#                        jobs keep their job ID.
#   fairshare_all.txt    sshare for every user of this user's account (ACCOUNT) with any recent
#                        usage, and this user. It changes slowly, so it too is asked for at most once
#                        an hour, and it is left out once the last copy is two hours old.
#   reservations.txt     the cluster's reservations (scontrol show reservation), such as a
#                        maintenance window that holds every pending job: name, state, start, end,
#                        duration, partition, nodes and flags. Unlike the others it is kept when it
#                        is the header alone, which means there are no reservations.
# The cluster's PrivateData setting decides whether other users' jobs and shares can be seen at
# all; where they cannot, those two tables hold this user's rows only, or are left out.
# The global logs repository is public, so other users never appear by name: each is a pseudonym,
# "u" and the start of a SHA-256 of a secret salt (SALT, made on first use, never committed) and
# the user name, the same from one snapshot to the next, or "other" when there is no salt.
# This user appears by name, as in fairshare.txt; the limits are the cluster's configuration.
#
# Run on its own it records itself; record.sh runs it again, recorded, for the snapshot.
if [ -z "${DANDI_COMPUTE_RECORDED:-}" ]; then
    exec /orcd/data/dandi/001/dandi-compute/dandi-compute-runner/launcher/record.sh monitor squeue -- "$0"
fi

set -uo pipefail

PARTITIONS=(mit_normal mit_normal_gpu mit_preemptable)
QUEUE_PARTITIONS=(mit_normal mit_preemptable)
ACCOUNT=${MONITOR_ACCOUNT:-mit_general}
UNTRACKED=/orcd/data/dandi/001/dandi-compute/dandi-compute-global-logs/untracked
LIMITS_CACHE=${MONITOR_LIMITS_CACHE:-$UNTRACKED/monitor-limits.txt}
LIMITS_MAX_AGE_MINUTES=60
FAIRSHARE_ALL_CACHE=${MONITOR_FAIRSHARE_ALL_CACHE:-$UNTRACKED/monitor-fairshare-all.txt}
FAIRSHARE_ALL_MAX_AGE_MINUTES=60
FAIRSHARE_ALL_STALE_MINUTES=120
SALT=${MONITOR_SALT:-$UNTRACKED/monitor-user-salt}
ME="${USER:-$(id -un)}"

squeue --me --format="%.30i %15P %40j %.2t %.10M %.6D %.2C %.10m %.10Q %10q %R"
status=$?

# DANDI_COMPUTE_RECORD_DIRECTORY is the record's own directory (see launcher/record.sh). Without
# it, as when run by hand under record.sh's DANDI_COMPUTE_RECORDED, only the queue is shown.
RECORD="${DANDI_COMPUTE_RECORD_DIRECTORY:-}"
[ -n "$RECORD" ] && [ -d "$RECORD" ] || exit "$status"

# Runs a command that prints one table and writes it to {name}.txt. A command that fails, or
# prints only its header, leaves no table, and what it wrote to stderr goes to {name}.stderr.
table() {
    local name="$1"
    shift
    local output errors
    errors=$(mktemp)
    if output=$("$@" 2> "$errors") && [ "$(printf '%s\n' "$output" | grep -c .)" -gt 1 ]; then
        printf '%s\n' "$output" > "$RECORD/$name.txt"
    fi
    [ -s "$errors" ] && cp "$errors" "$RECORD/$name.stderr"
    rm -f "$errors"
}

# sprio prints a row per partition a job may run in. Its own header is made of the format's
# widths, so it is left out for one in the same "|"-separated form as the rows.
pending_priority() {
    local rows
    rows=$(sprio -h -u "$ME" -o "%i|%r|%Y|%A|%F|%J|%P|%Q|%N") || return
    echo "JOBID|PARTITION|PRIORITY|AGE|FAIRSHARE|JOBSIZE|PARTITION_FACTOR|QOS|NICE"
    printf '%s\n' "$rows" | tr -d ' '
}
table priority pending_priority

table fairshare sshare -U -P -o Account,User,RawShares,NormShares,RawUsage,NormUsage,EffectvUsage,FairShare,LevelFS

# The cluster's reservations, a row each; the header alone when scontrol says there are none, which
# some versions report with a non-zero exit status. The users and accounts a reservation is for are
# left out, as they could name other users.
cluster_reservations() {
    local output
    if ! output=$(scontrol -o show reservation 2>&1) || ! printf '%s\n' "$output" | grep -q 'ReservationName='; then
        if printf '%s\n' "$output" | grep -qi 'no reservations'; then
            echo "NAME|STATE|STARTTIME|ENDTIME|DURATION|PARTITION|NODECNT|NODES|FLAGS"
            return 0
        fi
        printf '%s\n' "$output" >&2
        return 1
    fi
    echo "NAME|STATE|STARTTIME|ENDTIME|DURATION|PARTITION|NODECNT|NODES|FLAGS"
    local line pair pairs
    while IFS= read -r line; do
        # Read into an array rather than split unquoted, so that Nodes=node[1-4] is not a glob.
        read -ra pairs <<< "$line"
        local -A field=()
        for pair in "${pairs[@]}"; do
            field["${pair%%=*}"]="${pair#*=}"
        done
        echo "${field[ReservationName]:-}|${field[State]:-}|${field[StartTime]:-}|${field[EndTime]:-}|${field[Duration]:-}|${field[PartitionName]:-}|${field[NodeCnt]:-}|${field[Nodes]:-}|${field[Flags]:-}"
        unset field
    done < <(printf '%s\n' "$output" | grep 'ReservationName=')
}
reservations_errors=$(mktemp)
if reservations=$(cluster_reservations 2> "$reservations_errors"); then
    printf '%s\n' "$reservations" > "$RECORD/reservations.txt"
fi
[ -s "$reservations_errors" ] && cp "$reservations_errors" "$RECORD/reservations.stderr"
rm -f "$reservations_errors"

# The salt of the pseudonyms, made on first use and readable by this user only; empty without one.
salt() {
    if [ ! -s "$SALT" ]; then
        (umask 077 && mkdir -p "$(dirname "$SALT")" && head -c 32 /dev/urandom | sha256sum | cut -c1-64 > "$SALT") 2> /dev/null
    fi
    cat "$SALT" 2> /dev/null
}

# Reads a "|"-separated table with a header line and replaces, in column COLUMN, every user but
# this one by its pseudonym.
pseudonymize() {
    local column="$1" input key aliases
    input=$(cat)
    key=$(salt)
    aliases=$(printf '%s\n' "$input" | awk -F'|' -v c="$column" -v me="$ME" 'NR > 1 && $c != "" && $c != me { print $c }' |
        sort -u | while IFS= read -r user; do
            if [ -n "$key" ]; then
                printf '%s|u%s\n' "$user" "$(printf '%s:%s' "$key" "$user" | sha256sum | cut -c1-10)"
            else
                printf '%s|other\n' "$user"
            fi
        done)
    awk -F'|' -v OFS='|' -v c="$column" -v me="$ME" '
        FILENAME == ARGV[1] { if ($0 != "") alias[$1] = $2; next }
        FNR > 1 && $c != "" && $c != me { $c = ($c in alias) ? alias[$c] : "other" }
        { print }' <(printf '%s\n' "$aliases") <(printf '%s\n' "$input")
}

# sprio for every pending job in QUEUE_PARTITIONS, whoever's, a row per job and partition.
queue_priority() {
    local rows partitions
    partitions=$(IFS=,; echo "${QUEUE_PARTITIONS[*]}")
    rows=$(sprio -h -p "$partitions" -o "%i|%u|%r|%Y|%A|%F|%J|%P|%Q") || return
    # Other users' job IDs are left blank: anyone on the cluster could look one up and find its user.
    {
        echo "JOBID|USER|PARTITION|PRIORITY|AGE|FAIRSHARE|JOBSIZE|PARTITION_FACTOR|QOS"
        printf '%s\n' "$rows" | tr -d ' ' | awk -F'|' -v OFS='|' -v me="$ME" '$2 != me { $1 = "" } { print }'
    } | pseudonymize 2
}
table priority_all queue_priority

# sshare for every user of ACCOUNT with any recent usage (RawUsage above 0), and this user; the
# rows of the accounts themselves, and of the many users with no usage, are left out. So is the
# Account column, which could name another user's group.
account_fairshare() {
    local rows
    rows=$(sshare -a -A "$ACCOUNT" -P -o User,NormShares,RawUsage,EffectvUsage,FairShare) || return
    printf '%s\n' "$rows" | sed 's/^ *//' |
        awk -F'|' -v me="$ME" 'NR == 1 { print; next } $1 != "" && ($1 == me || $3 + 0 > 0)' |
        pseudonymize 1
}

refresh_fairshare_all() {
    [ -s "$FAIRSHARE_ALL_CACHE" ] && [ -z "$(find "$FAIRSHARE_ALL_CACHE" -mmin +"$FAIRSHARE_ALL_MAX_AGE_MINUTES" 2> /dev/null)" ] && return 0
    local fresh
    fresh=$(account_fairshare 2> "$RECORD/fairshare_all.stderr") || return 0
    [ "$(printf '%s\n' "$fresh" | grep -c .)" -gt 1 ] || return 0
    mkdir -p "$(dirname "$FAIRSHARE_ALL_CACHE")" && printf '%s\n' "$fresh" > "$FAIRSHARE_ALL_CACHE"
}
refresh_fairshare_all
[ -s "$RECORD/fairshare_all.stderr" ] || rm -f "$RECORD/fairshare_all.stderr"
[ -s "$FAIRSHARE_ALL_CACHE" ] && [ -z "$(find "$FAIRSHARE_ALL_CACHE" -mmin +"$FAIRSHARE_ALL_STALE_MINUTES" 2> /dev/null)" ] &&
    cp "$FAIRSHARE_ALL_CACHE" "$RECORD/fairshare_all.txt"

# The partitions' own limits, and the QOS of the partitions and of this user's associations.
cluster_limits() {
    local partition line qos_names
    echo "PARTITION|QOS|MAXTIME|MAXNODES|MAXMEMPERNODE|MAXCPUSPERNODE|DEFMEMPERCPU|TRES"
    qos_names=()
    for partition in "${PARTITIONS[@]}"; do
        line=$(scontrol -o show partition "$partition" 2> /dev/null) || continue
        local -A field=()
        local pair
        for pair in $line; do
            field["${pair%%=*}"]="${pair#*=}"
        done
        echo "${partition}|${field[QoS]:-}|${field[MaxTime]:-}|${field[MaxNodes]:-}|${field[MaxMemPerNode]:-}|${field[MaxCPUsPerNode]:-}|${field[DefMemPerCPU]:-}|${field[TRES]:-}"
        [ -n "${field[QoS]:-}" ] && [ "${field[QoS]}" != "N/A" ] && qos_names+=("${field[QoS]}")
        unset field
    done
    local association
    association=$(sacctmgr -nP show association where user="$ME" format=QOS 2> /dev/null | tr ',' '\n')
    mapfile -t -O "${#qos_names[@]}" qos_names < <(printf '%s\n' "$association" | grep .)
    [ "${#qos_names[@]}" -gt 0 ] || return 0
    local names
    names=$(printf '%s\n' "${qos_names[@]}" | sort -u | paste -sd,)
    echo
    sacctmgr -P show qos where name="$names" \
        format=Name,Priority,MaxTRESPU,MaxJobsPU,MaxSubmitPU,MaxTRES,MaxWall,GrpTRES,GrpJobs
}

refresh_limits() {
    [ -s "$LIMITS_CACHE" ] && [ -z "$(find "$LIMITS_CACHE" -mmin +"$LIMITS_MAX_AGE_MINUTES" 2> /dev/null)" ] && return 0
    local fresh
    fresh=$(cluster_limits) || return 0
    [ "$(printf '%s\n' "$fresh" | grep -c .)" -gt 1 ] || return 0
    mkdir -p "$(dirname "$LIMITS_CACHE")" && printf '%s\n' "$fresh" > "$LIMITS_CACHE"
}
refresh_limits 2> /dev/null
# Git keeps one copy of the file for as long as it does not change.
[ -s "$LIMITS_CACHE" ] && cp "$LIMITS_CACHE" "$RECORD/limits.txt"

exit "$status"
