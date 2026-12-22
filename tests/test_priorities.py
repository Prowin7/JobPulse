"""Offline regression tests for ranking, delivery and private Telegram actions."""
import os
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import poll

JOB = dict(uid="gh:test:1", title="Backend Engineer", location="India",
           company="test", url="https://example.org/job",
           description="0–2 years of software development experience. Python and SQL.")


class Alerts(unittest.TestCase):
    def test_generic(self):
        self.assertTrue(poll.wanted(JOB))
        for description in ["5+ years of experience", "", "3 years of experience preferred",
                            "4 years of experience. 1 year of experience in Python."]:
            self.assertFalse(poll.wanted(dict(JOB, description=description)))
        self.assertFalse(poll.wanted(dict(JOB, location="Indiana")))
        self.assertFalse(poll.wanted(dict(JOB, title="Senior Backend Engineer")))
        self.assertTrue(poll.wanted(dict(JOB, description="Freshers welcome")))

    def test_ats(self):
        with patch.object(poll.requests, "get") as get:
            response = get.return_value.json
            response.return_value = {"jobs": [{"id": 1, "content": "&lt;p&gt;Python&lt;/p&gt;"}]}
            self.assertEqual(poll.fetch_greenhouse("test")[0]["description"], "Python")
            response.return_value = [{"lists": [{"content": "<li>2 years of experience</li>"}]}]
            self.assertEqual(poll.experience(poll.fetch_lever("test")[0]["description"]), 2)
            response.return_value = {"jobs": [{"descriptionPlain": "TypeScript"}]}
            self.assertEqual(poll.fetch_ashby("test")[0]["description"], "TypeScript")

    def test_priority(self):
        high = poll.rank(JOB)
        low = poll.rank(dict(JOB, description="Freshers welcome"))
        self.assertGreater(high["score"], low["score"])
        self.assertEqual(high["hits"], ["Python", "SQL"])
        with patch.object(poll, "send_telegram", return_value=True) as send:
            poll.send_job_alert(high, JOB["description"])
            text = send.call_args.args[0]
            self.assertTrue(text.startswith("NEW:"))
            self.assertIn("Python", text)
            self.assertNotIn(JOB["description"], text)

    def test_digest_retry(self):
        jobs = [dict(JOB, uid=str(i), url="https://example.org/" + str(i) + "/" + "x"*150)
                for i in range(101)]
        seen = {}
        delivered = []
        def send(text, dry_run):
            self.assertLessEqual(len(text.encode("utf-16-le")) // 2, poll.MESSAGE_LIMIT)
            delivered.append(text)
            return len(delivered) != 2
        with patch.object(poll, "send_telegram", send):
            poll.send_digests(jobs, seen, "now", True)
        self.assertGreater(len(delivered), 2)
        self.assertGreater(len(seen), 40)
        for job in jobs:
            self.assertEqual(job["uid"] in seen, job["url"] not in delivered[1])

    @patch.dict(os.environ, TELEGRAM_CHAT_ID="42", TELEGRAM_BOT_TOKEN="test")
    @patch.object(poll.time, "sleep")
    @patch.object(poll, "telegram_call")
    def test_private_actions(self, call, sleep):
        def update(user, i):
            return {"update_id": i, "callback_query": {
                "from": {"id": user}, "message": {"chat": {"id": 42}, "message_id": i},
                "data": "Applied:" + poll.job_key(JOB)}}
        call.side_effect = [[update(11, 1), update(42, 2)], {}, []]
        poll.process_actions([JOB])
        self.assertEqual(call.call_count, 3)
        edit = call.call_args_list[1]
        self.assertEqual(edit.kwargs["message_id"], 2)
        self.assertIn("✓ Applied", str(edit.kwargs["reply_markup"]))
        self.assertEqual(call.call_args.kwargs["offset"], 3)


if __name__ == "__main__":
    unittest.main()
