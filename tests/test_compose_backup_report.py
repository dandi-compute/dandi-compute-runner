"""Tests of the Check backup email (.github/scripts/compose_backup_report.py).

Run with `python -m unittest discover tests`. To see a sample, run the script with a fixture:
NEEDS="$(cat tests/fixtures/check_backup_2026-12-05.json)" python .github/scripts/compose_backup_report.py
"""

import copy
import importlib.util
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
SPEC = importlib.util.spec_from_file_location("compose", ROOT / ".github" / "scripts" / "compose_backup_report.py")
compose = importlib.util.module_from_spec(SPEC)
sys.modules["compose"] = compose
SPEC.loader.exec_module(compose)

RUN_URL = "https://github.com/dandi-compute/dandi-compute-runner/actions/runs/1"


def sample() -> dict:
    """The checks of 2026-12-05, as the email of that day reported them."""
    return json.loads((FIXTURES / "check_backup_2026-12-05.json").read_text())


def render(needs: dict) -> tuple[str, str]:
    return compose.compose(needs, RUN_URL)


def set_data(needs: dict, job: str, *rows: list[str], key: str = "data") -> None:
    needs[job]["outputs"][key] = "\n".join("\t".join(row) for row in rows)


class SampleTest(unittest.TestCase):
    def test_renders_the_sample(self):
        subject, body = render(sample())
        expected = (FIXTURES / "check_backup_2026-12-05.txt").read_text()
        self.assertEqual(f"Subject: {subject}\n\n{body}", expected)

    def test_summary_is_short(self):
        _, body = render(sample())
        summary = body.split("\n\n")[0].splitlines()
        self.assertLessEqual(len(summary), 8)
        self.assertTrue(all(len(line) <= 100 for line in summary))


class BackupJobsTest(unittest.TestCase):
    def test_checksum_mismatches(self):
        needs = sample()
        rows = [
            ["job", "DANDI-Verify-Checksums", "ran", "15", "1", "0", "0", "0", ""],
            ["mismatches", "7"],
        ]
        set_data(needs, "CheckBackupJobs", *rows)
        needs["CheckBackupJobs"]["outputs"]["mismatches"] = "\n".join(
            [f"  blobs/abc/def/{n}: size differs" for n in range(7)]
        )
        subject, body = render(needs)
        self.assertEqual(subject, "Backup check: 1 failed (Verify-Checksums)")
        self.assertIn("❌ Verify-Checksums: 7 blobs mismatched, copies deleted · 15 done", body)
        self.assertIn("    blobs/abc/def/4: size differs", body)
        self.assertNotIn("blobs/abc/def/5", body)
        self.assertIn("    +2 more: see Mismatches", body)

    def test_placement_problem(self):
        needs = sample()
        set_data(
            needs,
            "CheckBackupJobs",
            ["job", "DANDI-Verify-Blobs", "ran", "0", "0", "1", "0", "0", ""],
            ["task", "DANDI-Verify-Blobs", "failed", "123", "FAILED", "1:0", "00:10:00"],
            ["placement", "DANDI-Verify-Blobs", "1"],
            ["log", "DANDI-Verify-Blobs", "123", "a"],
            ["log", "DANDI-Verify-Blobs", "123", "b"],
            ["log", "DANDI-Verify-Blobs", "123", "c"],
            ["log", "DANDI-Verify-Blobs", "123", "d"],
        )
        _, body = render(needs)
        self.assertIn("❌ Verify-Blobs: misplaced or missing blob heads · failed (exit 1:0) after 10 min (123)", body)
        self.assertIn("[MISPLACED]/[MISSING]", body)
        # At most three lines of the log.
        self.assertIn("    | b\n    | c\n    | d\n", body)
        self.assertNotIn("    | a\n", body)

    def test_not_submitted_and_still_running(self):
        needs = sample()
        set_data(
            needs,
            "CheckBackupJobs",
            ["window", "24"],
            ["job", "DANDI-Backup-Nonblobs", "missing", "0", "0", "0", "0", "0", ""],
            ["job", "DANDI-Backup-Blobs", "waiting", "0", "0", "0", "0", "3", "2026-12-04T22:00:05"],
        )
        subject, body = render(needs)
        self.assertEqual(subject, "Backup check: 1 failed (Nonblobs)")
        self.assertIn("❌ Nonblobs: not submitted in 24 h\n", body)
        self.assertIn("✅ Blobs running since 12-04 22:00\n", body)

    def test_many_task_ids(self):
        ids = [f"9_{n}" for n in range(20)] + ["10"]
        self.assertEqual(compose.compact_ids(ids), "9_[0,1,2,3,4,5,6,7,8,9,10,11] +9 more")
        self.assertEqual(compose.compact_ids(["1", "2_3"]), "1, 2_3")


class OtherChecksTest(unittest.TestCase):
    def test_mirror_not_growing_and_repeats(self):
        needs = sample()
        needs["CheckMirrorGrowth"]["result"] = "failure"
        set_data(
            needs,
            "CheckMirrorGrowth",
            ["days", "3"],
            ["logs", "16", "1", "0", "0"],
            ["bucket", "100", "150", "a", "b"],
            ["ledger_status", "1"],
            ["not_growing", "1"],
        )
        needs["CheckMirrorGrowth"]["outputs"]["ledger"] = "\n".join(
            [
                "The ledger of blob copies (x) holds 10 copies of 9 distinct blobs since 2026-11-22T15:01:35Z.",
                "In the last 3 days: 0 copies of 0 distinct blobs.",
                "1 blobs were ever copied more than once, in 1 later copies: 1 unexplained, none explained.",
                "1 unexplained copies of blobs copied before, in the last 3 days:",
                "  blobs/aaa copy 2 by 5_1 (the one before by 4_1), before 2026-12-04: unexplained",
            ]
        )
        subject, body = render(needs)
        self.assertIn("2 failed (Nonblobs, Copies)", subject)
        self.assertIn("❌ Copies (3 d): NOT GROWING · 0 blobs · 1 unexplained repeats in 3 d · bucket +50", body)
        self.assertIn("    blobs/aaa copy 2 by 5_1", body)

    def test_overdue_deletions_and_full_partition(self):
        needs = sample()
        needs["CheckDeletions"]["outputs"]["report"] = (
            "2 mirrored blobs are more than 7 days past their deletion date (183 days after first found missing), "
            "so the checksum job is not deleting them:\n  blobs/a (due x, 9 days ago)\n  blobs/b (due y, 8 days ago)"
        )
        set_data(
            needs,
            "CheckDashboard",
            ["updated", "2026-12-01T06:07:04-05:00", "1", "3"],
            ["partition", "001", "950 TB / 967 TB (98.2%)", "98.2", "1", "93"],
        )
        subject, body = render(needs)
        self.assertEqual(subject, "Backup check: 3 failed, 2 warnings")
        self.assertIn("❌ Deletions: 2 overdue by >7 d", body)
        self.assertIn("    blobs/b (due y, 8 days ago)", body)
        self.assertIn("❌ Dashboard: NOT UPDATED for >3 d (last 12-01 06:07) · 001 98.2% FULL (>93%)", body)

    def test_runner_offline(self):
        needs = sample()
        needs["CheckEngaging"]["outputs"]["online"] = "false"
        for job in ("CheckBackupJobs", "CheckMirrorGrowth", "CheckDeletions"):
            needs[job] = {"result": "skipped", "outputs": {}}
        subject, body = render(needs)
        self.assertEqual(subject, "Backup check: 1 not checked")
        self.assertTrue(body.startswith("❔ Runner offline"))

    def test_check_without_report(self):
        needs = copy.deepcopy(sample())
        needs["CheckDeletions"] = {"result": "failure", "outputs": {}}
        subject, body = render(needs)
        self.assertIn("❌ Deletions: no report (failure); see the run", body)
        self.assertIn("2 failed (Nonblobs, Deletions)", subject)


if __name__ == "__main__":
    unittest.main()
