#!/usr/bin/env python3
"""The commands of `sign.swift` for Linux, where CryptoKit does not exist.

The check and publish jobs install this file as `.build/bin/sign`. Same arguments, same
limits and the same envelope bytes around the signature; OpenSSL 3 does the Ed25519 work.
The key comes from an owner-only file or the publish environment, reaches OpenSSL through a
pipe, and is never printed, written to disk or passed as an argument.
"""
import base64,json,os,stat,subprocess,sys,tempfile
from pathlib import Path

PRIVATE_DER=bytes.fromhex('302e020100300506032b657004220420')  # PKCS #8 header for a 32-byte Ed25519 seed.
PUBLIC_DER=bytes.fromhex('302a300506032b6570032100')  # SubjectPublicKeyInfo header for a raw Ed25519 key.
DOMAINS={'rerime.precompiled.package.v1':262144,'rerime.precompiled.channel.v1':65536}

class SignError(Exception):pass

def openssl(*args,data=None):
    env={name:value for name,value in os.environ.items() if name!='RERIME_SIGNING_KEY'}
    result=subprocess.run([os.environ.get('RERIME_OPENSSL','openssl'),*map(str,args)],input=data,env=env,capture_output=True)
    return result.stdout if result.returncode==0 else None

def read(path,maximum):
    info=os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size>maximum:raise SignError('size')
    return Path(path).read_bytes()

def decode(text,size):
    try:value=base64.b64decode(text,validate=True)
    except ValueError:raise SignError('key') from None
    if len(value)!=size:raise SignError('key')
    return value

def private_key(source):
    if source=='environment':
        encoded=os.environ.get('RERIME_SIGNING_KEY')
        if encoded is None:raise SignError('key')
    else:
        if os.lstat(source).st_mode&0o077:raise SignError('key')
        encoded=read(source,256).decode().strip()
    return PRIVATE_DER+decode(encoded,32)

def public_key(key):
    value=openssl('pkey','-in','/dev/stdin','-inform','DER','-pubout','-outform','DER',data=key)
    if not value or len(value)!=44 or not value.startswith(PUBLIC_DER):raise SignError('key')
    return value[len(PUBLIC_DER):]

def valid(raw,signature,message):
    with tempfile.TemporaryDirectory(prefix='rerime-verify-') as temporary:
        root=Path(temporary)
        for name,value in dict(key=PUBLIC_DER+raw,signature=signature,message=message).items():(root/name).write_bytes(value)
        return openssl('pkeyutl','-verify','-pubin','-keyform','DER','-inkey',root/'key','-rawin',
                       '-in',root/'message','-sigfile',root/'signature') is not None

def signed(key,message):
    with tempfile.TemporaryDirectory(prefix='rerime-sign-') as temporary:
        path=Path(temporary)/'message';path.write_bytes(message)  # Public payload; OpenSSL needs a sized file.
        signature=openssl('pkeyutl','-sign','-keyform','DER','-inkey','/dev/stdin','-rawin','-in',path,data=key)
    if not signature or len(signature)!=64 or not valid(public_key(key),signature,message):raise SignError('signature')
    return signature

def create(path,data,mode=0o644):
    descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    with os.fdopen(descriptor,'wb') as stream:stream.write(data)

def main(arguments):
    command,*rest=arguments or ['']
    if command=='generate' and len(rest)==2:
        seed=os.urandom(32);public=public_key(PRIVATE_DER+seed)
        create(rest[0],base64.b64encode(seed),0o600);create(rest[1],base64.b64encode(public))
    elif command=='public' and len(rest)==2:
        Path(rest[1]).write_bytes(base64.b64encode(public_key(private_key(rest[0]))))
    elif command=='sign' and len(rest)==5:
        source,key_id,domain,payload_path,output=rest
        if domain not in DOMAINS:raise SignError('domain')
        payload=read(payload_path,DOMAINS[domain])
        signature=signed(private_key(source),(domain+'\n').encode()+payload)
        envelope=dict(key_id=key_id,payload_base64=base64.b64encode(payload).decode(),signature_base64=base64.b64encode(signature).decode())
        create(output,json.dumps(envelope,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode())
    elif command=='verify' and len(rest)==4:
        key_file,key_id,domain,envelope_path=rest
        raw=decode(read(key_file,256).decode().strip(),32)
        envelope=json.loads(read(envelope_path,524288))
        try:payload,signature=(base64.b64decode(envelope[name],validate=True) for name in ('payload_base64','signature_base64'))
        except (KeyError,TypeError,ValueError):raise SignError('signature') from None
        if envelope.get('key_id')!=key_id or len(signature)!=64 or not valid(raw,signature,(domain+'\n').encode()+payload):raise SignError('signature')
        print('PASS Ed25519 envelope')
    else:raise SignError('arguments')

if __name__=='__main__':
    try:main(sys.argv[1:])
    except (SignError,OSError,ValueError) as error:
        print('Signing operation failed:',error if isinstance(error,SignError) else type(error).__name__,file=sys.stderr)
        raise SystemExit(1) from None
