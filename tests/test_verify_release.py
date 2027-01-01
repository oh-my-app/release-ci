import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import verify_release as verify
sys.path.pop(0)


class ReleaseVerificationTests(unittest.TestCase):
    def setUp(self):
        repo = 'example/demo'
        self.url = f'https://github.com/{repo}/actions/runs/42'
        self.meta = dict(product='demo', version_scheme='compact', version='270101.2',
                         candidate='a'*40, base='b'*40, source='b'*40, tree='c'*40,
                         default='main', branch='release/auto-42', pr=7, run_id=42,
                         stable_tag='v270101.2', beta_tag='v270101.2-beta.42', phase='preparing')
        self.active = dict(self.meta, phase='released', merged='d'*40, sha256='e'*64)
        policy = dict(product='demo', archive='binary-tar', repository=repo, version_file='VERSION')
        env = dict(GITHUB_REPOSITORY=repo, GITHUB_RUN_ID='42', GITHUB_SHA='b'*40,
                   GITHUB_WORKFLOW_REF=f'{repo}/.github/workflows/beta.yml@refs/heads/main',
                   RELEASE_POLICY=json.dumps(policy))
        owner = dict(full_name=repo)
        bot = dict(login='github-actions[bot]')
        a, b, d = 'a'*40, 'b'*40, 'd'*40
        self.pr = dict(merged=True, merge_commit_sha=d, user=bot, merged_by=bot,
                       head=dict(repo=owner, ref='release/auto-42', sha=a),
                       base=dict(repo=owner, ref='main', sha=b))
        self.checks = [dict(context=k, state='success', target_url=self.url)
                       for k in ('test', 'CodeQL security')]
        self.ref = 'git/ref/heads/release/auto-42'
        self.responses = {
            '': dict(owner, default_branch='main', node_id='repo-id'),
            'actions/runs/42': dict(path='.github/workflows/beta.yml', head_sha=b, conclusion='success'),
            'pulls/7': self.pr, self.ref: dict(object=dict(sha=a)),
            'git/commits/' + d: dict(tree=dict(sha='c'*40), parents=[dict(sha=b)]),
            'git/commits/' + a: dict(tree=dict(sha='c'*40)),
            f'commits/{a}/status': dict(statuses=self.checks),
            f'commits/{d}/status': dict(statuses=[]),
        }
        for tag, sha, beta in [('v270101.2', d, False), ('v270101.2-beta.42', a, True)]:
            self.responses['git/ref/tags/' + tag] = dict(object=dict(sha=sha, type='commit'))
            files = ['demo-270101.2.tar.gz', 'demo-270101.2.tar.gz.sha256', 'release-manifest.json']
            assets = [dict(name=n, digest='sha256:' + 'e'*64, state='uploaded') for n in files]
            self.responses['releases/tags/' + tag] = dict(tag_name=tag, draft=False, prerelease=beta, assets=assets)
        self.writes = []
        for p in (patch.dict(os.environ, env, clear=True), patch.object(verify, 'api', self.api),
                  patch.object(verify.release, 'api', self.api),
                  patch.object(verify.release, 'state', return_value=self.active),
                  patch.object(verify.release, 'get_file', return_value=json.dumps(self.meta)),
                  patch('builtins.print')):
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(verify.subprocess, 'check_output', return_value='{"data":{"updateRefs":{}}}')
        self.graphql = p.start()
        self.addCleanup(p.stop)

    def api(self, path, method='GET', data=None, missing=False):
        if method != 'GET':
            self.writes.append((path, method, data))
            return data
        return self.responses[path]

    def test_only_final_status_and_compare_and_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / 'summary'
            os.environ['GITHUB_STEP_SUMMARY'] = str(summary)
            verify.finish(self.meta, 'test', apply=True)
            for item in (self.url, self.active['sha256'], self.active['tree'], '/pull/7', 'deleted'):
                self.assertIn(item, summary.read_text())
        del os.environ['GITHUB_STEP_SUMMARY']
        [(path, method, status)] = self.writes
        self.assertEqual((path, method), ('statuses/' + 'd'*40, 'POST'))
        self.assertEqual((status['context'], status['target_url']), ('Release verification', self.url))
        body = json.loads(self.graphql.call_args.kwargs['input'])
        self.assertEqual(body['variables']['input'], dict(repositoryId='repo-id', refUpdates=[
            dict(name='refs/heads/release/auto-42', beforeOid='a'*40, afterOid='0'*40)]))
        self.responses[self.ref] = None
        self.responses['commits/' + 'd'*40 + '/status']['statuses'].append(status)
        verify.finish(self.meta, 'test', apply=True)
        self.assertEqual(len(self.writes), 1)
        self.graphql.assert_called_once()

    def test_read_only_and_explicit_backfill(self):
        verify.finish(self.meta, 'test', backfill=True)
        self.assertFalse(self.writes)
        self.graphql.assert_not_called()
        verify.finish(self.meta, 'test', apply=True, backfill=True)
        self.assertIn('Backfilled', self.writes[0][2]['description'])

    def test_no_mutation_on_incomplete_or_mismatched_evidence(self):
        stable = self.responses['releases/tags/v270101.2']
        for obj, change in [
            (self.meta, dict(branch='release-state')), (self.meta, dict(branch='release/auto-41')),
            (self.active, dict(phase='preparing')), (self.active, dict(run_id=43)),
            (self.pr, dict(merged=False)), (self.pr['head'], dict(ref='other')),
            (self.pr['head'], dict(sha='f'*40)), (self.pr['base'], dict(ref='other')),
            (self.pr['head']['repo'], dict(full_name='other/demo')), (self.pr, dict(merge_commit_sha='f'*40)),
            (self.checks[0], dict(state='failure')), (self.checks[1], dict(target_url='another-run')),
            (self.responses['git/commits/' + 'd'*40], dict(tree=dict(sha='f'*40))),
            (self.responses['git/ref/tags/v270101.2']['object'], dict(sha='a'*40)),
            (stable, dict(draft=True)), (stable['assets'][0], dict(digest=None)),
            (stable['assets'][2], dict(digest='sha256:' + 'f'*64)),
            (self.responses[self.ref]['object'], dict(sha='f'*40)),
            (os.environ, dict(GITHUB_RUN_ID='99')),
        ]:
            with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(ValueError):
                verify.finish(self.meta, 'test', apply=True)
        self.responses['actions/runs/42']['conclusion'] = 'failure'
        with self.assertRaises(ValueError):
            verify.finish(self.meta, 'test', apply=True, backfill=True)
        self.assertFalse(self.writes)
        self.graphql.assert_not_called()

    def test_concurrent_ref_change_fails_closed(self):
        self.graphql.return_value = '{"errors":[{"message":"wrong beforeOid"}]}'
        with self.assertRaisesRegex(ValueError, 'deletion failed'):
            verify.finish(self.meta, 'test', apply=True)
        self.graphql.assert_called_once()

    def test_existing_stable_recovers_interrupted_state_only_once(self):
        c = verify.release
        payload = dict(asset='demo-270101.2.tar.gz', sha256='e'*64)
        with tempfile.TemporaryDirectory() as tmp, patch.object(c, 'run') as run, \
                patch.object(c, 'verify_payload', return_value=payload), patch.object(c, 'write_state') as write:
            with patch.dict(self.active, phase='preparing'):
                c.promote(self.meta, Path(tmp))
            c.promote(self.meta, Path(tmp))
            write.assert_called_once_with(self.active)
            self.assertEqual([x.args[:3] for x in run.call_args_list], [('gh', 'release', 'download')]*2)
            self.assertFalse(self.writes)
