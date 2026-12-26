#!/usr/bin/env python3
"""The part of the build that runs on the Codemagic Mac. `codemagic.yaml` starts it.

Decodes the public check plan, boots one qualified Simulator, runs the same producer and
consumer tests as every other path, and packs the unsigned result for the GitHub job.
"""
import base64,gzip,importlib.util,io,json,os,subprocess,sys,tempfile,zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
MAX_PLAN=4*1024*1024

def decode_plan(text):
    with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(text,validate=True))) as stream:raw=stream.read(MAX_PLAN+1)
    if len(raw)>MAX_PLAN:raise ValueError('plan-size')
    plan=json.loads(raw)
    if plan.get('mode')!='build':raise ValueError('plan-mode')
    return plan

def simulator():
    spec=importlib.util.spec_from_file_location('ci_simulator',ROOT/'scripts/ci-simulator.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    device=module.select(json.loads(subprocess.check_output(['xcrun','simctl','list','devices','available','--json'])))
    if device['state']=='Shutdown':subprocess.run(['xcrun','simctl','boot',device['udid']],check=True)
    subprocess.run(['xcrun','simctl','bootstatus',device['udid'],'-b'],check=True,stdout=subprocess.DEVNULL,timeout=900)
    return device['udid']

def pack(output,archive):
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as target:
        for path in sorted(output.iterdir()):
            if path.is_symlink() or not path.is_file():raise ValueError('output-file')
            target.write(path,arcname=path.name)

def main():
    # Only a disposable Codemagic machine: this must never start on someone's own Mac.
    if os.environ.get('CI')!='true' or not os.environ.get('CM_BUILD_ID') or sys.platform!='darwin':raise ValueError('codemagic-only')
    plan=decode_plan(os.environ['RERIME_PLAN'])
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()!=plan['tool_commit']:raise ValueError('tool-commit')
    work=Path(tempfile.mkdtemp(prefix='rerime-build-'));output=work/'output'
    (work/'check.json').write_text(json.dumps(plan))
    os.environ.update(RERIME_SIMULATOR_UDID=simulator(),RERIME_BUILD_WORK=str(work/'work'),RERIME_BUILD_OUTPUT=str(output),
        RERIME_CHECK_PLAN=str(work/'check.json'),RERIME_PROFILE=plan['profile'],RERIME_UPSTREAM_REVISION=plan['upstream_revision'],
        RERIME_PACKAGE_REVISION=str(plan['package_revision']),RERIME_APP_BUILD=str(plan['minimum_app_build']),
        ImageVersion='codemagic-'+os.environ.get('CM_BUILD_ID','')[:24])
    from ci_build import produce
    produce();pack(output,ROOT/'dictionary-output.zip')

if __name__=='__main__':main()
