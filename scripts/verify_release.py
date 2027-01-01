#!/usr/bin/env python3
"""Verify a compact release under the publication lock. Read-only by default."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

import fast_release as release
from fast_release import api, require


CONTEXT = 'Release verification'


def verify(meta, test_context, backfill):
    repo = os.environ['GITHUB_REPOSITORY']
    run_id = meta['run_id']
    require(meta['version_scheme'] == 'compact' and type(run_id) is int and run_id > 0
            and type(meta['pr']) is int and meta['pr'] > 0
            and meta['branch'] == f'release/auto-{run_id}', 'Invalid candidate identity')
    release.validate_identity(meta)
    release.policy(meta['product'])
    info = api('')
    require(info['full_name'] == repo and info['default_branch'] == meta['default']
            and meta['branch'] != meta['default'], 'Unexpected repository or default branch')
    if backfill:
        run = api(f'actions/runs/{run_id}')
        require(not os.getenv('GITHUB_ACTIONS') and run['conclusion'] == 'success'
                and run['path'] == '.github/workflows/beta.yml' and run['head_sha'] == meta['base'],
                'Expected a successful original release run')
    else:
        require(os.environ['GITHUB_RUN_ID'] == str(run_id) and os.environ['GITHUB_WORKFLOW_REF'] ==
                f'{repo}/.github/workflows/beta.yml@refs/heads/{meta["default"]}'
                and os.environ['GITHUB_SHA'] == meta['base'], 'Wrong release workflow or run')
    active = release.current(meta)
    require(active['phase'] == 'released' and all(active[key] == value for key, value in meta.items()
            if key != 'phase'), 'Expected matching released state')
    merged, candidate = active['merged'], active['candidate']
    require(all(re.fullmatch('[0-9a-f]{40}', active[k]) for k in ('merged', 'candidate', 'base', 'tree', 'source'))
            and re.fullmatch('[0-9a-f]{64}', active['sha256']), 'Invalid release hashes')
    pr = api(f'pulls/{meta["pr"]}')
    require(pr['merged'] and pr['merge_commit_sha'] == merged
            and pr['user']['login'] == pr['merged_by']['login'] == 'github-actions[bot]'
            and pr['head']['repo']['full_name'] == pr['base']['repo']['full_name'] == repo
            and pr['head']['ref'] == meta['branch'] and pr['head']['sha'] == candidate
            and pr['base']['ref'] == meta['default'] and pr['base']['sha'] == meta['base'],
            'Unexpected candidate PR or merge')
    final = api(f'git/commits/{merged}')
    require([p['sha'] for p in final['parents']] == [meta['base']]
            and final['tree']['sha'] == meta['tree'] == api(f'git/commits/{candidate}')["tree"]["sha"],
            'Unexpected squash parent or tested tree')
    url = f'https://github.com/{repo}/actions/runs/{run_id}'
    require(test_context and test_context != 'CodeQL security', 'Expected a separate test context')
    checks = {s['context']: s for s in api(f'commits/{candidate}/status')['statuses']}
    for context in (test_context, 'CodeQL security'):
        require(context in checks and checks[context]['state'] == 'success'
                and checks[context]['target_url'] == url, f'Missing candidate evidence for {context}')
    release.published_assets(meta, merged, active['sha256'])
    return active, info['node_id'], url


def delete_candidate(node_id, active):
    # GitHub checks beforeOid atomically, including if the branch moved after our GET.
    update = dict(name='refs/heads/' + active['branch'], beforeOid=active['candidate'], afterOid='0'*40)
    query = '''mutation($input: UpdateRefsInput!) {
      updateRefs(input: $input) { clientMutationId }
    }'''
    body = dict(query=query, variables={'input': dict(repositoryId=node_id, refUpdates=[update])})
    result = json.loads(subprocess.check_output(['gh', 'api', 'graphql', '--input', '-'],
                                                text=True, input=json.dumps(body)))
    require(not result.get('errors') and result['data']['updateRefs'] is not None, 'Ref deletion failed')


def finish(meta, test_context, apply=False, backfill=False):
    active, node_id, url = verify(meta, test_context, backfill)
    repo = os.environ['GITHUB_REPOSITORY']
    merged, tag = active['merged'], active['stable_tag']
    ref = api('git/ref/heads/' + active['branch'], missing=True)
    require(not ref or ref['object']['sha'] == active['candidate'], 'Candidate branch moved, retaining it')
    label = 'Backfilled' if backfill else 'Verified'
    receipt = dict(context=CONTEXT, state='success', target_url=url,
                   description=f'{label} {tag} from PR #{active["pr"]}, same tree and SHA-256')
    cleanup = 'already absent' if not ref else 'eligible for deletion'
    if apply:
        statuses = api(f'commits/{merged}/status')['statuses']
        previous = next((s for s in statuses if s['context'] == CONTEXT), None)
        if not previous or any(previous[k] != v for k, v in receipt.items()):
            api(f'statuses/{merged}', 'POST', receipt)
        if ref:
            require(release.current(meta) == active, 'Release changed before cleanup')
            delete_candidate(node_id, active)
            cleanup = 'deleted'
    name = release.asset_name(active)
    root = f'https://github.com/{repo}'
    heading = label if apply else 'Read-only verification of'
    summary = f'''## {heading} [{tag}]({root}/releases/tag/{tag})

- [Candidate PR #{active['pr']}]({root}/pull/{active['pr']}) · `{active['candidate']}`
- [Run {active['run_id']}]({url}) · `{test_context}` ✓ · `CodeQL security` ✓
- [Merge]({root}/commit/{merged}) `{merged}` · tested tree `{active['tree']}`
- [Download {name}]({root}/releases/download/{tag}/{name}) · same files as `{active['beta_tag']}`
- SHA-256 `{active['sha256']}`
- `{active['branch']}` {cleanup}
'''
    print(summary)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a') as output:
            output.write(summary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--test-context', required=True)
    parser.add_argument('--apply', action='store_true', help='Record verification and remove the verified candidate ref')
    parser.add_argument('--backfill', action='store_true', help='Require an already successful run outside Actions')
    args = parser.parse_args()
    finish(json.loads(os.environ['RELEASE_JSON']), args.test_context, args.apply, args.backfill)
