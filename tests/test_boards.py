"""Offline tests for location, provider responses and rotation persistence."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import poll
from boards import Rotation


class Coverage(unittest.TestCase):
    def test_india_only(self):
        for location in ["Global Remote", "Remote", "Worldwide", "Remote APAC", "Outside India",
                         "Hyderabad, Pakistan", "Delhi, NY", "Indianapolis, IN", "Manila NCR", ""]:
            job = dict(uid="gh:test:1", title="Backend Engineer", location=location,
                       description="Python, 1 year of experience", url="https://example.org")
            self.assertFalse(poll.wanted(job), location)
            job["description"] = "Python"
            self.assertFalse(poll.review_jobs([job], set()), location)
        for location in ["Remote - India", "Pune", "India (Remote)", "Chennai, IN", "Gurugram"]:
            self.assertTrue(poll.india_location(location))

    def test_rotation(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder/'lever.txt').write_text("Base\nabc\nxyz\nnew\nunsafe/slug\n")
            def plan():
                return Rotation({"lever": ["base"]}, ["lever"], 2, 1, folder, folder/'state.json')
            first = plan()
            self.assertEqual(first.total, 4)
            first.record({first.batch[1]})
            second = plan()
            self.assertEqual(len(set(first.batch + second.batch)), 3)
            self.assertIn(first.batch[1], second.selected)
            self.assertIn(("lever", "base"), second.tasks)
            self.assertEqual(len(second.tasks), len(set(second.tasks)))

    @patch.object(poll, "get_json")
    def test_smartrecruiters(self, fetch):
        row = dict(id="12", location=dict(country="in", city="Pune"), name="Backend Engineer")
        fetch.side_effect = [
            dict(content=[dict(row, location=dict(country="us"))], totalFound=2),
            dict(content=[row], totalFound=2),
            dict(jobAd=dict(sections=dict(qualifications=dict(text="1 year of experience"))))]
        jobs = poll.fetch_smartrecruiters("Example")
        self.assertEqual(len(jobs), 1)
        self.assertTrue(poll.wanted(jobs[0]))
        self.assertIn("offset=1", fetch.call_args_list[1].args[0])

    @patch.object(poll, "get_json")
    def test_recruitee(self, fetch):
        row = dict(id=19, title="Software Engineer", city="Pune", country_code="IN",
                   requirements="0-1 years of experience", careers_url="https://example.org")
        fetch.return_value = dict(offers=[row, dict(row, status="closed")])
        jobs = poll.fetch_recruitee("example")
        self.assertEqual(len(jobs), 1)
        self.assertTrue(poll.wanted(jobs[0]))

    def test_directory(self):
        size = poll.CONFIG["rotation_batch"]
        plan = Rotation(poll.COMPANIES, poll.FETCHERS, size, 300)
        self.assertGreater(plan.total, 10000)
        self.assertEqual(len(plan.batch), size)


if __name__ == "__main__":
    unittest.main()
