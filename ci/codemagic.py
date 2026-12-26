#!/usr/bin/env python3
"""Run the native build on a Codemagic Mac and fetch its unsigned files.

The build job of `.github/workflows/dictionary.yml` calls this on Linux. Codemagic only
gets the public check plan. Its result is untrusted input: `tools/promote.py` validates every
file before the signing key is used. Nothing here prints the token or a response body.
"""
import argparse,base64,gzip,json,os,re,signal,stat,sys,time,urllib.error,urllib.parse,urllib.request,zipfile,zlib
from pathlib import Path

API='https://codemagic.io/api/v3/'
WORKFLOW='dictionary'  # The key under `workflows:` in codemagic.yaml.
ARTIFACT='dictionary-output.zip'  # Codemagic lists a .zip under its own name; a .tar would vanish into its bundle.
RUNNING={'initializing','queued','waiting','preparing','fetching','testing','building','publishing','finishing'}
ENDED={'finished','failed','canceled','timeout','skipped'}
MAX_ARTIFACT=768*1024*1024
MAX_FILES=128
IDENTIFIER=re.compile('[0-9a-f-]{24,36}')

class CodemagicError(Exception):
    def __init__(self,reason,status=0):
        super().__init__(reason);self.status=status

class HTTPSOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if urllib.parse.urlsplit(newurl).scheme!='https':raise CodemagicError('redirect')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def open_url(url,token=None,method='GET',data=None,content_type='application/json',timeout=60):
    parsed=urllib.parse.urlsplit(url)
    if parsed.scheme!='https' or parsed.username or parsed.password:raise CodemagicError('url')
    request=urllib.request.Request(url,data=data,method=method,headers={'User-Agent':'rerime-public-dictionaries/1'})
    if data is not None:request.add_header('Content-Type',content_type)
    # Unredirected, so a download host behind a redirect never sees the token.
    if token and parsed.hostname in ('codemagic.io','api.codemagic.io'):request.add_unredirected_header('x-auth-token',token)
    try:return urllib.request.build_opener(HTTPSOnly()).open(request,timeout=timeout)
    except urllib.error.HTTPError as error:raise CodemagicError('request-refused',error.code) from None
    except (urllib.error.URLError,TimeoutError,OSError):raise CodemagicError('network') from None

def call(token,path,method='GET',body=None,raw=None,content_type='application/json'):
    data=raw if raw is not None else json.dumps(body).encode() if body is not None else None
    try:
        with open_url(API+path,token,method,data,content_type) as response:
            value=response.read(4*1024*1024+1)
    except (TimeoutError,OSError):raise CodemagicError('network') from None
    if len(value)>4*1024*1024:raise CodemagicError('response-size')
    return json.loads(value) if value else None

def encode_plan(plan):
    """The build machine needs the source identities, not the previous release."""
    fields=('format_version','mode','operation','profile','upstream_revision','package_revision','minimum_app_build',
            'tool_commit','tool_digest','source_files')
    raw=json.dumps({name:plan[name] for name in fields},sort_keys=True,separators=(',',':')).encode()
    return base64.b64encode(gzip.compress(raw,mtime=0)).decode()

def start(token,app,branch,plan):
    body=dict(workflow_id=WORKFLOW,branch=branch,environment=dict(variables=dict(
        RERIME_TOOL_COMMIT=plan['tool_commit'],RERIME_PLAN=encode_plan(plan))))
    # Never repeated: a lost answer could mean that the build did start.
    build=call(token,f'apps/{app}/builds','POST',body)['data']['id']
    if not IDENTIFIER.fullmatch(build):raise CodemagicError('build-id')
    return build

def wait(token,build,seconds,clock=time.monotonic,sleep=time.sleep,interval=20):
    began=clock();status=None;errors=0
    while clock()-began<seconds:
        try:
            value=call(token,f'builds/{build}')['data'];errors=0
            if value['status']!=status:
                status=value['status'];print(json.dumps(dict(stage='codemagic',status=status,seconds=round(clock()-began))),flush=True)
            if status in ENDED:return value
            if status not in RUNNING:raise CodemagicError('unknown-status')
        except CodemagicError as error:
            # A new build answers 404 for a moment; brief outages must not lose a running build.
            errors+=1
            if error.status in (401,403) or str(error)=='unknown-status' or errors>=15:raise
        sleep(interval)
    raise CodemagicError('build-deadline')

def download(token,build,destination):
    items=[item for item in build['artifacts'] if item['name']==ARTIFACT]
    if len(items)!=1:raise CodemagicError('artifact-missing')
    if not 0<items[0]['size_in_bytes']<=MAX_ARTIFACT:raise CodemagicError('artifact-size')
    count=0
    with open_url(items[0]['short_lived_download_url'],token,timeout=300) as source,open(destination,'xb') as output:
        while chunk:=source.read(1024*1024):
            count+=len(chunk)
            if count>MAX_ARTIFACT:raise CodemagicError('artifact-size')
            output.write(chunk)
    if count!=items[0]['size_in_bytes']:raise CodemagicError('artifact-truncated')

def unpack(archive,output):
    """Plain files in one flat directory; anything else is refused."""
    output.mkdir(parents=True,exist_ok=False);seen=set();total=0
    try:
        with zipfile.ZipFile(archive) as source:
            for item in source.infolist():
                total+=item.file_size;kind=stat.S_IFMT(item.external_attr>>16)
                if kind not in (0,stat.S_IFREG) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]{0,127}',item.filename) or item.filename.lower() in seen:
                    raise CodemagicError('artifact-entry')
                seen.add(item.filename.lower())
                if len(seen)>MAX_FILES or total>MAX_ARTIFACT:raise CodemagicError('artifact-bounds')
                # Never yields more than file_size, and checks the CRC at the end.
                with source.open(item) as content,open(output/item.filename,'xb') as target:
                    while chunk:=content.read(1024*1024):target.write(chunk)
    except (zipfile.BadZipFile,zlib.error,EOFError,NotImplementedError,RuntimeError):raise CodemagicError('artifact-format') from None
    if not seen:raise CodemagicError('artifact-empty')

def build(token,app,branch,plan,output,seconds):
    if plan.get('mode')!='build':raise CodemagicError('plan-mode')
    if not IDENTIFIER.fullmatch(app):raise CodemagicError('app-id')
    identity=start(token,app,branch,plan)
    print(json.dumps(dict(stage='codemagic-started',build=identity,url=f'https://codemagic.io/app/{app}/build/{identity}')),flush=True)
    try:value=wait(token,identity,seconds)
    except BaseException:
        # Also when the job is cancelled: an abandoned build would use up free minutes.
        try:call(token,f'builds/{identity}/cancel','POST')
        except CodemagicError:pass
        raise
    if value['status']!='finished':raise CodemagicError('build-'+value['status'])
    archive=output.with_suffix('.zip');download(token,value,archive);unpack(archive,output);archive.unlink()
    print(json.dumps(dict(stage='codemagic-downloaded',files=len(list(output.iterdir())))),flush=True)

def stop(*_):raise CodemagicError('cancelled')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--plan',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--branch',default='main');parser.add_argument('--minutes',type=int,default=150)
    args=parser.parse_args()
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    token=os.environ.get('CODEMAGIC_TOKEN','').strip();app=os.environ.get('CODEMAGIC_APP_ID','').strip()
    if not token or not app:sys.exit('Codemagic is not set up; run ops/setup-remote-builds.py')
    try:build(token,app,args.branch,json.loads(args.plan.read_text()),args.output.resolve(),args.minutes*60)
    except CodemagicError as error:sys.exit(f'Codemagic build failed: {error}'+(f' (HTTP {error.status})' if error.status else ''))
