"""The Linux signer must accept and reject exactly what the App's fixtures say."""
import base64,json,os,shutil,subprocess,sys,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
SIGNER=ROOT/'tools/sign_openssl.py'
SWIFT=ROOT/'.build/bin/sign'

def find_openssl():
    """macOS ships LibreSSL, which cannot do this; use OpenSSL 3 or later when there is one."""
    for path in [shutil.which('openssl'),*map(str,sorted(Path('/opt/homebrew/opt').glob('openssl@3*/bin/openssl')))]:
        if path and subprocess.run([path,'version'],capture_output=True,text=True).stdout.startswith(('OpenSSL 3','OpenSSL 4')):return path

OPENSSL=find_openssl()

@unittest.skipUnless(OPENSSL,'needs OpenSSL 3')
class OpenSSLSignerTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup);self.root=Path(self.temporary.name)
        self.key,self.public=self.root/'key',self.root/'key.pub'
        self.assertEqual(self.run_signer('generate',self.key,self.public).returncode,0)
        self.payload=self.root/'payload.json';self.payload.write_bytes('{"词":1}'.encode())

    def run_signer(self,*args,signer=(sys.executable,str(SIGNER)),**env):
        return subprocess.run([*signer,*map(str,args)],capture_output=True,text=True,env=dict(os.environ,RERIME_OPENSSL=OPENSSL,**env))

    def sign(self,output,key=None,domain='rerime.precompiled.channel.v1',**settings):
        return self.run_signer('sign',key or self.key,'test-key',domain,self.payload,output,**settings)

    def test_shared_fixtures_have_the_same_signature_result(self):
        checked=0
        for folder,domain in (('fixtures','rerime.precompiled.package.v1'),('channel-fixtures','rerime.precompiled.channel.v1')):
            folder=ROOT/'contract'/folder;index=json.loads((folder/'cases.json').read_text())
            key=folder/index.get('public_key_file','public-key.txt')
            for case in index['cases']:
                result=self.run_signer('verify',key,index['key_id'],domain,folder/case['file'])
                with self.subTest(case=case['file']):
                    if case['accepted']:self.assertEqual(result.returncode,0,result.stderr)
                    if SWIFT.is_file() and sys.platform=='darwin':
                        swift=self.run_signer('verify',key,index['key_id'],domain,folder/case['file'],signer=(str(SWIFT),))
                        self.assertEqual(result.returncode==0,swift.returncode==0)
                    checked+=1
        self.assertGreater(checked,2)

    def test_round_trip_key_from_file_or_environment(self):
        environment=dict(RERIME_SIGNING_KEY=self.key.read_text())
        for name,key,settings in (('file',None,{}),('environment','environment',environment)):
            output=self.root/(name+'.json')
            self.assertEqual(self.sign(output,key,**settings).returncode,0)
            verify=lambda domain,identity='test-key':self.run_signer('verify',self.public,identity,domain,output).returncode
            self.assertEqual(verify('rerime.precompiled.channel.v1'),0)
            self.assertNotEqual(verify('rerime.precompiled.package.v1'),0)  # A signature is bound to its domain.
            self.assertNotEqual(verify('rerime.precompiled.channel.v1','other-key'),0)
            envelope=json.loads(output.read_text())
            self.assertEqual(base64.b64decode(envelope['payload_base64']),self.payload.read_bytes())
            envelope['payload_base64']=base64.b64encode(b'{"changed":1}').decode();output.write_text(json.dumps(envelope))
            self.assertNotEqual(verify('rerime.precompiled.channel.v1'),0)
        derived=self.root/'derived.pub'
        self.assertEqual(self.run_signer('public','environment',derived,**environment).returncode,0)
        self.assertEqual(derived.read_bytes(),self.public.read_bytes())

    @unittest.skipUnless(sys.platform=='darwin' and SWIFT.is_file(),'needs the compiled CryptoKit signer')
    def test_cryptokit_accepts_openssl_signatures_and_derives_the_same_key(self):
        output,derived=self.root/'signed.json',self.root/'derived.pub'
        self.assertEqual(self.sign(output).returncode,0)
        swift=(str(SWIFT),)
        self.assertEqual(self.run_signer('verify',self.public,'test-key','rerime.precompiled.channel.v1',output,signer=swift).returncode,0)
        self.assertEqual(self.run_signer('public',self.key,derived,signer=swift).returncode,0)
        self.assertEqual(derived.read_bytes(),self.public.read_bytes())
        other=self.root/'swift.json'
        self.assertEqual(self.run_signer('sign',self.key,'test-key','rerime.precompiled.channel.v1',self.payload,other,signer=swift).returncode,0)
        self.assertEqual(self.run_signer('verify',self.public,'test-key','rerime.precompiled.channel.v1',other).returncode,0)
        ours,theirs=json.loads(output.read_text()),json.loads(other.read_text())
        self.assertEqual(output.read_text().replace(ours['signature_base64'],''),other.read_text().replace(theirs['signature_base64'],''))

    def test_unsafe_inputs_are_refused_and_the_key_is_never_shown(self):
        output=self.root/'refused.json';secret=self.key.read_text()
        self.key.chmod(0o644);results=[self.sign(output)];self.key.chmod(0o600)
        link=self.root/'link';link.symlink_to(self.key);results.append(self.sign(output,link))
        results.append(self.sign(output,domain='other'))
        results.append(self.sign(output,'environment',RERIME_SIGNING_KEY=secret[:-8]))
        self.payload.write_bytes(b'x'*65537);results.append(self.sign(output))
        for result in results:
            self.assertNotEqual(result.returncode,0);self.assertNotIn(secret,result.stdout+result.stderr)
        self.assertFalse(output.exists())
        self.payload.write_bytes(b'{}');self.assertEqual(self.sign(output).returncode,0)
        self.assertNotEqual(self.sign(output).returncode,0)  # An existing envelope is never replaced.

if __name__=='__main__':unittest.main()
