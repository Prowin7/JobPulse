"""Offline checks for scheduled Telegram reports and broader matching."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import poll

JOB = dict(uid="gh:example:1", title="Platform Engineer", location="Bengaluru",
           description="Python and Google Cloud", url="https://example.org/1", company="Example")


class Digest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = patch.object(poll, "SUMMARY_PATH", Path(tmp.name) / "summary.json")
        path.start()
        self.addCleanup(path.stop)
        send = patch.object(poll, "send_telegram", return_value=True)
        self.send = send.start()
        self.addCleanup(send.stop)

    def scan(self, hour, jobs=(), dry=False):
        now = poll.datetime(2026, 12, 23, hour, tzinfo=poll.IST).astimezone(poll.timezone.utc)
        return poll.send_summary(jobs, [], {}, [], now, dry)

    def test_empty_windows(self):
        for hour in (0, 7, 8, 9, 14, 15, 20, 23):
            self.scan(hour)
        self.assertEqual(self.send.call_count, 3)
        self.assertIn("No fresh matches", self.send.call_args.args[0])

    def test_delayed_and_failed(self):
        self.send.return_value = False
        self.assertFalse(self.scan(17))
        self.assertFalse(poll.SUMMARY_PATH.exists())
        self.send.return_value = True
        self.scan(18)
        self.scan(19)
        self.assertEqual(self.send.call_count, 2)

    def test_review_rotation(self):
        self.scan(8, [JOB])
        self.assertIn(JOB["url"], self.send.call_args.args[0])
        self.scan(14, [JOB])
        self.assertNotIn(JOB["url"], self.send.call_args.args[0])
        self.assertTrue(poll.wanted(dict(JOB, description="1 year in backend development")))

    def test_stretch(self):
        self.scan(8, [dict(JOB, description="Experience - 3 to 12 years. Python")], True)
        self.assertNotIn(JOB["url"], self.send.call_args.args[0])
        for phrase in ["2+ years of experience", "three years of experience", "2-4 years in Python"]:
            job = dict(JOB, description=phrase + " with Python")
            self.assertFalse(poll.wanted(job))
            self.assertFalse(poll.review_jobs([job], set()))
        for phrase in ["0-2 years of experience", "1–3 years of experience"]:
            self.assertTrue(poll.wanted(dict(JOB, description=phrase)))
        self.assertFalse(poll.SUMMARY_PATH.exists())
        self.assertEqual(poll.experience("4–8 years in data infrastructure"), 4)
        self.assertFalse(poll.review_jobs([dict(JOB, description="4+ years building Python services")], set()))

    def test_summary_cap(self):
        self.scan(20, [dict(JOB, uid=str(i)) for i in range(10)])
        self.assertEqual(len(json.loads(poll.SUMMARY_PATH.read_text())["reviewed"]), 5)


if __name__ == "__main__":
    unittest.main()
