"""Compose the Check backup email: a one-line verdict for the subject and a compact body.

The check jobs of .github/workflows/check-backup.yml hand over what they found as tab-separated
records (their `data` outputs) and, for the commands of dandi-compute-core, that command's own
text. This only lays it out; what fails a check and what warns stays in the workflow, and each
mark here follows the same conditions:

- ❌ a check that fails its job (and so sends the email),
- ⚠️ what the workflow only warns about (a ::warning annotation),
- ✅ the rest, and ❔ a check that did not run or did not report.

Run with the workflow's `needs` context as JSON in NEEDS and the run's URL in RUN_URL; it writes
`subject` and `body` to GITHUB_OUTPUT, or prints them without it. What each line means is in the
README's "Reading the Check backup email".
"""

from __future__ import annotations

import collections
import dataclasses
import json
import os
import re
import secrets
import sys

FAIL, WARN, OK, UNKNOWN = "❌", "⚠️", "✅", "❔"

GUIDE_URL = "https://github.com/dandi-compute/dandi-compute-runner#reading-the-check-backup-email"
GLOBAL_LOGS = "https://github.com/dandi-compute/dandi-compute-global-logs"
LINKS = (
    ("Guide", GUIDE_URL),
    ("Dashboard", f"{GLOBAL_LOGS}/tree/backup-status"),
    ("Mismatches", f"{GLOBAL_LOGS}/blob/checksum-mismatches/checksum-mismatches.tsv"),
    ("Repeats", f"{GLOBAL_LOGS}/blob/blob-copy-repeats/blob-copy-repeats.tsv"),
    ("Not in bucket", f"{GLOBAL_LOGS}/blob/not-in-bucket/not-in-bucket.tsv"),
    (
        "Partitions",
        "https://github.com/dandi-compute/dandi-compute-core/blob/main/src/dandi_compute_code/backup/partitions.json",
    ),
    ("Cleanup", "https://github.com/dandi-compute/dandi-compute-runner/actions/workflows/cleanup-misplaced-blobs.yml"),
)

# The short names of the backup jobs, in the order of the email.
JOB_NAMES = {
    "DANDI-Backup-Blobs": "Blobs",
    "DANDI-Backup-Nonblobs": "Nonblobs",
    "DANDI-Update-Backup-Dashboard": "Update-Dashboard",
    "DANDI-Verify-Checksums": "Verify-Checksums",
    "DANDI-Verify-Blobs": "Verify-Blobs",
    "DANDI-Backup-Priority-Blobs": "Priority-Blobs",
}
STATE_WORDS = {
    "TIMEOUT": "timed out",
    "PREEMPTED": "preempted",
    "CANCELLED": "cancelled",
    "NODE_FAIL": "lost their node",
    "BOOT_FAIL": "failed to boot",
    "OUT_OF_MEMORY": "out of memory",
    "DEADLINE": "hit their deadline",
    "FAILED": "failed",
}
# How many job IDs, blobs and log lines the details show.
IDS_SHOWN = 12
ITEMS_SHOWN = 5
LOG_LINES_SHOWN = 3
LINE_WIDTH = 160


@dataclasses.dataclass
class Line:
    mark: str
    text: str


@dataclasses.dataclass
class Report:
    lines: list[Line] = dataclasses.field(default_factory=list)
    # The details of each line, by the line's position.
    details: dict[int, list[str]] = dataclasses.field(default_factory=dict)

    def add(self, mark: str, text: str) -> list[str]:
        """Add a line, and return the list its details go in."""
        self.lines.append(Line(mark, text))
        return self.details.setdefault(len(self.lines) - 1, [])


def records(text: str | None) -> list[list[str]]:
    """The tab-separated records of a `data` output."""
    return [line.split("\t") for line in (text or "").splitlines() if line.strip()]


def number(value: str | int) -> str:
    return f"{int(value):,}"


def clip(text: str, width: int = LINE_WIDTH) -> str:
    text = text.rstrip()
    return text if len(text) <= width else text[: width - 1] + "…"


def hours(elapsed: str) -> float:
    """SLURM's [D-]HH:MM:SS in hours."""
    days, _, clock = elapsed.rpartition("-")
    parts = [int(part) for part in clock.split(":")] if clock else [0]
    while len(parts) < 3:
        parts.insert(0, 0)
    return int(days or 0) * 24 + parts[0] + parts[1] / 60 + parts[2] / 3600


def duration(elapsed: str) -> str:
    value = hours(elapsed)
    if value < 1:
        return f"{max(1, round(value * 60))} min"
    return f"{round(value)} h"


def short_date(timestamp: str) -> str:
    """2026-12-03T22:00:05 as 12-03 22:00."""
    match = re.match(r"\d{4}-(\d\d-\d\d)T(\d\d:\d\d)", timestamp or "")
    return f"{match[1]} {match[2]}" if match else (timestamp or "?")


def compact_ids(ids: list[str]) -> str:
    """At most IDS_SHOWN job IDs, those of an array job's tasks as 31419544_[0,4,7]."""
    shown, hidden = ids[:IDS_SHOWN], len(ids) - IDS_SHOWN
    groups: dict[str, list[str]] = {}
    for job_id in shown:
        array, _, task = job_id.partition("_")
        groups.setdefault(array, []).append(task)
    parts = []
    for array, tasks in groups.items():
        if tasks == [""]:
            parts.append(array)
        elif len(tasks) == 1:
            parts.append(f"{array}_{tasks[0]}")
        else:
            parts.append(f"{array}_[{','.join(tasks)}]")
    return ", ".join(parts) + (f" +{hidden} more" if hidden > 0 else "")


def describe_tasks(tasks: list[list[str]]) -> list[str]:
    """Tasks ([id, state, exit, elapsed]) grouped by how they ended, e.g. "5 timed out at 48 h"."""
    by_state: dict[str, list[list[str]]] = collections.OrderedDict()
    for task in tasks:
        by_state.setdefault(task[1].split(" ")[0], []).append(task)
    phrases = []
    for state, group in by_state.items():
        words = STATE_WORDS.get(state, state.lower())
        if state == "FAILED":
            codes = sorted({task[2] for task in group})
            words += f" (exit {', '.join(codes)})"
        spans = sorted({duration(task[3]) for task in group}, key=lambda span: hours_of(span))
        span = f"at {spans[0]}" if len(spans) == 1 else f"after {spans[0]}–{spans[-1]}"
        if len(group) == 1:
            phrases.append(f"{words} after {spans[0]} ({group[0][0]})")
        else:
            phrases.append(f"{len(group)} {words} {span}")
    return phrases


def hours_of(span: str) -> float:
    value, unit = span.split(" ")
    return float(value) / (60 if unit == "min" else 1)


def no_report(name: str, result: str) -> Line:
    if result in ("skipped", "cancelled", ""):
        return Line(UNKNOWN, f"{name}: not run ({result or 'no result'})")
    return Line(FAIL if result == "failure" else UNKNOWN, f"{name}: no report ({result}); see the run")


def backup_jobs(job: dict, report: Report) -> None:
    result = job.get("result", "")
    outputs = job.get("outputs") or {}
    data = records(outputs.get("data"))
    if not data:
        report.lines.append(no_report("Backup jobs", result))
        return
    jobs = [row[1:] for row in data if row[0] == "job"]
    tasks: dict[str, dict[str, list[list[str]]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    for row in data:
        if row[0] == "task":
            tasks[row[1]][row[2]].append(row[3:])
    logs: dict[tuple[str, str], list[str]] = collections.OrderedDict()
    for row in data:
        if row[0] == "log":
            logs.setdefault((row[1], row[2]), []).append(row[3] if len(row) > 3 else "")
        elif row[0] == "nolog":
            logs.setdefault((row[1], row[2]), [])
    placement = {row[1]: row[2] == "1" for row in data if row[0] == "placement"}
    mismatch_count = next((int(row[1]) for row in data if row[0] == "mismatches"), 0)
    window = next((row[1] for row in data if row[0] == "window"), "24")

    mismatches = [line.strip() for line in (outputs.get("mismatches") or "").splitlines() if line.strip()]

    passed = []
    for name, state, completed, mismatch_tasks, failed, others, in_progress, earliest in jobs:
        short = JOB_NAMES.get(name, name.removeprefix("DANDI-"))
        failed_tasks = tasks[name]["failed"]
        other_tasks = tasks[name]["other"]
        running = f"{in_progress} running" if int(in_progress) else ""
        if state == "missing":
            text = f"{short}: not submitted in {window} h"
            if int(in_progress):
                text += f"; the one submitted {short_date(earliest)} is still pending or running"
            report.add(FAIL, text).append(
                f"{short}: check the crontab and the last backup.sh submission in the global logs."
            )
            continue
        if state == "waiting":
            passed.append(f"{short} running since {short_date(earliest)}")
            continue
        problems = []
        if int(failed):
            if name in placement:
                problems.append("misplaced or missing blob heads" if placement[name] else "the check itself failed")
            problems.extend(describe_tasks(failed_tasks) or [f"{failed} failed"])
            if int(failed) > len(failed_tasks) > 0:
                problems.append(f"+{int(failed) - len(failed_tasks)} more failed")
        if int(mismatch_tasks):
            problems.append(f"{number(mismatch_count)} blob{'' if mismatch_count == 1 else 's'} mismatched, copies deleted")
        if int(others):
            problems.extend(describe_tasks(other_tasks) or [f"{others} ended early"])
            if int(others) > len(other_tasks) > 0:
                problems.append(f"+{int(others) - len(other_tasks)} more ended early")
        if not problems:
            passed.append(f"{short} {completed}" + (f" (+{running})" if running else ""))
            continue
        mark = FAIL if int(failed) or int(mismatch_tasks) else WARN
        counts = [f"{completed} done"]
        if name == "DANDI-Verify-Checksums" and not int(mismatch_tasks):
            counts.append("0 mismatches")
        if running:
            counts.append(running)
        details = report.add(mark, f"{short}: " + " · ".join(problems + counts))

        if int(failed) and placement.get(name):
            details.append(
                f"{short}: the log's [MISPLACED]/[MISSING] lines name the heads; nothing was deleted. "
                "The blob backup refills missing heads; for misplaced ones run Cleanup (dry run, then apply)."
            )
        if len(failed_tasks) > 1:
            details.append(f"{short} failed: {compact_ids([task[0] for task in failed_tasks])}")
        if len(other_tasks) > 1:
            states = {task[1].split(" ")[0] for task in other_tasks}
            label = STATE_WORDS.get(states.pop(), "ended early") if len(states) == 1 else "ended early"
            details.append(f"{short} {label}: {compact_ids([task[0] for task in other_tasks])}")
        for (log_job, task_id), tail in logs.items():
            if log_job != name:
                continue
            if not tail:
                details.append(f"{short} {task_id}: no log")
                continue
            details.append(f"{short} {task_id} log tail:")
            details.extend(f"    | {clip(line)}" for line in tail[-LOG_LINES_SHOWN:])
        if int(mismatch_tasks) and mismatches:
            details.append("Mismatched blobs, recopied by the next blob backup:")
            details.extend(f"    {clip(line)}" for line in mismatches[:ITEMS_SHOWN] if not line.startswith("..."))
            if mismatch_count > ITEMS_SHOWN:
                details.append(f"    +{number(mismatch_count - ITEMS_SHOWN)} more: see Mismatches")
    if passed:
        report.add(OK, " · ".join(passed))


LEDGER_WINDOW = re.compile(r"^In the last (\S+) days: (\d+) copies of (\d+) distinct blobs\.", re.M)
LEDGER_REPEATS = re.compile(
    r"^(\d+) blobs were ever copied more than once, in (\d+) later copies: (\d+) unexplained", re.M
)
LEDGER_RECENT = re.compile(r"^(\d+) unexplained copies of blobs copied before, in the last", re.M)


def mirror_growth(job: dict, report: Report) -> None:
    result = job.get("result", "")
    outputs = job.get("outputs") or {}
    data = {row[0]: row[1:] for row in records(outputs.get("data"))}
    if not data:
        report.lines.append(no_report("Copies", result))
        return
    days = data.get("days", ["3"])[0]
    log_count, arrays, log_copies, log_distinct = (data.get("logs") or ["0", "0", "0", "0"])[:4]
    ledger = outputs.get("ledger") or ""
    ledger_status = int((data.get("ledger_status") or ["0"])[0])
    mark = OK
    parts = []

    window = LEDGER_WINDOW.search(ledger)
    if window:
        copies = f"{number(window[2])} blobs"
        if window[2] != window[3]:
            copies += f" ({number(window[3])} distinct)"
        parts.append(copies)
    else:
        parts.append(f"{number(log_copies)} blobs in logs")
    repeats = LEDGER_REPEATS.search(ledger)
    recent = LEDGER_RECENT.search(ledger)
    if ledger_status == 1:
        mark = FAIL
        parts.append(f"{recent[1] if recent else 'some'} unexplained repeats in {days} d")
    elif ledger_status:
        mark = WARN
        parts.append(f"ledger unreadable (exit {ledger_status})")
    elif repeats:
        text = f"{number(repeats[2])} repeats ever, {repeats[3]} unexplained"
        if "The latest unexplained ones" in ledger:
            mark = WARN
        parts.append(text)
    elif "No blob was ever copied more than once" in ledger:
        parts.append("0 repeats")

    if "bucket" in data:
        then, now = int(data["bucket"][0]), int(data["bucket"][1])
        parts.append(f"bucket {now - then:+,}")
    else:
        mark = WARN if mark == OK else mark
        parts.append("bucket growth unknown")
    if "backfill_failed" in data:
        mark = WARN if mark == OK else mark
        parts.append("ledger not backfilled")
    if "not_growing" in data:
        mark = FAIL
        parts.insert(0, "NOT GROWING")
    details = report.add(mark, f"Copies ({days} d): " + " · ".join(parts))

    if mark == OK:
        return
    if "not_growing" in data:
        details.append(
            f"Copies: {log_count} task logs of {arrays} blob arrays in {days} d show {number(log_copies)} copies"
            f" ({number(log_distinct)} distinct)."
            + (" No `cp s3://` lines may mean s5cmd's output no longer reaches the logs." if int(log_count) else "")
        )
    if "bucket" not in data and data.get("bucket_note"):
        details.append(f"Bucket growth unknown: {data['bucket_note'][0]}")
    if ledger_status or repeats:
        # The ledger's own list of repeats, as dandicompute writes it, kept short.
        listed = [line.strip() for line in ledger.splitlines() if line.startswith("  ")]
        if ledger_status and not listed:
            listed = [line for line in ledger.splitlines() if line.strip()]
        if listed:
            details.append("Repeats (see Repeats):")
            details.extend(f"    {clip(line)}" for line in listed[:ITEMS_SHOWN])


def deletions(job: dict, report: Report) -> None:
    result = job.get("result", "")
    outputs = job.get("outputs") or {}
    text = (outputs.get("report") or "").strip()
    status = outputs.get("status", "")
    if not text:
        report.lines.append(no_report("Deletions", result))
        return
    first = text.splitlines()[0]
    if first.startswith("No blob found missing from the bucket yet"):
        report.add(OK, "Deletions: none pending")
    elif match := re.match(r"No mirrored blob is more than (\S+) days past its deletion date \((.*)\)\.$", first):
        report.add(OK, f"Deletions: none overdue ({match[2]})")
    elif match := re.match(r"(\d+) mirrored blobs? (?:is|are) more than (\S+) days past", first):
        details = report.add(FAIL, f"Deletions: {match[1]} overdue by >{match[2]} d")
        listed = [line.strip() for line in text.splitlines()[1:] if line.strip()]
        details.append("Overdue deletions:")
        details.extend(f"    {clip(line)}" for line in listed[:ITEMS_SHOWN])
    else:
        mark = OK if status == "0" or (not status and result == "success") else FAIL
        report.add(mark, f"Deletions: {clip(first, 100)}")


def dashboard(job: dict, report: Report) -> None:
    result = job.get("result", "")
    data = records((job.get("outputs") or {}).get("data"))
    if not data:
        report.lines.append(no_report("Dashboard", result))
        return
    mark = OK
    parts = []
    for row in data:
        if row[0] == "unreadable":
            report.add(FAIL, "Dashboard: could not be read")
            return
        if row[0] == "updated":
            updated, stale, stale_days = row[1], row[2] == "1", row[3]
            if stale:
                mark = FAIL
                parts.append(f"NOT UPDATED for >{stale_days} d (last {short_date(updated) if updated else 'never'})")
            else:
                parts.append(f"updated {short_date(updated)}")
        elif row[0] == "partition":
            partition, usage, percent, over = row[1], row[2], row[3], row[4] == "1"
            if not percent:
                mark = FAIL
                parts.append(f"{partition} unreadable ({usage})")
            else:
                text = f"{partition} {float(percent):.1f}%"
                if over:
                    mark = FAIL
                    text += f" FULL (>{row[5]}%)"
                parts.append(text)
    report.add(mark, "Dashboard: " + " · ".join(parts))


def compose(needs: dict, run_url: str) -> tuple[str, str]:
    report = Report()
    if (needs.get("CheckEngaging") or {}).get("outputs", {}).get("online") == "false":
        report.add(UNKNOWN, "Runner offline: jobs, copies and deletions not checked")
        on_runner = False
    else:
        on_runner = True
    if on_runner:
        backup_jobs(needs.get("CheckBackupJobs") or {}, report)
        mirror_growth(needs.get("CheckMirrorGrowth") or {}, report)
        deletions(needs.get("CheckDeletions") or {}, report)
    dashboard(needs.get("CheckDashboard") or {}, report)

    # Problems first, in the order of their checks, and their details in the same order.
    order = {FAIL: 0, WARN: 1, UNKNOWN: 2, OK: 3}
    positions = sorted(range(len(report.lines)), key=lambda position: order[report.lines[position].mark])
    lines = [report.lines[position] for position in positions]
    details = [detail for position in positions for detail in report.details.get(position, [])]
    counts = collections.Counter(line.mark for line in lines)

    verdict = []
    if counts[FAIL]:
        names = [line.text.split(":")[0].split(" (")[0] for line in lines if line.mark == FAIL]
        verdict.append(f"{counts[FAIL]} failed" + (f" ({', '.join(names)})" if len(names) <= 2 else ""))
    if counts[WARN]:
        verdict.append(f"{counts[WARN]} warning" + ("s" if counts[WARN] > 1 else ""))
    if counts[UNKNOWN]:
        verdict.append(f"{counts[UNKNOWN]} not checked")
    subject = "Backup check: " + (", ".join(verdict) or "all passed")

    body = [f"{line.mark} {line.text}" for line in lines]
    if details:
        body += ["", "Details"]
        body += [detail if detail.startswith("    ") else f"- {detail}" for detail in details]
    body += ["", "Links"]
    body += [f"- Run: {run_url}"] if run_url else []
    body += [f"- {name}: {url}" for name, url in LINKS]
    return subject, "\n".join(body) + "\n"


def main() -> int:
    needs = json.loads(os.environ.get("NEEDS") or "{}")
    subject, body = compose(needs, os.environ.get("RUN_URL", ""))
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        print(f"Subject: {subject}\n\n{body}", end="")
        return 0
    delimiter = f"BODY_{secrets.token_hex(8)}"
    with open(output, "a", encoding="utf-8") as stream:
        stream.write(f"subject={subject}\nbody<<{delimiter}\n{body}{delimiter}\n")
    print(f"Subject: {subject}\n\n{body}", end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
