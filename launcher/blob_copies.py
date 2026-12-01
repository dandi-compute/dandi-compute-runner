"""Keep, for good, the ledger of every blob the blob backup copied, and report the blobs copied twice.

The blob backup (DANDI-Backup-Blobs, see launcher/backup.sh) copies a blob only when the mirror has no
copy of the bucket's size (`s5cmd cp --if-size-differ`), so each blob should be copied once, ever.
s5cmd writes a `cp s3://dandiarchive/blobs/<key> <local path>` line to the task's log for each blob it
copies, but the logs are deleted after 30 days. This keeps what they say for good:

    blob_copies.py ingest [--log-directory DIR] [--ledger FILE] [--repeats FILE] ...
    blob_copies.py report [--ledger FILE] [--days DAYS] [--shown N]

`ingest` appends to LEDGER one line per `cp` line of the logs not read yet, in the order the array
jobs, tasks and lines come, with these tab-separated columns:

- `copied_after`, `copied_before`: when it was copied, as closely as the log says. s5cmd writes no
  time, so it is after the task's last `starting backup_blobs task` line before it (empty when there is
  none) and before the log's modification time when it was read. All times are UTC.
- `key`: the blob's key in the bucket, `blobs/...`.
- `job`: the array job and task, `<array job>_<task>`, whose log is DANDI-Backup-Blobs-<job>.log.
- `offset`: where the line ends in that log. With `job`, it is what makes ingesting idempotent: a log
  is read from the furthest offset the ledger has for it, or the offsets cache (`<ledger>.offsets`,
  which also remembers logs with no `cp` line) if further, so a run cut short never counts a line twice.
- `size`: the size of the local copy when it was read, empty when it could not be read.
- `copy`: 1 for a blob's first copy, 2 for its second, and so on.
- `explanation`: for a copy after the first, why it was copied again, or `unexplained`:
  - `checksum-deleted <time>`: DANDI-Verify-Checksums found the copy before not matching the bucket and
    deleted it (a `deleted` event in its ledger, checksum_mismatches.tsv) after that copy was made.
  - `not-in-bucket-<event> <time>`: the copy before was deleted from the mirror, or went from it, as no
    longer in the bucket (a `deleted` or `gone` event of not_in_bucket.tsv), and the blob came back.
  - `size-changed <size before> <size now>`: the copy before had another size when it was read, so the
    blob changed in the bucket. Only seen when the two copies were read at different times.
  Every copy after the first also goes, with the job and time of the copy before, to REPEATS, which is
  small enough to publish (launcher/publish_checksum_mismatches.sh blob-copy-repeats).

The first `ingest` reads every log still there (up to 30 days of them), so the ledger starts as far back
as the logs do. The blob backup's own logs are written as it runs: only complete lines are read, and the
rest at the next run. A lock keeps two runs from ingesting at once. launcher/backup.sh ingests before it
deletes old logs, at every submission, and the Check backup workflow before it reports.

`report` reads the ledger and says how many blobs were copied ever and in the last DAYS days, how many
were copied more than once, with examples, and exits 1 when a copy in the last DAYS days was unexplained.

Written for the Python 3 of the login node as well as the jobs' environments, so only the standard
library, and nothing newer than Python 3.6.
"""

import argparse
import calendar
import collections
import datetime
import fcntl
import os
import re
import sys
import time

BACKUP_DIRECTORY = "/orcd/data/dandi/001/backup"
LOG_DIRECTORY = BACKUP_DIRECTORY + "/logs"
LEDGER = BACKUP_DIRECTORY + "/blob_copies.tsv"
REPEATS = BACKUP_DIRECTORY + "/blob_copy_repeats.tsv"
# Simple-s3-backup's ledgers of the blobs it deleted from the mirror, which explain a copy made again.
CHECKSUM_LEDGER = BACKUP_DIRECTORY + "/checksum_mismatches.tsv"
NOT_IN_BUCKET_RECORD = BACKUP_DIRECTORY + "/not_in_bucket.tsv"
BLOB_JOB = "DANDI-Backup-Blobs"

LEDGER_COLUMNS = ("copied_after", "copied_before", "key", "job", "offset", "size", "copy", "explanation")
REPEAT_COLUMNS = LEDGER_COLUMNS + ("previous_job", "previous_copied_after", "previous_copied_before", "previous_size")
UNEXPLAINED = "unexplained"
COPY_PREFIX = "s3://dandiarchive/"
LOG_NAME = re.compile(re.escape(BLOB_JOB) + r"-(\d+)_(\d+)\.log$")
STARTING = re.compile(r"^(\S+) starting backup_blobs task ")
ISO_TIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def parse_time(text):
    """Seconds since the epoch of an ISO 8601 time (UTC without an offset), or None."""
    match = ISO_TIME.match(text.strip())
    if not match:
        return None
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    seconds = calendar.timegm((year, month, day, hour, minute, second))
    offset = match.group(7)
    if offset and offset != "Z":
        sign = -1 if offset[0] == "-" else 1
        digits = offset[1:].replace(":", "")
        seconds -= sign * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
    return seconds


def format_time(seconds):
    return "" if seconds is None else time.strftime(TIME_FORMAT, time.gmtime(seconds))


def read_tsv(path, columns):
    """The rows of a tab-separated file with these columns, as dicts; malformed lines are skipped."""
    with open(path, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if not line.endswith("\n"):
                break  # still being written
            fields = line[:-1].split("\t")
            if len(fields) != len(columns) or fields[0] == columns[0]:
                continue
            yield dict(zip(columns, fields))


def read_deletions(checksum_ledger, not_in_bucket_record):
    """Each blob's deletions from the mirror, as (time, label) sorted by time, from both ledgers."""
    deletions = collections.defaultdict(list)
    sources = (
        (checksum_ledger, ("time", "event", "key", "path", "observed", "expected", "job"), {"deleted": "checksum-deleted"}),
        (not_in_bucket_record, ("time", "event", "key", "path", "job"), {"deleted": "not-in-bucket-deleted", "gone": "not-in-bucket-gone"}),
    )
    for path, columns, labels in sources:
        if not os.path.exists(path):
            continue  # nothing recorded yet; one that is there but unreadable stops the ingestion
        for row in read_tsv(path, columns):
            if row["event"] in labels:
                seconds = parse_time(row["time"])
                if seconds is not None:
                    deletions[row["key"]].append((seconds, labels[row["event"]] + " " + format_time(seconds)))
    for events in deletions.values():
        events.sort()
    return deletions


def explain(previous, copied_before, size, deletions):
    """Why a blob copied before (`previous`, a ledger row) was copied again, or UNEXPLAINED."""
    after = parse_time(previous["copied_after"])
    for seconds, label in deletions:
        # Deleted after the copy before was made (or could have been), and before this one was seen.
        if (after is None or seconds >= after) and (copied_before is None or seconds <= copied_before):
            return label
    if previous["size"] and size and previous["size"] != size:
        return "size-changed {} {}".format(previous["size"], size)
    return UNEXPLAINED


def blob_logs(log_directory):
    """The blob backup task logs in the directory, as (array job, task, name), in that order."""
    logs = []
    for name in os.listdir(log_directory):
        match = LOG_NAME.match(name)
        if match:
            logs.append((int(match.group(1)), int(match.group(2)), name))
    return sorted(logs)


def read_offsets(path):
    """The offsets cache: for each log read, by its job, (offset read up to, time of its task's last start)."""
    offsets = {}
    if os.path.exists(path):
        with open(path) as stream:
            for line in stream:
                fields = line.rstrip("\n").split("\t")
                if len(fields) == 3 and fields[1].isdigit():
                    offsets[fields[0]] = (int(fields[1]), parse_time(fields[2]))
    return offsets


def new_copies(log_directory, start_offsets, cached, now):
    """
    The `cp` lines of each log past its start offset, and, for each log, the offset after its last
    complete line and the time of its task's last start before it.
    """
    copies = []
    ends = {}
    for array_job, task, name in blob_logs(log_directory):
        job = "{}_{}".format(array_job, task)
        path = os.path.join(log_directory, name)
        try:
            with open(path, "rb") as stream:
                status = os.fstat(stream.fileno())
                start = start_offsets.get(job, 0)
                copied_after = None
                if start > status.st_size:
                    print("[WARNING] {} is shorter ({} bytes) than what was read of it ({}); it is read from its end on."
                          .format(path, status.st_size, start))
                    ends[job] = (status.st_size, None)
                    continue
                if job in cached and cached[job][0] == start:
                    copied_after = cached[job][1]
                elif start > 0:
                    # The time of the task's last start before where reading resumes.
                    for line in stream.read(start).split(b"\n"):
                        match = STARTING.match(line.decode("utf-8", "replace"))
                        if match:
                            copied_after = parse_time(match.group(1))
                stream.seek(start)
                data = stream.read()
        except OSError as error:
            print("[WARNING] could not read {}: {}".format(path, error))
            continue
        # Seen no later than the log's last change, nor than now.
        copied_before = min(int(status.st_mtime), now)
        offset = start
        for raw in data.split(b"\n")[:-1]:  # the last piece is an incomplete line, or empty
            offset += len(raw) + 1
            line = raw.decode("utf-8", "replace")
            match = STARTING.match(line)
            if match:
                copied_after = parse_time(match.group(1))
                continue
            fields = line.split()
            if len(fields) >= 3 and fields[0] == "cp" and fields[1].startswith(COPY_PREFIX + "blobs/"):
                copies.append({
                    "copied_after": format_time(copied_after),
                    "copied_before": format_time(copied_before),
                    "key": fields[1][len(COPY_PREFIX):],
                    "job": job,
                    "offset": str(offset),
                    "local_path": fields[2],
                })
        ends[job] = (offset, copied_after)
    return copies, ends


def file_size(path):
    try:
        return str(os.stat(path).st_size)
    except OSError:
        return ""


def append_lines(path, columns, rows):
    """Append the rows, after the header when the file is new, after a newline if a run cut one short."""
    with open(path, "ab+") as stream:
        end = stream.seek(0, os.SEEK_END)
        text = ""
        if end == 0:
            text = "\t".join(columns) + "\n"
        else:
            stream.seek(end - 1)
            if stream.read(1) != b"\n":
                text = "\n"
        text += "".join("\t".join(" ".join(row[column].split()) for column in columns) + "\n" for row in rows)
        stream.seek(0, os.SEEK_END)
        stream.write(text.encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())


def ingest(arguments):
    now = int(time.time())
    if not os.path.isdir(arguments.log_directory):
        print("No log directory {}; nothing to ingest.".format(arguments.log_directory))
        return 0
    lock = open(arguments.ledger + ".lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX)

    # Where each log was read up to: the furthest of the ledger's own lines and the offsets cache.
    cached = read_offsets(arguments.offsets)
    start_offsets = dict((job, offset) for job, (offset, _) in cached.items())
    if os.path.exists(arguments.ledger):
        for row in read_tsv(arguments.ledger, LEDGER_COLUMNS):
            if row["offset"].isdigit() and int(row["offset"]) > start_offsets.get(row["job"], 0):
                start_offsets[row["job"]] = int(row["offset"])

    copies, ends = new_copies(arguments.log_directory, start_offsets, cached, now)
    rows = []
    repeats = []
    if copies:
        deletions = read_deletions(arguments.checksum_ledger, arguments.not_in_bucket_record)
        # The last copy before these of each key among them, and how many there were.
        keys = set(copy["key"] for copy in copies)
        last = {}
        counts = collections.Counter()
        if os.path.exists(arguments.ledger):
            for row in read_tsv(arguments.ledger, LEDGER_COLUMNS):
                if row["key"] in keys:
                    last[row["key"]] = row
                    counts[row["key"]] += 1
        for copy in copies:
            key = copy["key"]
            size = file_size(copy.pop("local_path"))
            counts[key] += 1
            row = dict(copy, size=size, copy=str(counts[key]), explanation="")
            if key in last:
                previous = last[key]
                row["explanation"] = explain(previous, parse_time(row["copied_before"]), size, deletions.get(key, ()))
                repeats.append(dict(row, previous_job=previous["job"], previous_copied_after=previous["copied_after"],
                                    previous_copied_before=previous["copied_before"], previous_size=previous["size"]))
            last[key] = row
            rows.append(row)
        append_lines(arguments.ledger, LEDGER_COLUMNS, rows)
    # The repeats file is there, with its header, even while there are none, so it can be published.
    append_lines(arguments.repeats, REPEAT_COLUMNS, repeats)

    temporary = arguments.offsets + ".tmp"
    with open(temporary, "w") as stream:
        for job in sorted(ends):
            stream.write("{}\t{}\t{}\n".format(job, ends[job][0], format_time(ends[job][1])))
    os.replace(temporary, arguments.offsets)

    unexplained = sum(1 for repeat in repeats if repeat["explanation"] == UNEXPLAINED)
    print("Ingested {} blob copies from {} logs of {} into {}; {} were of blobs copied before, {} of those unexplained."
          .format(len(rows), len(ends), arguments.log_directory, arguments.ledger, len(repeats), unexplained))
    for repeat in repeats[:20]:
        print("  {} copy {} by {} (copy before by {}): {}".format(
            repeat["key"], repeat["copy"], repeat["job"], repeat["previous_job"], repeat["explanation"]))
    return 0


def report(arguments):
    if not os.path.exists(arguments.ledger):
        print("No ledger of blob copies at {} yet: launcher/backup.sh starts it at its next submission."
              .format(arguments.ledger))
        return 0
    since = time.time() - arguments.days * 86400
    copies = distinct = window_copies = window_distinct = 0
    first = None
    repeated = set()  # keys copied more than once, which are few
    explained = collections.Counter()
    unexplained = []
    recent_unexplained = []
    recent_explained = []
    for row in read_tsv(arguments.ledger, LEDGER_COLUMNS):
        copies += 1
        seen = parse_time(row["copied_before"])
        if first is None or (seen is not None and seen < first):
            first = seen
        recent = seen is not None and seen >= since
        if recent:
            window_copies += 1
        if row["copy"] == "1":
            distinct += 1
            window_distinct += recent
            continue
        repeated.add(row["key"])
        if row["explanation"] == UNEXPLAINED:
            unexplained.append(row)
            if recent:
                recent_unexplained.append(row)
        else:
            explained[row["explanation"].split(" ")[0]] += 1
            if recent:
                recent_explained.append(row)

    def describe(rows):
        lines = ["  {} copy {} by {} before {}: {}".format(row["key"], row["copy"], row["job"], row["copied_before"],
                                                           row["explanation"]) for row in rows[-arguments.shown:]]
        if len(rows) > arguments.shown:
            lines.insert(0, "  ... {} earlier ones, then:".format(len(rows) - arguments.shown))
        return lines

    lines = [
        "The ledger of blob copies ({}) holds {} copies of {} distinct blobs since {}.".format(
            arguments.ledger, copies, distinct, format_time(first) or "-"),
        "In the last {:g} days: {} copies, {} of them first copies.".format(arguments.days, window_copies, window_distinct),
    ]
    if not repeated:
        lines.append("No blob was ever copied more than once.")
    else:
        lines.append("{} blobs were ever copied more than once, in {} later copies: {} unexplained, {}.".format(
            len(repeated), copies - distinct, len(unexplained),
            ", ".join("{} {}".format(count, label) for label, count in sorted(explained.items())) or "none explained"))
    if recent_unexplained:
        lines.append("{} unexplained copies of blobs copied before, in the last {:g} days:".format(
            len(recent_unexplained), arguments.days))
        lines.extend(describe(recent_unexplained))
    elif unexplained:
        lines.append("None of the last {:g} days is unexplained; the latest unexplained ones:".format(arguments.days))
        lines.extend(describe(unexplained))
    if recent_explained:
        lines.append("{} explained copies of blobs copied before, in the last {:g} days:".format(
            len(recent_explained), arguments.days))
        lines.extend(describe(recent_explained))
    print("\n".join(lines))
    return 1 if recent_unexplained else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=("ingest", "report"))
    parser.add_argument("--ledger", default=LEDGER)
    parser.add_argument("--repeats", default=REPEATS)
    parser.add_argument("--offsets", help="the offsets cache (default: the ledger's path + .offsets)")
    parser.add_argument("--log-directory", default=LOG_DIRECTORY)
    parser.add_argument("--checksum-ledger", default=CHECKSUM_LEDGER)
    parser.add_argument("--not-in-bucket-record", default=NOT_IN_BUCKET_RECORD)
    parser.add_argument("--days", type=float, default=3, help="the report's window (default 3)")
    parser.add_argument("--shown", type=int, default=20, help="how many copies the report names per list")
    arguments = parser.parse_args(argv)
    arguments.offsets = arguments.offsets or arguments.ledger + ".offsets"
    try:
        return ingest(arguments) if arguments.command == "ingest" else report(arguments)
    except OSError as error:
        print("[ERROR] {}".format(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
