#!/usr/bin/env python3
"""Optional Sentry receipts. Run under the caller's existing publication lock."""
import argparse
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote

import fast_release as coordinator


CLI = '@sentry/cli@2.58.6'


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def github_commit(meta, stage):
    active = coordinator.current(meta)
    for key in ('product', 'version', 'tree', 'beta_tag', 'stable_tag', 'pr'):
        check(active[key] == meta[key], 'Mismatched release state')
    staging = stage == 'staging'
    tag = meta['beta_tag' if staging else 'stable_tag']
    expected = meta['candidate'] if staging else active.get('merged')
    if not staging:
        check(active['phase'] == 'released', 'Promotion is incomplete')
        pr = coordinator.api(f'pulls/{meta["pr"]}')
        check(pr['merged'] and pr['head']['sha'] == meta['candidate']
              and pr['merge_commit_sha'] == expected, 'Unexpected PR merge')
    ref = coordinator.api(f'git/ref/tags/{tag}')['object']
    check(ref['type'] == 'commit' and ref['sha'] == expected, 'Unexpected release tag')
    check(coordinator.api(f'git/commits/{expected}')['tree']['sha'] == meta['tree'],
          'Release tree mismatch')
    return expected


def sentry(path, data=None, allow_missing=False):
    # Never forward a bearer token to a redirect or print a response body.
    connection = HTTPSConnection('sentry.io', timeout=15)
    try:
        connection.request('GET' if data is None else 'PUT', path,
                           None if data is None else json.dumps(data),
                           {'Authorization': 'Bearer ' + os.environ['SENTRY_AUTH_TOKEN'],
                            'Content-Type': 'application/json'})
        response = connection.getresponse()
        if allow_missing and response.status == 404:
            return None
        check(response.status == 200, f'Sentry HTTP {response.status}')
        check(not re.search(r'rel="next"; results="true"', response.getheader('Link', '')),
              'Incomplete Sentry response, refusing to duplicate a deploy')
        return json.loads(response.read())
    finally:
        connection.close()


def cli(directory, *args):
    # Ignore the product checkout's npm and Sentry config. Install without secrets.
    binary = Path(directory) / 'node_modules/.bin/sentry-cli'
    env = {'PATH': os.environ['PATH'], 'HOME': directory}
    if not binary.exists():
        subprocess.run(['npm', 'install', '--prefix', directory, '--no-audit',
                        '--no-fund', CLI], cwd=directory, env=env,
                       check=True, capture_output=True, timeout=120)
    for key in ('SENTRY_AUTH_TOKEN', 'SENTRY_ORG', 'SENTRY_PROJECT'):
        env[key] = os.environ[key]
    subprocess.run([str(binary), *args], cwd=directory, env=env,
                   check=True, capture_output=True, timeout=60)


def record(stage):
    if not os.getenv('SENTRY_AUTH_TOKEN'):
        print('Sentry disabled')
        return
    meta = json.loads(os.environ['RELEASE_JSON'])
    coordinator.validate_identity(meta)
    org, project, version, repo = (os.environ[key] for key in
                                   ('SENTRY_ORG', 'SENTRY_PROJECT', 'SENTRY_RELEASE', 'GITHUB_REPOSITORY'))
    suffix = r'(?:\.0)?' if meta.get('version_scheme') == 'compact' and coordinator.sparkle(meta['product']) else ''
    check(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.+@-]*', version)
          and re.search(r'(?<![0-9.])' + re.escape(meta['version']) + suffix + r'(?![0-9.])', version),
          'Sentry release must include the product version')
    commit = github_commit(meta, stage)
    path = f'/api/0/organizations/{quote(org, safe="")}/releases/{quote(version, safe="")}/'
    with tempfile.TemporaryDirectory() as directory:
        release = sentry(path, allow_missing=True)
        if release is None:
            cli(directory, 'releases', 'new', version)
            release = sentry(path)
        check({p['slug'] for p in release['projects']} == {project}, 'Unexpected Sentry project')
        environments = {item['environment'] for item in sentry(path + 'deploys/')}
        if stage == 'staging' and ('production' in environments or
                                   coordinator.current(meta)['phase'] == 'released'):
            return  # Replaying Beta must never move production back to the candidate.

        # Associate exact GitHub identities even without a repository integration.
        # Sentry replaces the list, so keep the candidate when promoting.
        ids = list(dict.fromkeys([commit, meta['candidate']]))
        last = release.get('lastCommit') or {}
        if release.get('ref') != commit or last.get('id') != commit:
            check(not release.get('ref') or release['ref'] in ids, 'Existing release ref differs')
            check(not release.get('commitCount') or
                  all(c['id'] in ids and c['repository']['name'] == repo
                      for c in sentry(path + 'commits/')), 'Unrelated commits on release')
            sentry(path, {'ref': commit, 'refs': [{'repository': repo, 'commit': commit}],
                          'commits': [{'id': sha, 'repository': repo} for sha in ids]})
        if not release.get('dateReleased'):
            cli(directory, 'releases', 'finalize', version)
        receipt = sentry(path)
        last = receipt.get('lastCommit') or {}
        check(receipt.get('ref') == commit and last.get('id') == commit
              and last['repository']['name'] == repo and receipt.get('dateReleased'),
              'Sentry release verification failed')
        if stage not in environments:
            cli(directory, 'deploys', 'new', '--project', project, '--release', version, '--env', stage,
                '--name', f'{project}-{stage}')
            check(any(d['environment'] == stage for d in sentry(path + 'deploys/')),
                  'Sentry deploy verification failed')
        print(f'Sentry {stage} verified for {commit}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['staging', 'production'])
    args = parser.parse_args()
    try:
        record(args.stage)
    except (ValueError, KeyError, TypeError, OSError, HTTPException, subprocess.SubprocessError) as exc:
        # Captured output and API errors may include credentials or caller data.
        raise SystemExit(f'Sentry {args.stage} verification failed ({type(exc).__name__})') from None
