#!/usr/bin/env python3
"""After a trial build: is every dictionary file identical to the published release?

A trial rebuilds the upstream revision that is already published, so only the build receipt,
which names the commit, may differ. A later recipe or tool change also makes files differ;
then the listed names say which.
"""
import argparse,json,os,sys
from pathlib import Path

def differences(built,published):
    ignored={'build-receipt.json'}
    one,two=({item['path']:(item['size'],item['sha256']) for item in manifest['files'] if item['path'] not in ignored}
             for manifest in (built,published))
    return len(one),sorted(path for path in set(one)|set(two) if one.get(path)!=two.get(path))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--plan',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();published=json.loads(args.plan.read_text())['previous']['manifest']
    count,different=differences(json.loads((args.output/'manifest-payload.json').read_text()),published)
    text=(f'{len(different)} of {count} files differ from {published["release_id"]}: '+', '.join(different) if different else
          f'All {count} dictionary files are identical to {published["release_id"]}.')
    print(text)
    if summary:=os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(summary,'a') as stream:stream.write(text+'\n')
    sys.exit(bool(different))
