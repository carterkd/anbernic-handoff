"""Fetch one checksum-pinned official executable without a package-manager step."""
from pathlib import Path
import argparse
import hashlib
import io
import os
import shutil
import urllib.request
import zipfile

VERSION='1.76.1'
URL='https://github.com/rclone/rclone/releases/download/v1.76.1/rclone-v1.76.1-linux-amd64.zip'
ZIP_SHA256='76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31'
BINARY_SHA256='61cf690cecc327eb3d9cfa0fcb2555f1a068c580ab59ae2bbd87f15ddd9c2192'
MEMBER='rclone-v1.76.1-linux-amd64/rclone'

def digest(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()

def prepare(destination,opener=urllib.request.urlopen):
    destination=Path(destination)
    if destination.is_symlink():raise ValueError('Expected a regular executable')
    if destination.is_file() and digest(destination)==BINARY_SHA256:
        destination.chmod(0o755)
        return 'verified-cache'
    request=urllib.request.Request(URL,headers={'User-Agent':'Anbernic-Save-Handoff/1.0'})
    with opener(request,timeout=30) as response:
        raw=response.read(40*1024*1024+1)
    if len(raw)>40*1024*1024 or hashlib.sha256(raw).hexdigest()!=ZIP_SHA256:
        raise ValueError('Official dependency archive checksum differs')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        info=archive.getinfo(MEMBER)
        if info.file_size>100*1024*1024:raise ValueError('Oversized executable')
        destination.parent.mkdir(parents=True,exist_ok=True)
        pending=destination.with_name(destination.name+'.pending')
        try:
            with archive.open(info) as source,pending.open('wb') as target:
                shutil.copyfileobj(source,target);target.flush();os.fsync(target.fileno())
            if digest(pending)!=BINARY_SHA256:raise ValueError('Executable checksum differs')
            pending.chmod(0o755);pending.replace(destination)
        finally:
            pending.unlink(missing_ok=True)
    return 'verified-download'

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('destination',type=Path)
    print(prepare(parser.parse_args().destination))
