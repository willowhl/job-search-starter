import tempfile, unittest
from unittest.mock import patch
from pathlib import Path
from v3_pipeline import canonical, connect, index, duplicates, screen, route, plan, extract, endpoint

class WorkflowTests(unittest.TestCase):
    def job(self, **kw):
        return dict(dict(job_id='test',job_url='https://job-boards.greenhouse.io/example/jobs/123',company='Example',job_title='Program Manager',country='US',status='Needs user'),**kw)
    def test_tracking_url_and_host(self):
        self.assertEqual(canonical('https://boards.greenhouse.io/example/jobs/123?utm_source=x'),canonical(self.job()['job_url']))
    def test_company_title_dedup(self):
        with tempfile.TemporaryDirectory() as t:
            db=connect(Path(t)/'db'); index(db,[self.job()])
            self.assertTrue(duplicates(db,self.job(job_url='https://example.com/other')))
    def test_unknown_salary_not_zero(self):
        self.assertEqual(screen(self.job(),{})['salary'],'Needs Verification')
    def test_59999_excluded_60000_considered(self):
        for amount, excluded in [(59999,True),(60000,False),(70000,False)]:
            r=screen(self.job(salary_min=amount,salary_max=amount,pay_period='year',currency='USD',salary_fixed_confirmed=True),{"compensation":{"US":{"period":"year","currency":"USD","minimum_base":60000}}})
            self.assertEqual(r['state']=='Excluded',excluded)
    def test_no_country_implies_candidate_authorization(self):
        r = screen(self.job(country='GB'), {})
        self.assertIn('not confirmed', r['authorization'])
    def test_technical_collaboration_not_excluded(self):
        self.assertNotEqual(screen(self.job(required_qualifications='coordinate game engineers and architecture reviews'),{})['state'],'Excluded')
    def test_explicit_required_code_excluded(self):
        j=self.job(); j['verified_mandatory_requirements']=[dict(kind='software_programming',quote='Must implement production code',source_url=j['job_url'])]
        self.assertEqual(screen(j,{})['state'],'Excluded')
    def test_legacy_sponsorship_exclusion_requires_review(self):
        for job in (
            self.job(status='Excluded – No Sponsorship'),
            self.job(status='Skipped', sponsorship_status='Excluded – No Sponsorship'),
        ):
            self.assertEqual(screen(job,{})['state'],'Needs user')
    def test_reviewed_stem_opt_block_requires_quote_and_source(self):
        job=self.job(stem_opt_screen='BLOCKED', stem_opt_block_quote='We do not hire candidates on STEM OPT.')
        self.assertNotEqual(screen(job,{})['state'],'Excluded')
        job['stem_opt_block_source']=job['job_url']
        self.assertEqual(screen(job,{'work_authorization':{'screen_stem_opt':True}})['state'],'Excluded')
    def test_missing_pdf_and_sensitive_hold(self):
        j=self.job(); r=plan(j,{'confirmed_form_fields':{'email':'test@example.invalid'}},{'resumes':[]},[{'key':'email','label':'Email'},{'key':'sponsorship','label':'Future sponsorship'}],{})
        self.assertEqual(len(r['ordinary_fields']),1)
        self.assertEqual(len(r['held_fields']),1)
        self.assertFalse(r['final_submit_allowed'])
        self.assertFalse(r['submitted'])
    def test_ats_extract_preserves_unknowns(self):
        for provider,payload in [('greenhouse',{'jobs':[{'id':1,'title':'PM','absolute_url':'https://example.com/1','content':'JD'}]}),('ashby',{'jobs':[{'id':'1','title':'PM','jobUrl':'https://example.com/1','descriptionPlain':'JD'}]}),('lever',[{'id':'1','text':'PM','hostedUrl':'https://example.com/1','descriptionPlain':'JD'}])]:
            j=extract(provider,'example',payload)[0]
            self.assertIsNone(j['salary_min']); self.assertIsNone(j['country'])
    def test_token_cannot_be_url(self):
        with self.assertRaises(ValueError): endpoint('lever','../secret')
    def test_excluded_cannot_reach_ready(self):
        job=self.job(status='Excluded – Hard Skill Requirement')
        r=plan(job,{}, {'resumes':[]},[],{'browser_automation_allowed':True})
        self.assertTrue(any('Hard Skill Requirement' in b for b in r['blockers']))
        self.assertNotEqual(r['state'],'Ready for browser review')
    def test_pdf_tamper_invalidates_approval(self):
        import hashlib
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'resumes/fixture.pdf'; p.parent.mkdir(); p.write_bytes(b'%PDF-test-fixture-only')
            registry={'resumes':[dict(path=str(p),version='fixture',language='en',routes=['A-PM-US'],approved=True,sha256=hashlib.sha256(p.read_bytes()).hexdigest())]}
            j=self.job(resume_variant='A-PM-US')
            with patch('v3_pipeline.PRIVATE', Path(t)):
                self.assertEqual(route(j,registry)['state'],'Selected')
                p.write_bytes(b'changed')
                self.assertEqual(route(j,registry)['state'],'Needs user')

if __name__=='__main__': unittest.main()
