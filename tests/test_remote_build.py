"""The hand-over between the GitHub job and the Codemagic Mac, without either service."""
import importlib.util,io,json,os,re,stat,subprocess,sys,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'ci'),str(ROOT/'tools')]
import codemagic,codemagic_build
from codemagic import CodemagicError
from compare_published import differences
from promote import require_plan

APP='a'*24;BUILD='b'*24
PLAN=dict(format_version=1,mode='build',operation='release',profile='wanxiang-ios-arm64-rime1161-v1',upstream_revision='c'*40,
          package_revision=93,minimum_app_build=21,tool_commit='d'*40,tool_digest='e'*64,
          source_files=[dict(path='LICENSE',size=1,git_blob_sha='f'*40)],previous=dict(manifest='not sent'))

class Clock:
    now=0
    def __call__(self):return self.now
    def sleep(self,seconds):self.now+=seconds

class RemoteBuildTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup);self.root=Path(temporary.name)

    def archive(self,entries):
        path=self.root/'made.zip'
        with zipfile.ZipFile(path,'w') as target:
            for name,data,kind in entries:
                item=zipfile.ZipInfo(name);item.external_attr=(kind|0o644)<<16
                target.writestr(item,data)
        return path

    def test_plan_reaches_the_mac_without_the_previous_release(self):
        text=codemagic.encode_plan(PLAN)
        self.assertEqual(codemagic_build.decode_plan(text),{key:value for key,value in PLAN.items() if key!='previous'})
        with self.assertRaises(ValueError):codemagic_build.decode_plan(codemagic.encode_plan(dict(PLAN,mode='refresh')))

    def test_start_names_the_workflow_branch_and_exact_commit(self):
        with patch('codemagic.call',return_value={'data':{'id':BUILD}}) as call:
            self.assertEqual(codemagic.start('t',APP,'main',PLAN),BUILD)
        token,path,method,body=call.call_args.args
        self.assertEqual((path,method,body['workflow_id'],body['branch']),(f'apps/{APP}/builds','POST','dictionary','main'))
        self.assertEqual(body['environment']['variables']['RERIME_TOOL_COMMIT'],PLAN['tool_commit'])

    def test_wait_survives_early_404_and_short_outages_but_not_refusal(self):
        clock=Clock();done=dict(status='finished',artifacts=[])
        answers=[CodemagicError('request-refused',404),dict(data=dict(status='queued')),CodemagicError('network'),
                 dict(data=dict(status='building')),dict(data=done)]
        with patch('codemagic.call',side_effect=answers),patch('builtins.print'):
            self.assertEqual(codemagic.wait('t',BUILD,3600,clock,clock.sleep),done)
        for answer,reason in ((CodemagicError('request-refused',401),'request-refused'),(dict(data=dict(status='new-word')),'unknown-status')):
            with patch('codemagic.call',side_effect=[answer]),patch('builtins.print'),self.assertRaisesRegex(CodemagicError,reason):
                codemagic.wait('t',BUILD,3600,clock,clock.sleep)
        with patch('codemagic.call',return_value=dict(data=dict(status='building'))),patch('builtins.print'),self.assertRaisesRegex(CodemagicError,'deadline'):
            codemagic.wait('t',BUILD,600,clock,clock.sleep)

    def test_unfinished_and_interrupted_builds_are_not_used(self):
        with patch('codemagic.start',return_value=BUILD),patch('builtins.print'):
            with patch('codemagic.wait',return_value=dict(status='failed')),self.assertRaisesRegex(CodemagicError,'build-failed'):
                codemagic.build('t',APP,'main',PLAN,self.root/'out',60)
            with patch('codemagic.wait',side_effect=CodemagicError('cancelled')),patch('codemagic.call') as call,self.assertRaises(CodemagicError):
                codemagic.build('t',APP,'main',PLAN,self.root/'out',60)
            call.assert_called_once_with('t',f'builds/{BUILD}/cancel','POST')
        self.assertFalse((self.root/'out').exists())

    def test_unpack_takes_only_flat_plain_files(self):
        good=self.archive([('manifest-payload.json',b'{}',stat.S_IFREG),('consumer-a.log',b'x',stat.S_IFREG)])
        codemagic.unpack(good,self.root/'good')
        self.assertEqual({path.name for path in (self.root/'good').iterdir()},{'manifest-payload.json','consumer-a.log'})
        for number,entries in enumerate(([('../x',b'x',stat.S_IFREG)],[('/x',b'x',stat.S_IFREG)],[('a/b',b'x',stat.S_IFREG)],
                [('.hidden',b'x',stat.S_IFREG)],[('link',b'/etc/passwd',stat.S_IFLNK)],[('pipe',b'',stat.S_IFIFO)],[('dir/',b'',stat.S_IFDIR)],
                [('A',b'x',stat.S_IFREG),('a',b'x',stat.S_IFREG)],[(f'f{i}',b'x',stat.S_IFREG) for i in range(129)],[])):
            with self.subTest(entries=entries[:2]),self.assertRaises(CodemagicError):codemagic.unpack(self.archive(entries),self.root/f'bad{number}')

    def test_unpack_refuses_a_damaged_archive(self):
        good=self.archive([('one.json',b'12345',stat.S_IFREG)]).read_bytes()
        for number,data in enumerate((b'',b'not a zip',good.replace(b'12345',b'12346'),good[:-30])):
            (self.root/'made.zip').write_bytes(data)
            with self.subTest(number=number),self.assertRaisesRegex(CodemagicError,'artifact-format'):
                codemagic.unpack(self.root/'made.zip',self.root/f'damaged{number}')

    def test_artifact_has_the_name_codemagic_lists(self):
        # Codemagic lists zip files by name and hides other types in a bundle that it names itself.
        self.assertTrue(codemagic.ARTIFACT.endswith('.zip'))
        self.assertIn(repr(codemagic.ARTIFACT),(ROOT/'ci/codemagic_build.py').read_text())

    def test_mac_side_pack_round_trips_and_refuses_links(self):
        source=self.root/'output';source.mkdir();(source/'one.json').write_text('1');(source/'two.zip').write_bytes(b'zip')
        codemagic_build.pack(source,self.root/'x.zip');codemagic.unpack(self.root/'x.zip',self.root/'unpacked')
        self.assertEqual((self.root/'unpacked/two.zip').read_bytes(),b'zip')
        (source/'link').symlink_to('one.json')
        with self.assertRaises(ValueError):codemagic_build.pack(source,self.root/'y.zip')

    def test_token_goes_only_to_codemagic_and_only_over_https(self):
        seen=[]
        class Opener:
            def open(self,request,timeout):seen.append(request);return request
        with patch('codemagic.urllib.request.build_opener',return_value=Opener()):
            for url in ('https://codemagic.io/api/v3/x','https://storage.example.com/x','https://codemagic.io.example.com/x'):codemagic.open_url(url,'secret')
            with self.assertRaises(CodemagicError):codemagic.open_url('http://codemagic.io/x','secret')
        self.assertEqual([request.unredirected_hdrs.get('X-auth-token') for request in seen],['secret',None,None])
        self.assertFalse(any('secret' in str(request.headers) for request in seen))

    def test_the_build_never_starts_on_a_persons_mac(self):
        for settings in ({},{'CI':'true'},{'CM_BUILD_ID':BUILD}):
            with patch.dict(os.environ,settings,clear=True),patch('codemagic_build.subprocess') as process,self.assertRaisesRegex(ValueError,'codemagic-only'):
                codemagic_build.main()
            process.assert_not_called()
        result=subprocess.run([sys.executable,'scripts/local-release.py','--publish'],cwd=ROOT,capture_output=True,text=True)
        self.assertEqual(result.returncode,2);self.assertIn('--build-on-this-mac',result.stderr)

    def test_comparison_ignores_only_the_build_receipt(self):
        file=lambda path,digest:dict(path=path,size=1,sha256=digest)
        published=dict(files=[file('build-receipt.json','1'),file('build/a.bin','2'),file('b.txt','3')])
        self.assertEqual(differences(dict(files=[file('build-receipt.json','9'),*published['files'][1:]]),published),(2,[]))
        self.assertEqual(differences(dict(files=[file('build/a.bin','9'),file('c.txt','3')]),published),(2,['b.txt','build/a.bin','c.txt']))

    def test_a_trial_is_never_published(self):
        with self.assertRaisesRegex(ValueError,'trial'):require_plan(dict(PLAN,operation='trial'),0)

    def test_codemagic_configuration_has_no_trigger_or_secret(self):
        text=(ROOT/'codemagic.yaml').read_text();lock=json.loads((ROOT/'locks/engine.json').read_text())
        self.assertIn(f'\n  {codemagic.WORKFLOW}:\n',text);self.assertIn(f'- {codemagic.ARTIFACT}\n',text)
        self.assertEqual(re.search(r'xcode: (\S+)',text)[1],lock['xcode'])
        self.assertIsNone(re.search(r'^\s+(triggering|groups|publishing|vars):',text,re.M))

spec=importlib.util.spec_from_file_location('setup_remote_builds',ROOT/'ops/setup-remote-builds.py')
setup=importlib.util.module_from_spec(spec);spec.loader.exec_module(setup)

class SetupTests(unittest.TestCase):
    def test_the_token_is_never_an_argument_and_only_main_may_use_it(self):
        calls=[]
        def run(*args,data=None,binary=False):
            calls.append((args,data));return json.dumps(dict(branch_policies=[])) if args[-1].endswith('policies') else ''
        with patch.object(setup,'run',run):setup.store('secret-token',APP)
        self.assertFalse(any('secret-token' in part for args,_ in calls for part in args))
        self.assertEqual([args[3] for args,data in calls if data=='secret-token'],['CODEMAGIC_TOKEN'])
        self.assertIn('{"name": "main"}',[data for _,data in calls])
        with patch.object(setup,'run',lambda *args,**_:json.dumps(dict(branch_policies=[dict(name='*')])) if args[-1].endswith('policies') else ''):
            with self.assertRaisesRegex(setup.SetupError,'other branches'):setup.store('secret-token',APP)

    def test_keep_token_needs_a_stored_token(self):
        def gh(secrets,variables):
            return lambda path:dict(secrets=[dict(name=name) for name in secrets]) if path.endswith('secrets') else dict(variables=[dict(name=name) for name in variables])
        with patch.object(setup,'gh',gh(['CODEMAGIC_TOKEN'],['CODEMAGIC_APP_ID'])):setup.require_stored()
        for stored in (gh([],['CODEMAGIC_APP_ID']),gh(['CODEMAGIC_TOKEN'],[])):
            with patch.object(setup,'gh',stored),self.assertRaisesRegex(setup.SetupError,'no token yet'):setup.require_stored()
        with patch.object(setup,'gh',side_effect=setup.SetupError('missing')),self.assertRaisesRegex(setup.SetupError,'no token yet'):setup.require_stored()

    def test_app_is_reused_or_added_to_the_personal_account(self):
        def api(existing):
            def call(token,path,method='GET',body=None,**_):
                if method=='POST':posts.append((path,body));return dict(data=dict(id='new'))
                if path.startswith('user/teams'):return dict(data=[dict(id='shared',personal=False),dict(id='mine',personal=True)])
                if path.startswith('user/apps'):return dict(data=[dict(id=name) for name in existing])
                url,team=existing[path.split('/')[1]];return dict(data=dict(id=path.split('/')[1],repository=dict(url=url),team_id=team,archived=False))
            return call
        for existing,expected,added in (({'x':('https://github.com/ReRime-IME/rerime-dictionaries','mine')},'x',0),
                ({'x':('https://github.com/other/rerime-dictionaries.git','mine')},'new',1),({'x':(setup.URL,'shared')},'new',1),({},'new',1)):
            posts=[]
            with self.subTest(existing=existing),patch.object(setup,'call',api(existing)),patch('builtins.print'):
                self.assertEqual(setup.codemagic_app('t'),expected);self.assertEqual(len(posts),added)
                if added:self.assertEqual((posts[0][0],posts[0][1]['provider']),('teams/mine/apps','generic'))

    def test_server_name_cannot_carry_options_or_commands(self):
        with patch.object(setup,'run') as run:
            for name in ('-oProxyCommand=x','a b','a;b','$(x)',''):
                with self.assertRaises(setup.SetupError):setup.scheduler(name,'a'*40)
            run.assert_not_called()

if __name__=='__main__':unittest.main()
