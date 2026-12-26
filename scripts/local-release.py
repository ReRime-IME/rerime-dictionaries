#!/usr/bin/env python3
"""Report what is due. Dictionaries are built remotely, not on this Mac.

Without options, or with --check, it only reads and reports. `.github/workflows/dictionary.yml`
builds, tests and publishes. --build-on-this-mac is the last resort when every remote path is
down: it compiles here, boots a Simulator and uses this Mac fully for minutes. It needs the
locked Xcode, the locked iOS Simulator runtime and a signed-in `gh`. With --publish it also
needs RERIME_SIGNING_KEY_FILE, an owner-only file that is never printed or copied, and
starts the mirror workflow afterwards.
"""
import argparse,fcntl,json,os,shutil,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from contract import PROFILE,PROFILE_V2,PROFILE_V4
from release_http import REPO,api

NAMES={'v1':PROFILE,'v2':PROFILE_V2,'v4':PROFILE_V4}
LOCK=json.loads((ROOT/'locks/engine.json').read_text())
DEVICE='com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro'
WORKFLOW=f'repos/{REPO}/actions/workflows/dictionary.yml/runs?per_page=20'

def git(*args):return subprocess.check_output(['git',*args],cwd=ROOT,text=True).strip()

def require_published_source():
    """The release records this commit, so it must be exactly what main holds."""
    if git('status','--porcelain'):raise ValueError('publish-needs-a-clean-checkout')
    if git('rev-parse','HEAD')!=api(f'repos/{REPO}/git/ref/heads/main')['object']['sha']:raise ValueError('publish-needs-current-main')

def require_no_cloud_run():
    """Both paths take the next shared package revision, so only one may run."""
    if any(run['status']!='completed' for run in api(WORKFLOW)['workflow_runs']):raise ValueError('cloud-run-in-progress')

def read_key():
    path=Path(os.environ.get('RERIME_SIGNING_KEY_FILE') or '/nonexistent')
    if path.is_symlink() or not path.is_file():raise ValueError('signing-key-file')
    if path.stat().st_mode&0o077:raise ValueError('signing-key-permissions')
    return path.read_text().strip()

def simulator():
    """A device of our own, so no existing Simulator is booted, reset or changed."""
    runtime='com.apple.CoreSimulator.SimRuntime.iOS-'+LOCK['ios'].replace('.','-')
    udid=subprocess.check_output(['xcrun','simctl','create',f'ReRime-Dictionary-{os.getpid()}',DEVICE,runtime],text=True).strip()
    try:
        subprocess.run(['xcrun','simctl','boot',udid],check=True)
        subprocess.run(['xcrun','simctl','bootstatus',udid,'-b'],check=True,stdout=subprocess.DEVNULL)
    except BaseException:
        remove_simulator(udid);raise
    return udid

def remove_simulator(udid):
    subprocess.run(['xcrun','simctl','shutdown',udid],stderr=subprocess.DEVNULL)
    subprocess.run(['xcrun','simctl','delete',udid],check=True)

def tool(*args,cwd=ROOT,**settings):
    """Every stage gets only its own settings, so profiles cannot affect each other."""
    env={name:value for name,value in os.environ.items() if not name.startswith('RERIME_')}
    subprocess.run(['python3',*map(str,args)],cwd=cwd,check=True,env=dict(env,**settings))

def start_mirrors():
    """The same mirror copy and release pruning that follow a cloud release."""
    subprocess.run(['gh','workflow','run','mirror.yml','--repo',REPO,'--ref','main','-f','retention=apply'],check=True)

def release(name,operation,publish,check_only=False):
    profile=NAMES[name];work=ROOT/'.build/local'/time.strftime(f'%Y%m%dT%H%M%S-{name}');work.mkdir(parents=True)
    key=read_key() if publish else None
    if publish:require_published_source();require_no_cloud_run()
    tool('tools/check_release.py','check','--output',work/'check','--profile',profile,'--operation',operation)
    plan=json.loads((work/'check/check.json').read_text());output=work/'output'
    if check_only:
        old=plan['previous'];days=(old['channel']['expires_at']-time.time())/86400 if old else None
        print(json.dumps(dict(stage='due',profile=name,action=dict(build='new dictionary',refresh='renew',noop='nothing')[plan['mode']],
            channel_days_left=days and round(days,1))),flush=True)
        shutil.rmtree(work);return False
    if plan['mode']=='build':
        udid=simulator()
        try:
            tool('-c','from ci_build import produce;produce()',cwd=ROOT/'tools',RERIME_SIMULATOR_UDID=udid,
                RERIME_BUILD_WORK=str(work/'work'),RERIME_BUILD_OUTPUT=str(output),RERIME_CHECK_PLAN=str(work/'check/check.json'),
                RERIME_PROFILE=profile,RERIME_UPSTREAM_REVISION=plan['upstream_revision'],
                RERIME_PACKAGE_REVISION=str(plan['package_revision']),RERIME_APP_BUILD=str(plan['minimum_app_build']))
        finally:remove_simulator(udid)
        shutil.rmtree(work/'work')  # About 1 GB of intermediates; the package and its receipts stay.
    if publish and plan['mode']!='noop':
        require_no_cloud_run()
        tool('tools/promote.py','--plan',work/'check/check.json','--output',output,'--profile',profile,RERIME_SIGNING_KEY=key)
    print(json.dumps(dict(stage='local-release',profile=name,mode=plan['mode'],package_revision=plan['package_revision'],
        published=publish and plan['mode']!='noop',directory=str(work))),flush=True)
    return publish and plan['mode']!='noop'

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('profiles',nargs='*',metavar='PROFILE',help='v4, v2 or v1; default: all three')
    parser.add_argument('--operation',choices=['release','renew'],default='release')
    action=parser.add_mutually_exclusive_group()
    action.add_argument('--check',action='store_true',help='only report what is due (default)')
    action.add_argument('--build-on-this-mac',action='store_true',help='last resort: compile here instead of remotely')
    parser.add_argument('--publish',action='store_true',help='only together with --build-on-this-mac')
    args=parser.parse_args()
    if args.publish and not args.build_on_this_mac:parser.error('dictionaries are built remotely; --publish also needs --build-on-this-mac')
    if unknown:=set(args.profiles)-set(NAMES):parser.error('unknown profile: '+', '.join(sorted(unknown)))
    (ROOT/'.build').mkdir(exist_ok=True)
    with open(ROOT/'.build/local-release.lock','w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        (ROOT/'.build/bin').mkdir(exist_ok=True)
        subprocess.run(['xcrun','swiftc','tools/sign.swift','-o','.build/bin/sign'],cwd=ROOT,check=True)
        tool('-m','unittest','discover','-s','tests','-q')
        published=False
        try:
            for name in args.profiles or ['v4','v2','v1']:published|=release(name,args.operation,args.publish,not args.build_on_this_mac)
        finally:
            if published:start_mirrors()  # Also when a later profile failed.
