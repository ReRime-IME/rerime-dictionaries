#!/usr/bin/env python3
"""One-time setup of remote dictionary builds. Safe to run again.

It asks for a Codemagic API token (typed hidden, stored only as a GitHub secret), then:
  1. adds this public repository to the personal Codemagic account, if it is not there;
  2. creates the main-only GitHub environment `dictionary-build` with the token and app ID;
  3. starts a trial build, which publishes nothing, and compares it with the published files;
  4. installs the monthly scheduler on the server and turns its timer on.
Nothing is compiled on this computer. The server address is asked for and not saved.
Run it after the change is on main; it uses main's files, not the local ones.
"""
import argparse,getpass,json,re,subprocess,sys,tempfile,time,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'ci'))
from codemagic import CodemagicError,WORKFLOW,call

REPO='ReRime-IME/rerime-dictionaries'
URL=f'https://github.com/{REPO}.git'
ENVIRONMENT='dictionary-build'
TRIAL_PROFILE='wanxiang-ios-arm64-rime1161-v4'  # Contains the schemas of the other two.

class SetupError(Exception):pass

def run(*args,data=None,binary=False):
    result=subprocess.run(args,cwd=ROOT,input=data,capture_output=True,text=not binary)
    if result.returncode:
        error=result.stderr if isinstance(result.stderr,str) else result.stderr.decode(errors='replace')
        raise SetupError(f'{" ".join(args[:3])} failed: {error.strip()[:400]}')
    return result.stdout

def gh(path,method='GET',body=None):
    args=['gh','api','-X',method,f'repos/{REPO}/{path}'.rstrip('/')]
    if body is not None:args+=['--input','-']
    text=run(*args,data=json.dumps(body) if body is not None else None)
    return json.loads(text) if text.strip() else None

def main_commit():
    run('git','fetch','--quiet',URL,'main')
    commit=run('git','rev-parse','FETCH_HEAD').strip()
    try:run('git','cat-file','-e',f'{commit}:codemagic.yaml')
    except SetupError:raise SetupError('main has no codemagic.yaml yet; merge the pull request first') from None
    return commit

def same_repository(url):
    return re.sub(r'\.git$','',re.sub(r'^(https://|ssh://git@|git@)','',url.lower()).replace(':','/')).rstrip('/')==f'github.com/{REPO}'.lower()

def codemagic_app(token):
    teams=[team for team in call(token,'user/teams?page_size=100')['data'] if team['personal']]
    if len(teams)!=1:raise SetupError('no personal Codemagic account found for this token')
    for item in call(token,'user/apps?page_size=100')['data']:
        app=call(token,f'apps/{item["id"]}')['data']
        # The free minutes belong to the personal account only.
        if same_repository(app['repository']['url']) and app['team_id']==teams[0]['id'] and not app['archived']:return app['id']
    app=call(token,f'teams/{teams[0]["id"]}/apps','POST',dict(project_type='other',provider='generic',repository_url=URL))
    print('Added the repository to Codemagic.')
    return app['data']['id']

def check_configuration(token,app,text):
    result=call(token,f'apps/{app}/codemagic-yaml/validate','POST',raw=text,content_type='application/yaml')['data']
    if not result['valid'] or WORKFLOW not in [item['id'] for item in result['workflows']]:
        raise SetupError('Codemagic refuses codemagic.yaml: '+'; '.join(item['message'] for item in result['errors'])[:600])

def store(token,app):
    gh(f'environments/{ENVIRONMENT}','PUT',dict(deployment_branch_policy=dict(protected_branches=False,custom_branch_policies=True)))
    names=[item['name'] for item in gh(f'environments/{ENVIRONMENT}/deployment-branch-policies')['branch_policies']]
    if 'main' not in names:gh(f'environments/{ENVIRONMENT}/deployment-branch-policies','POST',dict(name='main'))
    if set(names)-{'main'}:raise SetupError(f'environment {ENVIRONMENT} also admits other branches: {sorted(set(names)-{"main"})}')
    # The token goes through a pipe, so it is in no argument list or shell history.
    run('gh','secret','set','CODEMAGIC_TOKEN','--env',ENVIRONMENT,'--repo',REPO,data=token)
    run('gh','variable','set','CODEMAGIC_APP_ID','--env',ENVIRONMENT,'--repo',REPO,'--body',app)

def require_stored():
    try:
        secrets=[item['name'] for item in gh(f'environments/{ENVIRONMENT}/secrets')['secrets']]
        variables=[item['name'] for item in gh(f'environments/{ENVIRONMENT}/variables')['variables']]
    except SetupError:secrets=variables=[]
    if 'CODEMAGIC_TOKEN' not in secrets or 'CODEMAGIC_APP_ID' not in variables:
        raise SetupError('GitHub holds no token yet; run this without --keep-token')

def trial(minutes=175):
    if any(gh(f'actions/workflows/dictionary.yml/runs?status={status}')['total_count'] for status in ('in_progress','queued')):
        raise SetupError('another dictionary run is active; run this again when it has finished')
    request=uuid.uuid4().hex
    gh('actions/workflows/dictionary.yml/dispatches','POST',dict(ref='main',inputs=dict(operation='trial',request_id=request,profile=TRIAL_PROFILE)))
    print('Trial build started. It publishes nothing. Waiting for it to finish...',flush=True)
    began=time.monotonic();seen=None
    while time.monotonic()-began<minutes*60:
        time.sleep(20)
        try:runs=[item for item in gh('actions/workflows/dictionary.yml/runs?event=workflow_dispatch&per_page=20')['workflow_runs'] if request in item['display_title']]
        except SetupError:continue  # A brief network problem; the run goes on.
        if not runs:continue
        if seen is None:print(runs[0]['html_url'],flush=True)
        if runs[0]['status']!=seen:
            seen=runs[0]['status'];print(f'  {round((time.monotonic()-began)/60)} min: {seen}',flush=True)
        if seen=='completed':
            if runs[0]['conclusion']!='success':
                raise SetupError(f'the trial ended as {runs[0]["conclusion"]}. The server was not changed. See {runs[0]["html_url"]}')
            print('Trial passed: the dictionary files are identical to the published ones.')
            return
    raise SetupError('the trial did not finish in time; the server was not changed')

def scheduler(host,commit):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*',host):raise SetupError('unexpected server name')
    archive=run('git','archive','--format=tar',commit,'ops',binary=True)
    staging=run('ssh',host,'umask 077; d=$(mktemp -d) && tar -x -C "$d" && printf %s "$d"',data=archive,binary=True).decode().strip()
    if not re.fullmatch(r'/[A-Za-z0-9/._-]+',staging):raise SetupError('unexpected staging directory')
    # -t lets sudo ask for its password in this terminal.
    result=subprocess.run(['ssh','-t',host,f'if [ "$(id -u)" = 0 ]; then bash {staging}/ops/activate.sh {commit}; else sudo bash {staging}/ops/activate.sh {commit}; fi; s=$?; rm -rf -- {staging}; exit $s'])
    if result.returncode:raise SetupError('the server step failed; its message is above')

def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--server',help='SSH name or user@host of the scheduler; asked for when absent')
    parser.add_argument('--keep-token',action='store_true',help='use the token that GitHub already holds; steps 1 and 2 are left out')
    parser.add_argument('--skip-trial',action='store_true',help='when an earlier trial has already passed')
    parser.add_argument('--skip-server',action='store_true')
    args=parser.parse_args()
    run('gh','auth','status','--hostname','github.com')
    if not gh('')['permissions']['admin']:raise SetupError(f'the signed-in GitHub account does not administer {REPO}')
    commit=main_commit()
    server=None if args.skip_server else args.server or input('SSH name of the server (as in "ssh NAME"): ').strip()
    if not args.skip_server and not server:raise SetupError('no server given; use --skip-server to leave it out')
    if args.keep_token:require_stored()
    else:
        token=getpass.getpass('Codemagic API token (hidden): ').strip()
        if not re.fullmatch(r'[\x21-\x7e]{16,512}',token):raise SetupError('that does not look like a token')
        app=codemagic_app(token)
        check_configuration(token,app,run('git','show',f'{commit}:codemagic.yaml',binary=True))
        store(token,app);print('GitHub now holds the token and the app ID.')
    if not args.skip_trial:trial()
    if server:scheduler(server,commit)
    print('Done. Dictionaries are built remotely, once a month.' if server else 'Done, except for the server.')

if __name__=='__main__':
    try:main()
    except CodemagicError as error:
        sys.exit('Codemagic did not accept the token.' if error.status==401 else f'Codemagic request failed: {error} (HTTP {error.status})')
    except SetupError as error:sys.exit(f'Stopped: {error}')
    except (KeyboardInterrupt,EOFError):sys.exit('\nStopped.')
