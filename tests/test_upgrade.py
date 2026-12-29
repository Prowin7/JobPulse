"""Offline regression tests for matching, private tracking and additional providers."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import assistant_jobs as helper
import leads
import poll
import sources

JOB = dict(uid='wd:test:1', company='test', title='Backend Engineer', location='India',
           url='https://example.org/1', description='Python REST APIs, 0-1 years of experience')


class Upgrade(unittest.TestCase):
    @patch.object(sources, 'request')
    def test_workday_continuation(self, req):
        def page(url, payload):
            offset = payload['offset']
            rows = [dict(title='Finance', externalPath=f'/job/India/J_{i}', locationsText='India')
                    for i in range(offset, min(offset+20, 123))]
            return Mock(**{'json.return_value': dict(jobPostings=rows, total=123)})
        req.side_effect = page
        cursor = {}
        def scan():
            return list(sources.workday('salesforce', poll.candidate, cursor))
        self.assertEqual(len(scan()), 100)
        self.assertEqual(cursor, {'salesforce': 100})
        second = scan()
        self.assertEqual(len(second), 43)
        self.assertEqual(second[-1]['uid'], 'wd:salesforce:122')
        self.assertEqual(cursor, {})
        self.assertEqual([c.args[1]['offset'] for c in req.call_args_list],
                         [0, 20, 40, 60, 80, 0, 100, 120])

    @patch.object(sources, 'request')
    def test_amazon(self, req):
        row = dict(id='1234', title='Software Engineer', city='Pune', country_code='IND',
                   job_path='/en/jobs/1234/software-engineer', basic_qualifications='1 year of experience')
        req.return_value.json.return_value = dict(jobs=[row,dict(row,country_code='USA'),dict(row,is_intern=True)])
        jobs = list(sources.amazon('amazon',poll.candidate))
        self.assertEqual(len(jobs),1)
        self.assertTrue(poll.wanted(jobs[0]))

    def test_seniority_cannot_qualify_non_software_roles(self):
        for title in ["Content Creator Trainee (EOV-MKT-0926-002)", "HR Trainee",
                      "Fresher Content Developer", "Cloud Finance Trainee", "Junior Recruiter",
                      "Social Media Trainee - Python", "New Grad Communications"]:
            job = dict(JOB, title=title, location="Pune, India")
            self.assertFalse(poll.candidate(job), title)
            self.assertFalse(poll.wanted(job), title)
            self.assertEqual(poll.review_jobs([dict(job, description="Python and SQL")], set()), [])
        for title in ["Software Developer Trainee", "Backend Engineer", "Full Stack Developer", "SDE-1"]:
            self.assertTrue(poll.wanted(dict(JOB, title=title)), title)

    def test_constraints(self):
        for kind in ['part-time','Contract','Internship','fixed term']:
            self.assertFalse(poll.wanted(dict(JOB, kind=kind)))
        self.assertFalse(poll.wanted(dict(JOB, description='18 months of experience')))
        self.assertTrue(poll.wanted(dict(JOB, description='Any (new grads ok)')))
        for loc in ['Remote','Worldwide','New York']:
            self.assertFalse(poll.wanted(dict(JOB, location=loc)))

    def test_encrypted_history(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'cache'
            h = helper.History(path, 'test')
            job = poll.rank(JOB)
            h.mark(job, 'Interview')
            h.save()
            self.assertNotIn(b'Interview', path.read_bytes())
            restored = helper.History(path, 'test')
            self.assertEqual(restored.lookup(helper.key(job))['title'], JOB['title'])
            self.assertIn('Interview 1', restored.report())
            self.assertGreater(helper.rerank([dict(job)], restored)[0]['score'], job['score'])
            restored.mark(job, 'Rejected')
            self.assertEqual(helper.rerank([dict(job)], restored)[0]['score'], job['score'])
            restored.mark(job, 'Skipped', 'Wrong stack')
            self.assertLess(helper.rerank([dict(job)], restored)[0]['score'], job['score'])

    def test_fallback_and_actions(self):
        job = poll.rank(JOB)
        self.assertIn('Flask/FastAPI', job['related'])
        model = Mock()
        model.embed.side_effect = RuntimeError()
        self.assertEqual(helper.rerank([job], semantic=True, encoder=model), [job])
        self.assertIn(JOB['url'],helper.draft(job, 'Email'))
        self.assertIn('referring', helper.draft(job, 'Referral'))
        self.assertTrue(all(len(b.get('callback_data','').encode())<=64
                            for row in poll.keyboard(job, 'Skipped')['inline_keyboard'] for b in row))

    def test_forward(self):
        links = helper.forwarded({'text':'https://www.linkedin.com/jobs/view/123456789?track=private '
                                    'https://www.naukri.com/job-listings-software-eng-1234567890?token=a '
                                    'https://evil.example/?bad=1'})
        self.assertEqual(len(links),2)
        self.assertNotIn('?',str(links))

    @patch.object(sources, 'request')
    def test_workday(self, req):
        req.side_effect = [Mock(**{'json.return_value':dict(jobPostings=[
            dict(title='Software Engineer',externalPath='/job/Pune/Software_JR40',locationsText='Pune')])}),
            Mock(**{'json.return_value':dict(jobPostingInfo=dict(location='Pune',timeType='Full time',
                    jobDescription='1 year of experience'))})]
        result = list(sources.workday('salesforce',poll.candidate))
        self.assertTrue(poll.wanted(result[0]))
        self.assertEqual(result[0]['uid'],'wd:salesforce:JR40')

    @patch.object(sources, 'request')
    def test_keka(self, req):
        req.side_effect=[Mock(text='/ats/documents/093f2740-acad-44e1-8739-6e28b7c56310/careerportal/'),
                         Mock(**{'json.return_value':[dict(id=4,title='Software Engineer',
                          experience='4–6',jobLocations=[dict(countryCode='IN',city='Pune')])]})]
        self.assertFalse(poll.wanted(next(sources.keka('metaplore',poll.candidate))))

    def test_discovery(self):
        sites = {k:{} for k in sources.SITES}
        leads.capture('https://test.keka.com.evil.com/careers',sites)
        self.assertFalse(sites['keka'])
        leads.capture('https://test.keka.com/careers',sites)
        self.assertIn('test',sites['keka'])
        self.assertEqual(list(leads.funded_names('<rss><item><title>Acme raises $1M</title></item></rss>')),['Acme'])
        self.assertEqual(sources.zoho_data(r"var jobs = JSON.parse('[{\x22id\x22:1}]');"),[{'id':1}])

    @patch.dict(os.environ, TELEGRAM_CHAT_ID='123', TELEGRAM_BOT_TOKEN='test')
    @patch.object(poll.time,'sleep')
    @patch.object(poll,'send_telegram')
    @patch.object(poll,'telegram_call')
    def test_private_drafts(self, api, send, sleep):
        job = poll.rank(JOB)
        def update(owner):
            return dict(update_id=owner,callback_query={'from':{'id':owner},'message':{'chat':{'id':123}},
                                                'data':'Referral:'+helper.key(job)})
        api.side_effect=[[update(1),update(123)],[]]
        poll.process_actions([job])
        send.assert_called_once()
        self.assertIn('referring',send.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
