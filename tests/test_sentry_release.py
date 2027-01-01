import os
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import sentry_release as s
sys.path.pop(0)


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.meta = dict(product='omcli', version='2099.01.01.1', candidate='a'*40,
                         tree='b'*40, pr=5, run_id=41, phase='preparing',
                         beta_tag='v2099.01.01.1-beta.41', stable_tag='v2099.01.01.1')
        self.active = self.meta.copy()
        self.repo = 'example/product'
        self.env = dict(SENTRY_ORG='example', SENTRY_PROJECT='product', SENTRY_AUTH_TOKEN='fixture',
                        SENTRY_RELEASE='product@2099.01.01.1', GITHUB_REPOSITORY=self.repo,
                        RELEASE_JSON=json.dumps(self.meta))
        self.release = None
        self.deploys = []
        self.writes = []
        for p in (patch.dict(os.environ, self.env, clear=True),
                  patch.object(s.coordinator, 'state', return_value=self.active),
                  patch.object(s.coordinator, 'api', side_effect=self.github),
                  patch.object(s, 'sentry', side_effect=self.api),
                  patch.object(s, 'cli', side_effect=self.cli)):
            p.start()
            self.addCleanup(p.stop)

    def github(self, path):
        if path == 'pulls/5':
            return dict(merged=True, merge_commit_sha='c'*40, head=dict(sha='a'*40))
        if path.startswith('git/ref/tags/'):
            return {'object': dict(type='commit', sha=('a' if '-beta.' in path else 'c')*40)}
        if path.startswith('git/commits/'):
            return {'tree': dict(sha='b'*40)}
        self.fail('Unexpected GitHub request')

    def api(self, path, data=None, allow_missing=False):
        if path.endswith('/deploys/'):
            return self.deploys
        if path.endswith('/commits/'):
            return self.release['commits']
        if data:
            self.assertEqual(data['refs'], [dict(repository=self.repo, commit=data['ref'])])
            self.writes.append(data)
            self.release.update(ref=data['ref'], commitCount=len(data['commits']),
                                commits=[dict(id=c['id'], repository=dict(name=c['repository']))
                                         for c in data['commits']])
            self.release['lastCommit'] = self.release['commits'][0]
        return self.release

    def cli(self, directory, *args):
        self.writes.append(args)
        if args[:2] == ('releases', 'new'):
            self.release = dict(projects=[dict(slug='product')])
        elif args[:2] == ('releases', 'finalize'):
            self.release['dateReleased'] = 'now'
        elif args[:2] == ('deploys', 'new'):
            self.deploys.append(dict(environment=args[args.index('--env')+1]))
        else:
            self.fail('Unexpected CLI invocation')

    def test_two_stages_retries_and_late_beta(self):
        s.record('staging')
        self.assertEqual(self.release['ref'], 'a'*40)
        self.writes.clear()
        s.record('staging')
        self.assertFalse(self.writes)
        self.active.update(phase='released', merged='c'*40)
        s.record('production')
        self.assertEqual(self.release['ref'], 'c'*40)
        self.assertEqual([c['id'] for c in self.release['commits']], ['c'*40, 'a'*40])
        self.writes.clear()
        s.record('production')
        s.record('staging')
        self.assertFalse(self.writes)
        self.assertEqual(self.deploys, [dict(environment='staging'), dict(environment='production')])

    def test_no_secret_no_io(self):
        del os.environ['SENTRY_AUTH_TOKEN']
        s.record('production')
        s.coordinator.api.assert_not_called()
        s.sentry.assert_not_called()
        s.cli.assert_not_called()

    def test_compact_apple_release(self):
        os.environ['RELEASE_POLICY'] = json.dumps(dict(repository=self.repo, product='miniTools',
                                                       archive='sparkle-zip', version_file='Info.plist'))
        self.active.update(product='miniTools', version_scheme='compact', version='261229.1',
                           beta_tag='v261229.1-beta.41', stable_tag='v261229.1')
        os.environ.update(RELEASE_JSON=json.dumps(self.active), SENTRY_RELEASE='app@261229.1.0+20261229.1.41')
        self.active.update(source='s', base='b')
        os.environ['RELEASE_JSON'] = json.dumps(self.active)
        with patch.object(s.coordinator, 'get_file', return_value=json.dumps(self.active)):
            self.test_two_stages_retries_and_late_beta()
        for bad in ('app@261229.11', 'app@261229.1.1'):
            os.environ['SENTRY_RELEASE'] = bad
            with self.assertRaises(ValueError):
                s.record('production')

    def test_changed_candidate_wrong_tree_and_missing_merge(self):
        for change in (dict(candidate='d'*40), dict(run_id=42), dict(tree='e'*40)):
            with patch.dict(self.active, change), self.assertRaises(ValueError):
                s.record('staging')
        for change in ({}, dict(phase='released', merged='d'*40)):
            with patch.dict(self.active, change), self.assertRaises(ValueError):
                s.record('production')
        s.sentry.assert_not_called()

    def test_wrong_tag_or_tree(self):
        for field in ('git/ref/tags/', 'git/commits/'):
            def mismatch(path):
                if path.startswith(field):
                    return dict(object=dict(type='commit', sha='d'*40), tree=dict(sha='d'*40))
                return self.github(path)
            s.coordinator.api.side_effect = mismatch
            with self.assertRaises(ValueError):
                s.record('staging')
        self.assertFalse(self.writes)

    def test_unrelated_release_or_failed_read_never_deploys(self):
        self.release = dict(projects=[dict(slug='other')])
        with self.assertRaises(ValueError):
            s.record('staging')
        self.release = dict(projects=[dict(slug='product')], ref='z'*40)
        with self.assertRaises(ValueError):
            s.record('staging')
        s.sentry.side_effect = OSError
        with self.assertRaises(OSError):
            s.record('staging')
        self.assertFalse(self.writes)

    def test_alternate_runtime_release_and_version_mismatch(self):
        os.environ['SENTRY_RELEASE'] = 'com.example.app@2099.01.01.10+42'
        with self.assertRaises(ValueError):
            s.record('staging')
        os.environ['SENTRY_RELEASE'] = 'com.example.app@2099.01.01.1+42'
        s.record('staging')
        self.assertEqual(len(self.deploys), 1)
