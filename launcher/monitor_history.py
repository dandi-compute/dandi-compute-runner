"""Summarize a day of squeue snapshots, one JSON line per snapshot, for the Status page's history.

    monitor_history.py --repository DIR --ref REF --output FILE

Reads every snapshot launcher/monitor.sh recorded under monitor/ in REF of the global logs
repository at DIR (a monitor/YYYY-MM-DD day branch) and writes FILE, one line per snapshot, oldest
first. A line holds:

- `t`: when the snapshot was taken, the cluster's wall-clock time (US Eastern), from its record name
- `jobs`: how many of this user's jobs are in each state (`R`, `PD`, ...)
- `pending`: how many pending jobs wait for each reason (`Priority`, `QOSMaxMemoryPerUser`, ...)
- `partitions`: per partition, the memory (GB) and CPUs its running jobs hold (`mem`, `cpu`) and its
  pending jobs ask for (`mem_pending`, `cpu_pending`)
- `qos`: the same per QOS with a per-user cap (MaxTRESPU), with the caps (`mem_cap`, `cpu_cap`). A
  job counts under its own QOS and under its partition's, as SLURM counts it.
- `fairshare`: this user's fair-share factor, from sshare
- `priority`: the lowest, median and highest priority of the pending jobs, from sprio, and the
  median of each part it adds up to
- `fairshare_all`: where this user's fair-share factor stands among the other users of its account
  with recent usage, from fairshare_all.txt: how many there are (`users`), the quartiles of their
  factors (`min`, `p25`, `median`, `p75`, `max`), this user's own (`mine`) and the percentage of
  them with a lower factor than this user's (`percentile`; 0 means everyone else ranks above)
- `queue`: per partition, from priority_all.txt: how many jobs are pending (`pending`), of how many
  users (`users`), how many of them are this user's (`mine`) and the rank of this user's highest
  priority job (`best_rank`, 1 being next in line)
- `runner`: while the runner's own job (dc-man) is pending, its `partition`, its
  `priority` and its `rank` among the `of` jobs pending there, from priority_all.txt

Keys a snapshot has no data for are left out: snapshots from before monitor.sh recorded priority.txt,
fairshare.txt and limits.txt have no `qos`, `fairshare` or `priority`. `fairshare_all`, `queue` and
`runner` are also left out when the tables hold no other user's rows, as where the cluster's
PrivateData setting hides other users, since a rank among this user's own jobs says nothing. Other
users are pseudonyms there; those without a salt all read "other", so `users` counts them as one. A pending job array counts as
one job. The squeue table is read by its header, so older formats with fewer columns read too.

Written for the Python 3 of the login node as well as the jobs' environments, so only the standard
library, and nothing newer than Python 3.6.
"""

import argparse
import json
import os
import re
import statistics
import subprocess
import sys

RECORD_PATTERN = re.compile(r"^monitor/(\d{2})/(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})-[\w.-]+/(stdout|priority\.txt|fairshare\.txt|limits\.txt|priority_all\.txt|fairshare_all\.txt)$")
NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
MEMORY = re.compile(r"^(\d+(?:\.\d+)?)([KMGTP]?)$", re.IGNORECASE)
RUNNER_JOB_NAME = "dc-man"
MEMORY_SCALE_GB = {"K": 1 / (1024 * 1024), "M": 1 / 1024, "G": 1, "T": 1024, "P": 1024 * 1024}


def memory_gb(value):
    """A size as squeue and sacctmgr print it ("256G", "4000M", "512") in GB; a bare number is MB."""
    match = MEMORY.match((value or "").strip())
    if not match:
        return None
    return float(match.group(1)) * MEMORY_SCALE_GB[(match.group(2) or "M").upper()]


def tres(text):
    """The memory (GB) and CPUs of a TRES list such as "cpu=512,mem=4000G,gres/gpu=8"."""
    parts = {}
    for part in (text or "").split(","):
        name, _, value = part.partition("=")
        if name == "mem" and memory_gb(value) is not None:
            parts["mem"] = memory_gb(value)
        elif name == "cpu" and value.isdigit():
            parts["cpu"] = int(value)
    return parts


def squeue_table(text):
    """squeue's fixed-width table as a list of {header: cell}, or None when it is not one.

    The columns are the runs of positions that are not blank on any line, as the Status page reads it.
    """
    lines = [line.rstrip() for line in (text or "").split("\n") if line.strip()]
    if not lines:
        return None
    width = max(len(line) for line in lines)
    used = [False] * width
    for line in lines:
        for index, character in enumerate(line):
            if character != " ":
                used[index] = True
    spans = []
    index = 0
    while index < width:
        if not used[index]:
            index += 1
            continue
        start = index
        while index < width and used[index]:
            index += 1
        spans.append((start, index))
    labels = lines[0].split()
    # NODELIST(REASON) is last and a pending reason can hold spaces ("(ReqNodeNotAvail, Reserved
    # for maintenance)"), so whatever runs past its start is that one column.
    if len(spans) > len(labels) > 0 and labels[-1].startswith("NODELIST"):
        spans = spans[: len(labels) - 1] + [(spans[len(labels) - 1][0], spans[-1][1])]
    if len(spans) != len(labels):
        return None
    return [{label: line[start:end].strip() for label, (start, end) in zip(labels, spans)} for line in lines[1:]]


def pipe_tables(text):
    """The "|"-separated tables of a file, blank-line separated, each as a list of {HEADER: cell}."""
    tables = []
    for block in re.split(r"\n\s*\n", text or ""):
        lines = [line for line in block.split("\n") if line.strip()]
        if len(lines) < 2 or "|" not in lines[0]:
            continue
        labels = [cell.strip().upper() for cell in lines[0].split("|")]
        rows = []
        for line in lines[1:]:
            cells = [cell.strip() for cell in line.split("|")]
            rows.append({label: cells[index] if index < len(cells) else "" for index, label in enumerate(labels)})
        tables.append(rows)
    return tables


def quantile(values, fraction):
    """The quantile of sorted VALUES at FRACTION (0 to 1), interpolated linearly between neighbours."""
    position = (len(values) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (position - low)


def fairshare_standing(rows, me):
    """`fairshare_all`: this user's fair-share factor among the other users' in fairshare_all.txt."""
    mine = next((float(row["FAIRSHARE"]) for row in rows if row.get("USER") == me and NUMBER.match(row.get("FAIRSHARE", ""))), None)
    others = sorted(float(row["FAIRSHARE"]) for row in rows if row.get("USER") not in ("", me) and NUMBER.match(row.get("FAIRSHARE", "")))
    if mine is None or not others:
        return None
    standing = {"users": len(others), "mine": mine, "percentile": round(100 * sum(value < mine for value in others) / len(others), 1)}
    for key, fraction in (("min", 0), ("p25", 0.25), ("median", 0.5), ("p75", 0.75), ("max", 1)):
        standing[key] = round(quantile(others, fraction), 6)
    return standing


def queue_standing(rows, my_jobs, runner_job):
    """`queue` and `runner`: where this user's pending jobs rank in each partition of priority_all.txt.

    A job's rank in a partition is one more than the number of jobs there with a higher priority.
    """
    rows = [row for row in rows if NUMBER.match(row.get("PRIORITY", "")) and row.get("PARTITION")]
    if not any(row.get("JOBID") not in my_jobs for row in rows):
        return None, None
    by_partition = {}
    for row in rows:
        by_partition.setdefault(row["PARTITION"], []).append(row)
    queue = {}
    runner = None
    for partition, members in sorted(by_partition.items()):
        priorities = [float(row["PRIORITY"]) for row in members]

        def rank(priority):
            return 1 + sum(other > priority for other in priorities)

        mine = [float(row["PRIORITY"]) for row in members if row.get("JOBID") in my_jobs]
        entry = {"pending": len(members), "users": len({row.get("USER", "") for row in members}), "mine": len(mine)}
        if mine:
            entry["best_rank"] = rank(max(mine))
        queue[partition] = entry
        for row in members:
            if runner_job and row.get("JOBID") == runner_job:
                candidate = {"partition": partition, "priority": float(row["PRIORITY"]), "rank": rank(float(row["PRIORITY"])), "of": len(members)}
                if runner is None or candidate["rank"] < runner["rank"]:
                    runner = candidate
    return queue, runner


def jobs_of(table):
    jobs = []
    for row in table:
        state = row.get("ST", row.get("STATE", ""))
        nodes = int(row["NODES"]) if row.get("NODES", "").isdigit() else 1
        cpu_cell = row.get("CPUS", row.get("CP", ""))
        cpus = int(cpu_cell) if cpu_cell.isdigit() else 0
        memory_cell = row.get("MIN_MEMORY", "")
        per_cpu = memory_cell[-1:].lower() == "c"
        memory = memory_gb(memory_cell[:-1] if per_cpu else memory_cell)
        reason_cell = next((cell for label, cell in row.items() if label.startswith("NODELIST")), "")
        reason = None
        if state == "PD" and reason_cell.startswith("("):
            reason = reason_cell.strip("()").split(",")[0].strip() or None
        jobs.append(
            {
                "id": row.get("JOBID", ""),
                "name": row.get("NAME", ""),
                "partition": row.get("PARTITION", ""),
                "state": state,
                "cpu": cpus,
                "mem": None if memory is None else memory * (cpus if per_cpu else nodes),
                "qos": row.get("QOS", ""),
                "reason": reason,
            }
        )
    return jobs


def add_usage(totals, job):
    key_mem, key_cpu = ("mem", "cpu") if job["state"] == "R" else ("mem_pending", "cpu_pending")
    totals[key_mem] = totals.get(key_mem, 0) + (job["mem"] or 0)
    totals[key_cpu] = totals.get(key_cpu, 0) + job["cpu"]


def rounded(values):
    return {key: round(value, 1) if isinstance(value, float) else value for key, value in values.items()}


def summarize(time, files):
    """One snapshot's line, from its record's files ({name: text}); None when its squeue does not read."""
    table = squeue_table(files.get("stdout"))
    if table is None:
        return None
    jobs = jobs_of(table)
    line = {"t": time, "jobs": {}, "pending": {}, "partitions": {}}
    for job in jobs:
        line["jobs"][job["state"]] = line["jobs"].get(job["state"], 0) + 1
        if job["state"] == "PD":
            reason = job["reason"] or "unknown"
            line["pending"][reason] = line["pending"].get(reason, 0) + 1
        if job["state"] in ("R", "PD") and job["partition"]:
            add_usage(line["partitions"].setdefault(job["partition"], {}), job)

    limits = pipe_tables(files.get("limits.txt"))
    if limits:
        partition_qos = {}
        caps = {}
        for rows in limits:
            for row in rows:
                if row.get("PARTITION"):
                    partition_qos[row["PARTITION"]] = row.get("QOS", "")
                elif row.get("NAME"):
                    cap = tres(row.get("MAXTRESPU"))
                    if cap:
                        caps[row["NAME"]] = cap
        qos = {}
        for job in jobs:
            if job["state"] not in ("R", "PD"):
                continue
            names = {job["qos"], partition_qos.get(job["partition"], "")} & set(caps)
            for name in names:
                add_usage(qos.setdefault(name, {}), job)
        for name, totals in qos.items():
            for part, value in caps[name].items():
                totals[part + "_cap"] = value
        if qos:
            line["qos"] = {name: rounded(totals) for name, totals in sorted(qos.items())}

    me = os.environ.get("USER", "")
    for rows in pipe_tables(files.get("fairshare.txt"))[:1]:
        row = next((row for row in rows if row.get("USER")), rows[0] if rows else {})
        me = row.get("USER") or me
        if NUMBER.match(row.get("FAIRSHARE", "")):
            line["fairshare"] = float(row["FAIRSHARE"])

    for rows in pipe_tables(files.get("fairshare_all.txt"))[:1]:
        standing = fairshare_standing(rows, me)
        if standing:
            line["fairshare_all"] = standing

    for rows in pipe_tables(files.get("priority_all.txt"))[:1]:
        # A pending job array is 28331361_[5-1000%10] in squeue and 28331361 in sprio.
        my_jobs = {job["id"].split("_")[0] for job in jobs if job["id"]}
        runner_job = next((job["id"].split("_")[0] for job in jobs if job["name"] == RUNNER_JOB_NAME and job["state"] == "PD"), None)
        queue, runner = queue_standing(rows, my_jobs, runner_job)
        if queue:
            line["queue"] = queue
        if runner:
            line["runner"] = runner

    for rows in pipe_tables(files.get("priority.txt"))[:1]:
        priorities = [float(row["PRIORITY"]) for row in rows if NUMBER.match(row.get("PRIORITY", ""))]
        if priorities:
            priority = {"min": min(priorities), "median": statistics.median(priorities), "max": max(priorities)}
            for part in ("AGE", "FAIRSHARE", "JOBSIZE", "PARTITION_FACTOR", "QOS"):
                values = [float(row[part]) for row in rows if NUMBER.match(row.get(part, ""))]
                if values:
                    priority[part.lower()] = statistics.median(values)
            line["priority"] = rounded(priority)

    line["partitions"] = {name: rounded(totals) for name, totals in sorted(line["partitions"].items())}
    return line


def git(repository, *arguments, **keywords):
    return subprocess.run(["git", "-C", repository] + list(arguments), stdout=subprocess.PIPE, check=True, **keywords)


def read_records(repository, ref):
    """{time: {file name: text}} for every snapshot under monitor/ in REF."""
    listing = git(repository, "ls-tree", "-r", "--name-only", ref, "--", "monitor/").stdout.decode()
    wanted = {}
    for path in listing.split("\n"):
        match = RECORD_PATTERN.match(path)
        if match:
            year, month, day, hour, minute, second = match.group(2, 3, 4, 5, 6, 7)
            time = "{}-{}-{}T{}:{}:{}".format(year, month, day, hour, minute, second)
            wanted[path] = (time, match.group(8))
    if not wanted:
        return {}
    paths = sorted(wanted)
    batch = git(repository, "cat-file", "--batch", input="".join("{}:{}\n".format(ref, path) for path in paths).encode()).stdout
    records = {}
    offset = 0
    for path in paths:
        header_end = batch.index(b"\n", offset)
        header = batch[offset:header_end].split()
        offset = header_end + 1
        if len(header) < 3 or header[1] != b"blob":
            continue
        size = int(header[2])
        time, name = wanted[path]
        records.setdefault(time, {})[name] = batch[offset : offset + size].decode("utf-8", "replace")
        offset += size + 1
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--repository", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--output", required=True)
    arguments = parser.parse_args()
    records = read_records(arguments.repository, arguments.ref)
    lines = [summarize(time, files) for time, files in sorted(records.items())]
    lines = [line for line in lines if line is not None]
    with open(arguments.output, "w") as output:
        for line in lines:
            output.write(json.dumps(line, separators=(",", ":"), sort_keys=True) + "\n")
    print("{}: {} snapshots".format(arguments.ref, len(lines)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
