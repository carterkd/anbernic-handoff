#!/usr/bin/env python3
"""Commit only the sealed public site to its own Pages branch."""
from pathlib import Path
import base64
import os
import re
import shutil
import subprocess
import sys
from public_site_files import ALLOWED_PUBLIC_FILES


def copy_public_site(dist,checkout):
    files=list(dist.iterdir())
    for path in files:
        if path.name not in ALLOWED_PUBLIC_FILES or not path.is_file() or path.is_symlink():
            raise ValueError('Unexpected public site member')
    for path in checkout.iterdir():
        if path.name!='.git':
            if path.is_dir():shutil.rmtree(path)
            else:path.unlink()
    for path in files:shutil.copyfile(path,checkout/path.name)


def publish(dist,checkout):
    repo=os.environ['GITHUB_REPOSITORY']
    assert repo=='carterkd/anbernic-handoff'
    env=dict(os.environ)
    token=env.pop('GH_TOKEN')
    env.update(GIT_CONFIG_COUNT='1',GIT_CONFIG_KEY_0='http.https://github.com/.extraheader',
               GIT_CONFIG_VALUE_0='AUTHORIZATION: basic '+base64.b64encode(('x-access-token:'+token).encode()).decode())
    def git(*args):
        return subprocess.run(['git',*args],env=env,capture_output=True,text=True,check=True)
    exists=subprocess.run(['git','ls-remote','--exit-code','https://github.com/'+repo+'.git','refs/heads/gh-pages'],capture_output=True).returncode==0
    if exists:git('clone','--quiet','--single-branch','--branch','gh-pages','https://github.com/'+repo+'.git',str(checkout))
    else:
        checkout.mkdir(parents=True)
        git('-C',str(checkout),'init','--quiet','-b','gh-pages')
        git('-C',str(checkout),'remote','add','origin','https://github.com/'+repo+'.git')
    copy_public_site(dist,checkout)
    git('-C',str(checkout),'config','user.name','Anbernic Cloud Handoff')
    git('-C',str(checkout),'config','user.email','anbernic-cloud@users.noreply.github.com')
    git('-C',str(checkout),'add','--all')
    git('-C',str(checkout),'commit','--quiet','-m','Publish verified encrypted save handoff')
    git('-C',str(checkout),'push','--quiet','origin','HEAD:refs/heads/gh-pages')
    print('Published sealed site files only.')


if __name__=='__main__':publish(Path(sys.argv[1]),Path(sys.argv[2]))
