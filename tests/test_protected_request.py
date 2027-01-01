import base64
import json
import os
import plistlib
import unittest
from unittest.mock import patch

from scripts import fast_release as release


REPO = 'oh-my-brew/miniTools'
BASE, HEAD, CANDIDATE = ('a' * 40, 'b' * 40, 'c' * 40)
APPLE = dict(repository=REPO, product='miniTools', archive='sparkle-zip', version_file='Support/Info.plist',
             allowed_source=r'(?:Sources|Tests/MiniToolsTests)/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_+]+[.]swift|(?:docs/)?[A-Za-z0-9_-]+[.]md')
ENV = dict(RELEASE_POLICY=json.dumps(APPLE), GITHUB_REPOSITORY=REPO, PRODUCT='miniTools', VERSION_SCHEME='compact',
           PROTECTED_RELEASE_REQUEST='1', GITHUB_EVENT_NAME='pull_request_target',
           GITHUB_REF='refs/heads/main', GITHUB_ACTOR='writer', GITHUB_RUN_ID='20',
           GITHUB_WORKFLOW_REF=REPO + '/.github/workflows/beta.yml@refs/heads/main',
           GITHUB_WORKFLOW_SHA=BASE, GITHUB_SHA=BASE, GITHUB_EVENT_PATH='fixture')


@patch.dict(os.environ, ENV, clear=True)
class ProtectedRequestTests(unittest.TestCase):
    def setUp(self):
        repo = dict(full_name=REPO)
        self.pr = dict(number=7, state='open', draft=False, labels=[dict(name='release')],
                       base=dict(repo=repo, ref='main', sha=BASE),
                       head=dict(repo=repo, ref='topic/a&b', sha=HEAD))
        self.event = dict(repository=repo, sender=dict(login='writer'), action='labeled',
                          label=dict(name='release'), number=7, pull_request=self.pr)
        self.candidate = dict(self.pr, number=8, merged=False,
                              head=dict(repo=repo, ref='release/auto-20', sha=CANDIDATE))
        self.meta = dict(source=HEAD, source_pr=7, request_actor='writer', request_branch='topic/a&b',
                         base=BASE, default='main', run_id=20, tree='tested', candidate=CANDIDATE,
                         branch='release/auto-20', pr=8, phase='preparing')

    @patch.object(release, 'api')
    def test_only_explicit_writer_label_in_pinned_context(self, api):
        api.return_value = [self.pr]
        self.assertEqual(release.protected_request(self.event, 'main'), self.pr)
        self.assertIn('topic%2Fa%26b', api.call_args.args[0])
        api.reset_mock()
        for key, value in (('GITHUB_REF', 'refs/heads/topic'), ('GITHUB_WORKFLOW_REF', 'other'),
                           ('GITHUB_REPOSITORY', 'other/fork'), ('GITHUB_ACTOR', 'other'),
                           ('PRODUCT', 'omcli'), ('VERSION_SCHEME', 'calendar'),
                           ('GITHUB_EVENT_NAME', 'workflow_run'), ('GITHUB_EVENT_NAME', 'pull_request')):
            with self.subTest(key=key), patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                release.protected_request(self.event, 'main')
        for change in (dict(action='synchronize'), dict(action='ready_for_review'),
                       dict(label=dict(name='other')), dict(repository=dict(full_name='other/fork'))):
            with self.assertRaises(ValueError):
                release.protected_request(dict(self.event, **change), 'main')
        api.assert_not_called()

    @patch.object(release, 'api')
    def test_require_same_head_at_label_time_and_live(self, api):
        for change in (dict(number=8), dict(draft=True), dict(state='closed'), dict(labels=[]),
                       dict(base=dict(self.pr['base'], ref='other')),
                       *(dict(head=dict(self.pr['head'], **fields)) for fields in (
                           dict(repo=None), dict(repo=dict(full_name='other/fork')),
                           dict(ref='release/auto-9'), dict(ref='other'), dict(sha='d'*40)))):
            changed = dict(self.pr, **change)
            api.return_value = [self.pr]
            self.assertIsNone(release.protected_request(dict(self.event, pull_request=changed), 'main'))
            api.return_value = [changed]
            self.assertIsNone(release.protected_request(self.event, 'main'))
        for matches in ([], [self.pr, self.pr]):
            api.return_value = matches
            self.assertIsNone(release.protected_request(self.event, 'main'))

    @patch.object(release, 'reserve_compact')
    @patch.object(release, 'api')
    def test_reject_before_reserving(self, api, reserve):
        reads = [dict(default_branch='main'), dict(permission='write'), [self.pr],
                 dict(object=dict(sha=BASE))]
        with patch.object(release.Path, 'read_text', return_value=json.dumps(self.event)), \
                patch.object(release, 'state', return_value=None) as state:
            for change in (dict(PROTECTED_RELEASE_REQUEST='0'), dict(GITHUB_SHA=HEAD),
                           dict(GITHUB_WORKFLOW_SHA=HEAD), dict(GITHUB_RUN_ID='19')):
                api.side_effect = reads
                state.return_value = self.meta if 'GITHUB_RUN_ID' in change else None
                with patch.dict(os.environ, change), self.assertRaises(ValueError):
                    release.prepare()
            api.side_effect = [reads[0], dict(permission='triage')]
            with self.assertRaisesRegex(ValueError, 'writers'):
                release.prepare()
            api.side_effect = reads
            state.return_value = dict(self.meta, run_id=19)
            self.assertIsNone(release.prepare())
            api.side_effect = reads + [self.pr, reads[1], self.candidate]
            state.return_value = self.meta
            self.assertEqual(release.prepare(), self.meta)
        reserve.assert_not_called()
        self.assertTrue(all(len(c.args) == 1 for c in api.call_args_list))

    @patch.object(release, 'api')
    def test_recheck_source_grant_and_exact_candidate(self, api):
        for pr in (dict(self.pr, labels=[]), dict(self.pr, draft=True), dict(self.pr, state='closed'),
                   dict(self.pr, head=dict(self.pr['head'], sha='d'*40))):
            api.side_effect = [pr]
            with self.assertRaises(ValueError):
                release.current(self.meta, self.meta)
        api.side_effect = [self.pr, dict(permission='read')]
        with self.assertRaisesRegex(ValueError, 'writers'):
            release.current(self.meta, self.meta)
        for changed in (dict(self.candidate, state='closed'), dict(self.candidate, draft=True),
                        dict(self.candidate, head=self.pr['head']),
                        dict(self.candidate, base=dict(self.pr['base'], sha='d'*40))):
            api.side_effect = [self.pr, dict(permission='write'), changed]
            with self.assertRaisesRegex(ValueError, 'Candidate PR'):
                release.current(self.meta, self.meta)
        with self.assertRaisesRegex(ValueError, 'identity'):
            release.current(dict(self.meta, request_actor='other'), self.meta)
        api.side_effect = [dict(self.pr, state='closed', labels=[])]
        release.current(self.meta, dict(self.meta, phase='released'))

    @patch.object(release, 'api')
    def test_build_inputs_fail_closed(self, api):
        manifest = dict(path='Package.swift', type='blob', mode='100644', sha='fixed')
        original = dict(truncated=False, tree=[manifest])
        for name in ('Sources/MiniTools/Feature+Menu.swift', 'Tests/MiniToolsTests/X.swift', 'docs/ci.md'):
            api.side_effect = [original, dict(original, tree=[manifest, dict(manifest, path=name)])]
            release.check_build_inputs(BASE, HEAD)
        for entry in (dict(sha='changed'), dict(mode='100755'), dict(path='fastlane/Fastfile'),
                      dict(path='Scripts/test.sh'), dict(path='.github/workflows/beta.yml'),
                      dict(path='Sources/Test.swift', mode='120000'),
                      dict(path='Sources/Test.swift', type='commit', mode='160000')):
            api.side_effect = [original, dict(original, tree=[manifest, dict(manifest, **entry)])]
            with self.assertRaisesRegex(ValueError, 'build inputs'):
                release.check_build_inputs(BASE, HEAD)
        for incomplete in (dict(original, truncated=True), dict(original, tree=[])):
            api.side_effect = [original, incomplete]
            with self.assertRaisesRegex(ValueError, 'Incomplete'):
                release.check_build_inputs(BASE, HEAD)

    @patch.object(release, 'api')
    def test_prepare_checks_both_trees_and_preserves_dispatch(self, api):
        dispatch = dict(repository=self.event['repository'], sender=self.event['sender'],
                        inputs=dict(source_ref=HEAD))
        for name, event in (('pull_request_target', self.event), ('workflow_dispatch', dispatch)):
            reads = [dict(default_branch='main'), dict(permission='write')]
            if name == 'pull_request_target':
                reads.append([self.pr])
            reads.append(dict(object=dict(sha=BASE)))
            if name == 'workflow_dispatch':
                reads.append([dict(name='topic')])
            api.side_effect = reads + [dict(content=base64.b64encode(plistlib.dumps({}))),
                                       dict(tree=dict(sha='tested'))]
            with patch.dict(os.environ, GITHUB_EVENT_NAME=name), \
                    patch.object(release.Path, 'read_text', return_value=json.dumps(event)), \
                    patch.object(release, 'state', return_value=None), \
                    patch.object(release, 'check_build_inputs') as check, \
                    patch.object(release, 'reserve_compact', return_value=dict(version='261229.1')), \
                    patch.object(release, 'compact_parent', return_value='merged'), \
                    patch.object(release, 'compact_commit', return_value=CANDIDATE), \
                    patch.object(release, 'candidate_pr', return_value=dict(number=8, html_url='fixture')), \
                    patch.object(release, 'write_state') as write:
                result = release.prepare()
                write.assert_called_once_with(result)
                self.assertEqual([c.args for c in check.call_args_list], [(BASE, HEAD), (BASE, 'merged')])
                if name == 'pull_request_target':
                    self.assertEqual({k: result[k] for k in self.meta}, self.meta)
                else:
                    self.assertIsNone(result['source_pr'])
                    self.assertNotIn('request_actor', result)

    @patch.object(release, 'api')
    def test_new_caller_must_match_policy_and_explicit_head(self, api):
        repo = 'example/demo'
        policy = dict(repository=repo, product='demo', version_file='VERSION', archive='binary-tar',
                      allowed_source=r'cmd/[a-z]+[.]go', binaries=['demo'])
        with patch.dict(os.environ, GITHUB_REPOSITORY=repo, PRODUCT='demo', RELEASE_POLICY=json.dumps(policy),
                        GITHUB_WORKFLOW_REF=repo + '/.github/workflows/beta.yml@refs/heads/main'):
            self.event['repository']['full_name'] = repo
            api.return_value = [self.pr]
            self.assertEqual(release.protected_request(self.event, 'main'), self.pr)
            with self.assertRaises(ValueError):
                release.protected_request(dict(self.event, action='synchronize'), 'main')
            self.assertEqual(release.asset_name(dict(product='demo', version='270101.1')), 'demo-270101.1.tar.gz')
            for change in (dict(repository='other/repo'), dict(version_file='../VERSION'), dict(archive='custom')):
                with patch.dict(os.environ, RELEASE_POLICY=json.dumps(dict(policy, **change))), self.assertRaises(ValueError):
                    release.policy('demo')
