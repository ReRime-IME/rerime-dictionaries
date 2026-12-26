import base64
import copy
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ops'))
from release_watch import (tick, DAY, FAILING, NO_RUNNER_BACKOFF, REPO, V1, V2, V4, PROFILES, RequestError, check_state,
                           period, release_identity, run_title, settled_release)


def at(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp())


START = at('2027-01-09')  # The first monthly update: the second Saturday of January 2027.
MONTH = '2027-01'
WORKFLOW_FILE = Path(__file__).resolve().parents[1] / '.github/workflows/dictionary.yml'


def done(completed=MONTH):
    """Every profile has finished this month's update; v1 in the original top-level fields."""
    return {'completed_period':completed, 'profiles':{profile:{'completed_period':completed} for profile in (V2, V4)}}


def upstream(identity, published, **changes):
    return dict(dict(id=identity,draft=False,prerelease=False,published_at=published), **changes)


def job(name, conclusion, runner_id=None, steps=0):
    return dict(name=name, conclusion=conclusion, runner_id=runner_id, steps=[{}]*steps)


# Job lists recorded from real runs of dictionary.yml (December 2026).
SKIPPED=[job('build','skipped'),job('promote','skipped'),job('cleanup','skipped')]
CHECK_DROPPED=[job('check','cancelled',0)]+SKIPPED  # 51666452977
BUILD_DROPPED=[job('check','success',462,9),job('build','cancelled',0)]+SKIPPED[1:]  # 49611896412
BUILD_TIMEOUT=[job('check','success',485,9),job('build','cancelled',486,13)]+SKIPPED[1:]  # 51485497040


class FakeAPI:
    token = 'test-only'
    def __init__(self, expires=40*DAY, v2_expires=None, v4_expires=None, missing=(), release=42):
        self.calls=[]
        self.expires={V1:START+expires, V2:START+(expires if v2_expires is None else v2_expires),
                      V4:START+(expires if v4_expires is None else v4_expires)}
        self.missing=set(missing)
        self.release=release
        self.runs=[]
        self.fail_post=None
        self.jobs={}
        self.fail_jobs=None
    def posts(self):
        return [call[2] for call in self.calls if call[1]=='POST']
    def run_for(self, request_id, profile, status='completed', conclusion='success'):
        run=dict(id=100+len(self.runs), display_title=run_title(profile, request_id),
                 status=status, conclusion=conclusion)
        self.runs.append(run)
        return run
    def request(self,path,method='GET',body=None,etag=None):
        self.calls.append((path,method,body,etag))
        if method=='POST':
            if self.fail_post: raise self.fail_post
            return None,None
        if path.endswith('/releases?per_page=20'):
            return [upstream(self.release+1,'2027-01-05T00:00:00Z'),upstream(self.release,'2026-12-30T00:00:00Z')],None
        if '/contents/' in path:
            profile=next(profile for profile in PROFILES if profile in path)
            self.assertChannelPath(path, profile)
            if profile in self.missing: raise RequestError(404)
            payload=dict(repository=REPO,expires_at=self.expires[profile])
            envelope=dict(payload_base64=base64.b64encode(json.dumps(payload).encode()).decode())
            return dict(content=base64.b64encode(json.dumps(envelope).encode()).decode()),None
        if '/runs?' in path:return {'workflow_runs':list(self.runs)},None
        if path.endswith('/jobs?per_page=100'):
            if self.fail_jobs: raise self.fail_jobs
            return {'jobs':self.jobs.get(int(path.split('/')[-2]),[job('check','failure',7,3)])},None
        if '/actions/runs/' in path:
            return next(run for run in self.runs if str(run['id'])==path.rsplit('/',1)[1]),None
        raise AssertionError(path)
    @staticmethod
    def assertChannelPath(path, profile):
        assert path==f'repos/{REPO}/contents/channels/{profile}.json?ref=channel', path


class MonthlyScheduleTests(unittest.TestCase):
    def test_period_changes_on_the_second_saturday(self):
        for day,expected in (('2026-12-26','2026-12'),('2027-01-08T23:59:59','2026-12'),('2027-01-09','2027-01'),
                             ('2027-02-12','2027-01'),('2027-02-13','2027-02'),('2027-05-07','2027-04'),
                             ('2027-05-08','2027-05'),('2027-08-13','2027-07'),('2027-08-14','2027-08')):
            with self.subTest(day=day):self.assertEqual(period(at(day)),expected)

    def test_newest_release_that_is_a_week_old(self):
        releases=[upstream(5,'2027-01-03T00:00:01Z'),upstream(4,'2027-01-02T00:00:00Z'),upstream(3,'2026-12-20T00:00:00Z'),
                  upstream(6,'2027-01-01T00:00:00Z',prerelease=True),upstream(7,'2027-01-01T00:00:00Z',draft=True)]
        self.assertEqual(settled_release(releases,START),'4')
        self.assertEqual(settled_release(releases[::-1],START),'4')
        with self.assertRaises(ValueError):settled_release(releases[:1],START)

    def test_nothing_starts_before_the_first_month_even_with_empty_state(self):
        api=FakeAPI();state={}
        self.assertEqual(tick(api,state,at('2026-12-27'),lambda:None),{'v1':'unchanged','v2':'unchanged','v4':'unchanged'})
        self.assertEqual(tick(api,state,START-1,lambda:None),{'v1':'unchanged','v2':'unchanged','v4':'unchanged'})
        self.assertFalse(api.posts())
        self.assertEqual(tick(api,state,START,lambda:None)['v1'],'dispatched')

    def test_new_upstream_releases_wait_for_the_next_month(self):
        api=FakeAPI();state=done();api.release=99
        for days in range(0,35):
            self.assertEqual(set(tick(api,state,START+days*DAY,lambda:api.expires.update(dict.fromkeys(PROFILES,START+99*DAY))).values()),{'unchanged'})
        self.assertFalse(api.posts())
        self.assertFalse([call for call in api.calls if 'releases' in call[0]])
        self.assertEqual(tick(api,state,at('2027-02-13'),lambda:None)['v1'],'dispatched')

    def test_failed_update_gives_up_until_next_month_but_still_renews(self):
        api=FakeAPI(expires=15*DAY);state=done();del state['completed_period'];now=START
        for _ in range(3):
            self.assertEqual(tick(api,state,now,lambda:None)['v1'],'dispatched')
            self.assertEqual(state['pending']['operation'],'release')
            api.run_for(state['pending']['request_id'],V1,conclusion='failure')
            self.assertEqual(tick(api,state,now+900,lambda:None)['v1'],'failed')
            now+=7*3600
        self.assertEqual(tick(api,state,now,lambda:None)['v1'],'gave-up')
        self.assertIn('gave-up',FAILING)
        self.assertNotIn('blocked',state)
        tick(api,state,START+6*DAY,lambda:None)
        self.assertEqual(state['pending']['operation'],'renew')
        api.run_for(state['pending']['request_id'],V1)
        api.expires[V1]=START+40*DAY
        self.assertEqual(tick(api,state,START+6*DAY+900,lambda:None)['v1'],'completed')
        self.assertEqual(state['gave_up_period'],MONTH)
        self.assertNotIn('completed_period',state)

    def test_failures_of_another_month_do_not_count(self):
        api=FakeAPI();state=done('2026-12');state.update(attempts=2)
        tick(api,state,START,lambda:None)
        api.run_for(state['pending']['request_id'],V1,conclusion='failure')
        self.assertEqual(tick(api,state,START+900,lambda:None)['v1'],'failed')
        self.assertEqual(state['attempts'],1);self.assertNotIn('gave_up_period',state)

    def test_nearly_expired_channel_is_renewed_before_the_update(self):
        api=FakeAPI(expires=2*DAY);state={}
        tick(api,state,START,lambda:None)
        self.assertEqual(state['pending']['operation'],'renew')
        api.run_for(state['pending']['request_id'],V1)
        api.expires=dict.fromkeys(PROFILES,START+30*DAY)
        tick(api,state,START+900,lambda:None)
        self.assertNotIn('completed_period',state)
        tick(api,state,START+1800,lambda:None)
        self.assertEqual(state['pending']['operation'],'release')


class WatcherTests(unittest.TestCase):
    def test_daily_channel_read_and_no_dispatch_when_unchanged(self):
        api=FakeAPI();state=done()
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'unchanged','v2':'unchanged','v4':'unchanged'})
        self.assertEqual(len(api.calls),3)  # Three channels.
        tick(api,state,START+900,lambda:None)
        self.assertEqual(len(api.calls),3)
        tick(api,state,START+DAY,lambda:None)
        self.assertEqual(len(api.calls),6)
        self.assertFalse(api.posts())

    def test_dispatch_persisted_before_post_and_complete_after_success(self):
        api=FakeAPI();state={'profiles':{V2:done()['profiles'][V2]}};saved=[]
        self.assertEqual(tick(api,state,START,lambda:saved.append(copy.deepcopy(state)))['v1'],'dispatched')
        self.assertIn('pending',saved[-1])
        self.assertNotIn('completed_period',state)
        run=api.run_for(state['pending']['request_id'],V1,status='in_progress',conclusion=None)
        self.assertEqual(tick(api,state,START+900,lambda:None)['v1'],'running')
        run.update(status='completed',conclusion='success')
        self.assertEqual(tick(api,state,START+1800,lambda:None)['v1'],'completed')
        self.assertEqual((state['completed_release'],state['completed_period']),('42',MONTH))
        self.assertEqual(len(api.posts()),1)

    def test_ambiguous_dispatch_survives_restart_without_resend(self):
        api=FakeAPI();api.fail_post=RequestError();state={}
        with self.assertRaises(RequestError):tick(api,state,START,lambda:None)
        recovered=json.loads(json.dumps(state))
        self.assertEqual(tick(api,recovered,START+900,lambda:None),{'v1':'awaiting-run','v2':'waiting','v4':'waiting'})
        self.assertEqual(len(api.posts()),1)
        tick(api,recovered,START+DAY+1,lambda:None)
        self.assertEqual(recovered['blocked'],'dispatch-not-found')

    def test_failed_run_backoff_and_access_failure(self):
        api=FakeAPI();state=done('2026-12');tick(api,state,START,lambda:None)
        api.run_for(state['pending']['request_id'],V1,conclusion='failure')
        self.assertEqual(tick(api,state,START+900,lambda:None)['v1'],'failed')
        self.assertEqual(state['completed_period'],'2026-12')
        self.assertEqual(tick(api,state,START+1000,lambda:None)['v1'],'backoff')
        state={};api.fail_post=RequestError(403)
        with self.assertRaises(RequestError):tick(api,state,START,lambda:None)
        self.assertEqual(state['blocked'],'dispatch-access-or-input')
        self.assertNotIn('pending',state)

    def test_renew_only_near_expiry(self):
        api=FakeAPI(expires=9*DAY);state=done()
        tick(api,state,START,lambda:None)
        inputs=api.posts()[-1]['inputs']
        self.assertEqual(inputs['operation'],'renew')
        self.assertEqual(inputs['release_id'],'')
        self.assertEqual(set(inputs),{'operation','release_id','request_id'})

    def test_missing_token_never_dispatches_and_nightly_rejected(self):
        api=FakeAPI();api.token=None
        self.assertEqual(tick(api,{},START,lambda:None),{'v1':'credential-required','v2':'waiting','v4':'waiting'})
        self.assertFalse(api.posts())
        with self.assertRaises(ValueError):release_identity(dict(id=1,draft=False,prerelease=True,published_at='date'))


class NoRunnerTests(unittest.TestCase):
    def finish(self, api, state, now, jobs, conclusion='failure'):
        """Dispatches v1 at `now` and ends its run 900 seconds later."""
        self.assertEqual(tick(api,state,now,lambda:None)['v1'],'dispatched')
        run=api.run_for(state['pending']['request_id'],V1,conclusion=conclusion)
        api.jobs[run['id']]=jobs
        return tick(api,state,now+900,lambda:None)['v1']

    def pending_v1(self):
        state=done();state['completed_period']='2026-12'
        return FakeAPI(),state

    def test_dropped_jobs_retry_without_limit_and_then_complete(self):
        api,state=self.pending_v1();now=START
        for jobs in [CHECK_DROPPED]*5+[BUILD_DROPPED]:
            self.assertEqual(self.finish(api,state,now,jobs),'no-runner')
            self.assertNotIn('blocked',state)
            self.assertEqual(state['attempts'],0)
            self.assertNotIn(tick(api,state,now+900+NO_RUNNER_BACKOFF-1,lambda:None)['v1'],('dispatched','blocked'))
            now+=900+NO_RUNNER_BACKOFF
        self.assertEqual(state['completed_period'],'2026-12')
        self.assertEqual(self.finish(api,state,now,[],'success'),'completed')
        self.assertEqual(state['completed_period'],MONTH)
        self.assertNotIn('no_runner_since',state)

    def test_real_failures_give_up_after_three_and_shortages_do_not_count(self):
        failed=[job('check','failure',7,5)]+SKIPPED
        api,state=self.pending_v1();now=START
        for jobs,conclusion,event in ((failed,'failure','failed'),(CHECK_DROPPED,'failure','no-runner'),
                                      (BUILD_TIMEOUT,'cancelled','failed'),(CHECK_DROPPED,'failure','no-runner')):
            self.assertEqual(self.finish(api,state,now,jobs,conclusion),event)
            self.assertNotIn('gave_up_period',state)
            now+=7*3600
        self.assertEqual(state['attempts'],2)
        self.assertEqual(self.finish(api,state,now,failed),'failed')
        self.assertEqual(state['gave_up_period'],MONTH)

    def test_only_a_job_without_a_machine_counts_as_a_shortage(self):
        for jobs,conclusion in ((BUILD_TIMEOUT,'cancelled'),(BUILD_TIMEOUT,'failure'),
                                (CHECK_DROPPED,'cancelled'),  # Cancelled by a person while queued.
                                (CHECK_DROPPED+[job('other','failure',7,2)],'failure'),
                                (SKIPPED,'failure'),([],'failure')):
            api,state=self.pending_v1()
            self.assertEqual(self.finish(api,state,START,jobs,conclusion),'failed')
            self.assertEqual(state['attempts'],1)

    def test_job_list_error_keeps_the_run_pending(self):
        api,state=self.pending_v1();api.fail_jobs=RequestError(502)
        with self.assertRaises(RequestError):self.finish(api,state,START,CHECK_DROPPED)
        self.assertIn('pending',state)
        api.fail_jobs=None
        self.assertEqual(tick(api,state,START+1800,lambda:None)['v1'],'no-runner')

    def test_lasting_shortage_stays_visible_between_retries(self):
        api,state=self.pending_v1()
        self.finish(api,state,START,CHECK_DROPPED)
        self.assertEqual(tick(api,state,START+1800,lambda:None)['v1'],'backoff')
        self.finish(api,state,START+DAY,CHECK_DROPPED)
        self.assertEqual(tick(api,state,START+DAY+1800,lambda:None)['v1'],'no-runner')
        self.assertIn('no-runner',FAILING)


class ProfileWatcherTests(unittest.TestCase):
    def test_state_of_the_daily_watcher_loads_and_unknown_shapes_do_not(self):
        old={'format_version':1,'completed_release':'42','completed_producer':'a','observed_release':'42',
             'release_etag':'etag','next_release_check':START,'observed_producer':'a','producer_etag':'etag',
             'next_producer_check':START,'expires_at':START+40*DAY,'next_channel_check':START+DAY,'attempts':0,
             'last_run_id':7,'last_conclusion':'success','profiles':{V2:{'completed_release':'42'}}}
        state=check_state(json.loads(json.dumps(old)));api=FakeAPI()
        self.assertEqual(set(tick(api,state,at('2026-12-27'),lambda:None).values()),{'unchanged'})
        self.assertEqual({k:state[k] for k in old if k!='profiles'},{k:v for k,v in old.items() if k!='profiles'})
        self.assertFalse(api.posts())
        for broken in ({'format_version':2},{'format_version':1,'profiles':{V1:{}}},
                       {'format_version':1,'profiles':{'wanxiang-ios-arm64-rime1161-v3':{}}}):
            with self.assertRaises(ValueError):check_state(broken)

    def test_one_release_dispatches_v1_v2_then_v4_sequentially(self):
        api=FakeAPI(release=43);state=done('2026-12')
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'dispatched','v2':'waiting','v4':'waiting'})
        v1=api.posts()[0]
        self.assertNotIn('profile',v1['inputs'])
        self.assertEqual(v1['inputs']['release_id'],'43')
        run=api.run_for(v1['inputs']['request_id'],V1,status='in_progress',conclusion=None)
        self.assertEqual(tick(api,state,START+900,lambda:None),{'v1':'running','v2':'waiting','v4':'waiting'})
        run.update(status='completed',conclusion='success')
        self.assertEqual(tick(api,state,START+1800,lambda:None),{'v1':'completed','v2':'waiting','v4':'waiting'})
        self.assertEqual(len(api.posts()),1)
        self.assertEqual(tick(api,state,START+2700,lambda:None),{'v1':'unchanged','v2':'dispatched','v4':'waiting'})
        v2=api.posts()[1]
        self.assertEqual(v2['inputs'],dict(operation='release',release_id='43',
                                           request_id=v2['inputs']['request_id'],profile=V2))
        api.run_for(v2['inputs']['request_id'],V2)
        self.assertEqual(tick(api,state,START+3600,lambda:None),{'v1':'waiting','v2':'completed','v4':'waiting'})
        self.assertEqual(len(api.posts()),2)
        self.assertEqual(tick(api,state,START+4500,lambda:None),{'v1':'unchanged','v2':'unchanged','v4':'dispatched'})
        v4=api.posts()[2]
        self.assertEqual(v4['inputs'],dict(operation='release',release_id='43',
                                           request_id=v4['inputs']['request_id'],profile=V4))
        api.run_for(v4['inputs']['request_id'],V4)
        self.assertEqual(tick(api,state,START+5400,lambda:None),{'v1':'waiting','v2':'waiting','v4':'completed'})
        self.assertEqual(tick(api,state,START+6300,lambda:None),{'v1':'unchanged','v2':'unchanged','v4':'unchanged'})
        self.assertEqual([profile_completed(state,profile) for profile in PROFILES],['43','43','43'])
        self.assertEqual(sum('/releases?' in call[0] for call in api.calls),1)
        self.assertEqual(len(api.posts()),3)

    def test_v2_renew_near_expiry_while_v1_fine(self):
        api=FakeAPI(expires=25*DAY,v2_expires=8*DAY);state=done()
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'unchanged','v2':'dispatched','v4':'unchanged'})
        self.assertEqual(api.posts()[0]['inputs'],dict(operation='renew',release_id='',profile=V2,
                         request_id=state['profiles'][V2]['pending']['request_id']))
        self.assertNotIn('pending',state)

    def test_v4_renew_near_expiry_while_v1_and_v2_fine(self):
        api=FakeAPI(expires=25*DAY,v4_expires=8*DAY);state=done()
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'unchanged','v2':'unchanged','v4':'dispatched'})
        self.assertEqual(api.posts()[0]['inputs'],dict(operation='renew',release_id='',profile=V4,
                         request_id=state['profiles'][V4]['pending']['request_id']))
        self.assertNotIn('pending',state)
        self.assertNotIn('pending',state['profiles'][V2])

    def test_missing_v2_channel_never_blocks_or_bootstraps_and_others_continue(self):
        api=FakeAPI(release=43,missing={V2});state=done('2026-12')
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'dispatched','v2':'channel-missing','v4':'waiting'})
        api.run_for(api.posts()[0]['inputs']['request_id'],V1)
        self.assertEqual(tick(api,state,START+900,lambda:None)['v1'],'completed')
        self.assertEqual(tick(api,state,START+1800,lambda:None),{'v1':'unchanged','v2':'channel-missing','v4':'dispatched'})
        api.run_for(api.posts()[1]['inputs']['request_id'],V4)
        self.assertEqual(tick(api,state,START+2700,lambda:None)['v4'],'completed')
        self.assertEqual(tick(api,state,START+3600,lambda:None),{'v1':'unchanged','v2':'channel-missing','v4':'unchanged'})
        self.assertEqual(len(api.posts()),2)
        self.assertNotIn('blocked',state['profiles'][V2])
        api.missing.clear()  # Rechecked daily; a restored channel resumes v2.
        self.assertEqual(tick(api,state,START+DAY,lambda:None)['v2'],'dispatched')

    def test_missing_v4_channel_reports_and_v1_v2_continue(self):
        api=FakeAPI(release=43,missing={V4});state=done('2026-12')
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'dispatched','v2':'waiting','v4':'channel-missing'})
        self.assertNotIn('blocked',state['profiles'][V4])
        self.assertTrue(state['profiles'][V4]['channel_missing'])

    def test_transient_v2_channel_error_does_not_starve_v1(self):
        api=FakeAPI(expires=9*DAY);state=done()
        original=api.request
        def request(path,**kw):
            if V2 in path: raise RequestError(502)
            return original(path,**kw)
        api.request=request
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'dispatched','v2':'channel-error','v4':'waiting'})
        self.assertNotIn('next_channel_check',state['profiles'][V2])

    def test_reconcile_matches_each_profile_exact_run_title(self):
        workflow=WORKFLOW_FILE.read_text()
        self.assertIn("run-name: Dictionary ${{ inputs.request_id || github.run_id }}"
                      "${{ inputs.profile == 'wanxiang-ios-arm64-rime1161-v2' && ' v2' || "
                      "inputs.profile == 'wanxiang-ios-arm64-rime1161-v4' && ' v4' || '' }}",workflow)
        self.assertIn('options: [wanxiang-ios-arm64-rime1161-v1, wanxiang-ios-arm64-rime1161-v2, '
                      'wanxiang-ios-arm64-rime1161-v4]',workflow)
        self.assertEqual(run_title(V1,'abc'),'Dictionary abc')
        self.assertEqual(run_title(V2,'abc'),'Dictionary abc v2')
        self.assertEqual(run_title(V4,'abc'),'Dictionary abc v4')
        api=FakeAPI(v2_expires=8*DAY);state=done()
        tick(api,state,START,lambda:None)
        request_id=state['profiles'][V2]['pending']['request_id']
        api.run_for(request_id,V1)  # Same nonce, v1 title: must not be adopted as the v2 run.
        self.assertEqual(tick(api,state,START+900,lambda:None)['v2'],'awaiting-run')
        api.run_for(request_id,V2,status='in_progress',conclusion=None)
        self.assertEqual(tick(api,state,START+1800,lambda:None)['v2'],'running')
        self.assertEqual(state['profiles'][V2]['pending']['run_id'],api.runs[1]['id'])

    def test_reconcile_v4_ignores_other_profiles_titles(self):
        api=FakeAPI(v4_expires=8*DAY);state=done()
        tick(api,state,START,lambda:None)
        request_id=state['profiles'][V4]['pending']['request_id']
        api.run_for(request_id,V1);api.run_for(request_id,V2)
        self.assertEqual(tick(api,state,START+900,lambda:None)['v4'],'awaiting-run')
        api.run_for(request_id,V4)
        self.assertEqual(tick(api,state,START+1800,lambda:None),{'v1':'waiting','v2':'waiting','v4':'completed'})
        self.assertEqual(state['profiles'][V4]['last_run_id'],api.runs[2]['id'])

    def test_blocked_and_backoff_are_isolated_per_profile(self):
        api=FakeAPI(release=43);state=done('2026-12');state['blocked']='workflow-failed'
        state['profiles'][V4]['completed_period']=MONTH  # Keep v4 idle; covered below.
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'blocked','v2':'dispatched','v4':'unchanged'})
        self.assertEqual(api.posts()[0]['inputs']['profile'],V2)
        api.run_for(api.posts()[0]['inputs']['request_id'],V2,conclusion='failure')
        self.assertEqual(tick(api,state,START+900,lambda:None),{'v1':'blocked','v2':'failed','v4':'waiting'})
        self.assertEqual(tick(api,state,START+1800,lambda:None),{'v1':'blocked','v2':'backoff','v4':'unchanged'})
        self.assertEqual(state['blocked'],'workflow-failed')
        self.assertNotIn('retry_after',state)
        # v2 backoff does not hold v1 once v1 is unblocked.
        del state['blocked']
        self.assertEqual(tick(api,state,START+2700,lambda:None),{'v1':'dispatched','v2':'backoff','v4':'unchanged'})
        # A blocked v4 does not hold v1 or v2.
        api=FakeAPI(release=43);state=done('2026-12');state['profiles'][V4]['blocked']='workflow-failed'
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'dispatched','v2':'waiting','v4':'blocked'})
        api=FakeAPI();state=done()
        for slot in (state,state['profiles'][V2],state['profiles'][V4]):slot['blocked']='x'
        self.assertEqual(tick(api,state,START,lambda:None),{'v1':'blocked','v2':'blocked','v4':'blocked'})
        self.assertFalse(api.calls)


def profile_completed(state, profile):
    return state['completed_release'] if profile==V1 else state['profiles'][profile]['completed_release']
