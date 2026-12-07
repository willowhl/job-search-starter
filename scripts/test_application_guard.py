"""Regression checks for the irreversible pre-submit boundary."""

import argparse
import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import application_guard as guard


class IdentityTests(unittest.TestCase):
    def test_same_ashby_requisition_across_application_and_confirmation(self):
        url = "https://jobs.ashbyhq.com/example/12345678-1234-4123-8123-123456789abc"
        keys = {guard.key_for("Example", "People Partner", url + suffix)
                for suffix in ("", "/application", "/confirmation")}
        self.assertEqual(len(keys), 1)

    def test_distinct_job_ids_remain_distinct_despite_same_title(self):
        a = guard.key_for("Example", "People Partner", "https://job-boards.greenhouse.io/example/jobs/1234567")
        b = guard.key_for("Example", "People Partner", "https://job-boards.greenhouse.io/example/jobs/7654321")
        self.assertNotEqual(a, b)

    def test_missing_id_same_title_requires_review(self):
        s = {"applications": {}}
        old = guard.entry(s, "Example", "People Partner", "https://example.org/careers/people-partner")
        old["state"] = "Submitted"
        key = guard.key_for("Example", "People Partner", "https://example.org/apply/people-partner")
        self.assertEqual(guard.ambiguous_submitted_match(s, "Example", "People Partner", key), old["key"])

    def test_duplicate_audit_uses_requisition_not_raw_url(self):
        base = "https://jobs.ashbyhq.com/example/12345678-1234-4123-8123-123456789abc"
        records = [{"company": "Example", "job_title": "People Partner", "job_url": base + suffix,
                    "status": "Submitted", "attempt_date": str(i), "submission_evidence": f"proof{i}.png"}
                   for i, suffix in enumerate(("", "/application"), 1)]
        result = guard.duplicate_report(records)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["count"], 2)



class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.root = root
        private = root / "private"
        (private / "dashboard").mkdir(parents=True)
        self.pool = private / "dashboard/job_pool.csv"
        self.log = private / "dashboard/application_log.csv"
        self.url = "https://job-boards.greenhouse.io/example/jobs/1234567"
        with self.pool.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["company", "job_title", "job_url", "job_id", "status", "application_stage", "applypilot_status", "next_action", "submission_time", "submission_confirmation"])
            w.writeheader()
            w.writerow({"company": "Example", "job_title": "People Partner", "job_url": self.url, "job_id": "US-EXAMPLE-1234567", "status": "Pending"})
        with self.log.open("w", newline="") as f:
            csv.DictWriter(f, fieldnames=["attempt_date", "company", "job_title", "job_url", "platform", "status", "submission_evidence", "resume_used", "answers_used", "confirmation_url", "confirmation_text", "notes"]).writeheader()
        self.patches = [patch.object(guard, "ROOT", root), patch.object(guard, "PRIVATE", private),
                        patch.object(guard, "STATE", private / "application_guard_state.json"),
                        patch.object(guard, "LOCK", private / "application_guard.lock"),
                        patch.object(guard, "POOL", self.pool), patch.object(guard, "LOG", self.log)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def run_command(self, command, **kw):
        values = dict(command=command, company="Example", title="People Partner", url=self.url,
                      job_id="US-EXAMPLE-1234567", page_url=self.url + "/application",
                      progress="required fields reviewed", next_action="", evidence="",
                      confirmation_text="", verification="", submitted_at="")
        values.update(kw)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            guard.operate(argparse.Namespace(**values))
        return json.loads(out.getvalue())

    def test_write_ahead_uncertain_blocks_retry_and_confirmation_updates_tracker(self):
        self.run_command("begin")
        armed = self.run_command("arm-submit")
        self.assertEqual(armed["state"], "Submission Uncertain")
        self.assertEqual(guard.load_state()["applications"][armed["key"]]["state"], "Submission Uncertain")
        with self.assertRaises(SystemExit):
            self.run_command("begin")
        evidence = self.root / "private/proof.png"
        evidence.write_bytes(b"official-success-page")
        confirmed = self.run_command("record-confirmed", evidence="private/proof.png",
                                     confirmation_text="Your application has been received.")
        self.assertEqual(confirmed["state"], "Submitted")
        with self.pool.open(newline="") as f:
            self.assertEqual(list(csv.DictReader(f))[0]["status"], "Submitted")
        with self.log.open(newline="") as f:
            self.assertEqual(list(csv.DictReader(f))[0]["status"], "Submitted")
        second = self.root / "private/email-proof.txt"
        second.write_text("second source confirms same attempt")
        self.run_command("record-confirmed", evidence="private/email-proof.txt",
                         confirmation_text="Your application has been received.")
        with self.log.open(newline="") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 1)
        with self.assertRaises(SystemExit):
            self.run_command("begin")

    def test_handoff_requires_verified_resume_step(self):
        self.run_command("begin")
        self.run_command("handoff", next_action="User creates account")
        with self.assertRaises(SystemExit):
            self.run_command("resume-handoff")
        resumed = self.run_command("resume-handoff", verification="User created account; ATS shows unsubmitted form")
        self.assertEqual(resumed["state"], "In Progress")


if __name__ == "__main__":
    unittest.main()
