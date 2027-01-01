import base64
import importlib.util
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('fast_release', Path(__file__).parents[1] / 'scripts/fast_release.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


CLI = dict(product='omcli', repository='oh-my-brew/omcli', archive='binary-tar', version_file='VERSION',
           binaries=['omcli', 'omcli-lockscreen', 'omcli-sidecar'])


@patch.dict(os.environ, {'GITHUB_REPOSITORY': CLI['repository'], 'RELEASE_POLICY': json.dumps(CLI)})
class FastReleaseTests(unittest.TestCase):
    def meta(self):
        return {'product': 'omcli', 'version': '2026.10.25.1', 'candidate': 'a'*40, 'tree': 'b'*40,
                'run_id': 10, 'source': 'c'*40, 'source_pr': None, 'beta_tag': 'v2026.10.25.1-beta.10', 'pr': 2}

    def payload(self, directory):
        meta = self.meta()
        path = directory / 'omcli-2026.10.25.1.tar.gz'
        with tarfile.open(path, 'w:gz') as archive:
            data = b'2026.10.25.1\n'
            info = tarfile.TarInfo('omcli-2026.10.25.1/VERSION')
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        m.manifest(meta, directory)
        return meta, path

    def test_calendar_allocation_reserves_unpublished_candidates(self):
        self.assertEqual(m.allocate_version('2026.10.25', ['2026.10.24.9', '2026.10.25.2']), '2026.10.25.3')
        self.assertEqual(m.allocate_version('2026.10.25', []), '2026.10.25.1')

    @patch.object(m, 'write_state')
    @patch.object(m, 'get_file', return_value=None)
    @patch.object(m, 'api')
    def test_compact_reservation(self, api, read, write):
        now = m.datetime(2026, 12, 29)
        api.return_value = [{'name':'v2026.12.28.999'}]
        self.assertEqual(m.reserve_compact(self.meta(), 11, 's', 'b', now)['version'], '261229.1')
        read.return_value = json.dumps(write.call_args.args[0])
        self.assertEqual(write.call_args.args[1], m.RESERVATION)
        tomorrow = m.datetime(2026, 12, 30)
        self.assertEqual(m.reserve_compact(None, 11, 's', 'b', tomorrow)['version'], '261229.1')
        self.assertEqual(m.reserve_compact(None, 12, 's', 'b', tomorrow)['version'], '261230.2')
        with self.assertRaises(ValueError):
            m.reserve_compact(None, 10, 's', 'b', tomorrow)
        api.side_effect = [[{'name':'v261225.4'}]*100, [{'name':'v261226.37-beta.123'}]]
        self.assertEqual(m.reserve_compact({'version':'261228.35'}, 13, 's', 'b', tomorrow)['version'], '261230.38')
        for bad in ('261229.0','261229.03','260229.1','20261229.1','261229.1.0'):
            with self.assertRaises(ValueError):
                m.compact_serial(bad)

    @patch.object(m, 'write_state')
    @patch.object(m, 'api')
    def test_interrupted_branch_and_version_commit(self, api, write):
        branch = 'release/auto-12'
        data = dict(source='base', base='base', run_id=12, version='261229.1')
        ref = lambda sha: {'object': {'sha': sha}}
        api.return_value = ref('unrelated')
        with self.assertRaisesRegex(ValueError, 'already exists'):
            m.compact_parent(data, branch)
        write.assert_not_called()
        api.side_effect = [None, {'tree': {'sha':'tree'}}, {'sha':'anchor'}, TimeoutError()]
        with self.assertRaises(TimeoutError):
            m.compact_parent(data, branch)
        self.assertEqual(data['anchor'], 'anchor')
        api.side_effect = [ref('anchor')]
        self.assertEqual(m.compact_parent(data, branch), 'anchor')
        api.side_effect = [{'tree': {'sha':'tree'}}, {'sha':'changed'}, {'sha':'v'},
                           ref('anchor'), TimeoutError()]
        with self.assertRaises(TimeoutError):
            m.compact_commit(data, branch, 'VERSION', b'261229.1\n', 'release')
        self.assertEqual(data['candidate'], 'v')
        for head in ('v','anchor','someone-else'):
            api.reset_mock()
            api.side_effect = [ref(head), ref(head), {}]
            if head == 'someone-else':
                with self.assertRaisesRegex(ValueError, 'branch changed'):
                    m.compact_parent(data, branch)
                self.assertEqual(api.call_count, 1)
                continue
            m.compact_parent(data, branch)
            self.assertEqual(m.compact_commit(data, branch, 'VERSION', b'261229.1\n', 'release'), 'v')
            self.assertEqual(api.call_count, 2 if head == 'v' else 3)
            if head == 'anchor':
                self.assertFalse(api.call_args.args[2]['force'])

    @patch.object(m, 'api')
    def test_interrupted_pr_cannot_adopt_changed_head_or_closed_pr(self, api):
        request = dict(head='release/auto-12', base='main', body='exact identity')
        pr = dict(head=dict(ref=request['head'], sha='v', repo=dict(full_name=os.environ['GITHUB_REPOSITORY'])),
                  base=dict(ref='main'), body=request['body'], state='open', draft=False)
        api.return_value = [pr]
        self.assertEqual(m.candidate_pr(request, 'v', True), pr)
        for changed in ([pr, pr], [dict(pr, state='closed')], [dict(pr, body='other')],
                        [dict(pr, head=dict(pr['head'], sha='changed'))]):
            api.return_value = changed
            with self.assertRaisesRegex(ValueError, 'Unexpected candidate PR'):
                m.candidate_pr(request, 'v', True)
        self.assertTrue(all(len(c.args) == 1 for c in api.call_args_list))

    @patch.object(m, 'write_state')
    @patch.object(m, 'api')
    def test_resume_only_verified_merge_of_exact_parents(self, api, write):
        reservation = dict(anchor='a', source='s', base='b')
        merge = dict(parents=[dict(sha='a'), dict(sha='s')], message='Prepare source s for release',
                     verification=dict(verified=True))
        for changed in (dict(verification=dict(verified=False)), dict(parents=[]), dict(message='other')):
            api.side_effect = [{'object': {'sha':'m'}}, dict(merge, **changed)]
            with self.assertRaisesRegex(ValueError, 'Unexpected candidate merge'):
                m.compact_parent(reservation, 'release/auto-12')
        write.assert_not_called()
        api.side_effect = [{'object': {'sha':'m'}}, merge]
        self.assertEqual(m.compact_parent(reservation, 'release/auto-12'), 'm')
        self.assertEqual(reservation['parent'], 'm')
        self.assertTrue(all(len(c.args) == 1 for c in api.call_args_list))

    def test_compact_package_and_tag_contract(self):
        meta = dict(self.meta(), version_scheme='compact', version='261229.1',
                    stable_tag='v261229.1', beta_tag='v261229.1-beta.10')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for mode in (0o755, 0o644):
                with tarfile.open(root/'omcli-261229.1.tar.gz', 'w:gz') as archive:
                    for name in ('VERSION','bin/omcli','bin/omcli-lockscreen','bin/omcli-sidecar'):
                        info = tarfile.TarInfo('omcli-261229.1/'+name)
                        data = b'261229.1\n' if name == 'VERSION' else b'binary'
                        info.mode, info.size = mode, len(data)
                        archive.addfile(info, io.BytesIO(data))
                m.manifest(meta, root)
                if mode == 0o755:
                    self.assertEqual(m.verify_payload(meta, root)['version'], '261229.1')
                else:
                    with self.assertRaisesRegex(ValueError, 'Invalid executable'):
                        m.verify_payload(meta, root)
            with self.assertRaisesRegex(ValueError, 'tags'):
                m.manifest(dict(meta, stable_tag='v261229.2'), root)

    @patch.dict(os.environ, {'RELEASE_POLICY': json.dumps(dict(CLI, binaries=['omcli']))})
    def test_single_binary_contract(self):
        meta = dict(self.meta(), version_scheme='compact', version='261229.1',
                    stable_tag='v261229.1', beta_tag='v261229.1-beta.10')
        cli = ('bin/omcli', 0o755, b'binary', tarfile.REGTYPE)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def package(entries):
                with tarfile.open(root/'omcli-261229.1.tar.gz', 'w:gz') as archive:
                    for name, mode, data, kind in [('VERSION', 0o644, b'261229.1\n', tarfile.REGTYPE),
                                                   ('bin', 0o755, b'', tarfile.DIRTYPE), *entries]:
                        info = tarfile.TarInfo('omcli-261229.1/'+name)
                        info.mode, info.size, info.type = mode, len(data), kind
                        archive.addfile(info, io.BytesIO(data))
                m.manifest(meta, root)
            package([cli])
            self.assertEqual(m.verify_payload(meta, root)['version'], '261229.1')
            with patch.dict(os.environ, {'RELEASE_POLICY': json.dumps(CLI)}), self.assertRaises(ValueError):
                m.verify_payload(meta, root)
            for entries in ([], [cli, cli], [('bin/omcli', 0o644, b'x', tarfile.REGTYPE)],
                            [('bin/omcli', 0o755, b'', tarfile.REGTYPE)],
                            [('bin/omcli', 0o755, b'', tarfile.SYMTYPE)],
                            [cli, ('bin/sub', 0o755, b'', tarfile.DIRTYPE)],
                            [cli, ('bin/omcli-sidecar', *cli[1:])],
                            [cli, ('./bin/extra', *cli[1:])]):
                with self.subTest(entries=entries), self.assertRaises(ValueError):
                    package(entries)
                    m.verify_payload(meta, root)

    def test_latest_candidate_guard(self):
        meta = self.meta()
        m.current(meta, meta)
        for active in [dict(meta, run_id=11), dict(meta, candidate='d'*40)]:
            with self.assertRaisesRegex(ValueError, 'Superseded'):
                m.current(meta, active)

    @patch.object(m, 'api')
    def test_source_pr_update_or_closure_invalidates(self, api):
        meta = dict(self.meta(), source_pr=1)
        for pr in [{'state':'open','head':{'sha':'new'}}, {'state':'closed','head':{'sha':meta['source']},'merged':False}]:
            api.return_value = pr
            with self.assertRaisesRegex(ValueError, 'Source PR changed'):
                m.current(meta, meta)

    def test_manifest_and_exact_archive_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)
            meta, _=self.payload(directory)
            self.assertEqual(m.verify_payload(meta,directory)['candidate'],meta['candidate'])

    def test_changed_bytes_cannot_promote(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)
            meta,path=self.payload(directory)
            path.write_bytes(path.read_bytes()+b'changed')
            with self.assertRaisesRegex(ValueError,'SHA mismatch'):
                m.verify_payload(meta,directory)

    def test_substituted_candidate_manifest_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)
            meta,_=self.payload(directory)
            with self.assertRaisesRegex(ValueError,'Manifest mismatch'):
                m.verify_payload(dict(meta,candidate='other'),directory)

    def test_checksum_filename_cannot_escape(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)
            meta,_=self.payload(directory)
            p=directory/'release-manifest.json';data=json.loads(p.read_text());data['asset']='../other';p.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError,'Unexpected artifact path'):
                m.verify_payload(meta,directory)

    @patch.object(m,'current',side_effect=ValueError('Superseded'))
    @patch.object(m,'run')
    def test_superseded_beta_has_no_write(self,run,current):
        with self.assertRaises(ValueError):m.publish_beta(self.meta(),Path('/unused'))
        run.assert_not_called()

    @patch.object(m,'current',side_effect=ValueError('Superseded'))
    @patch.object(m,'run')
    def test_superseded_promotion_has_no_write(self,run,current):
        with self.assertRaises(ValueError):m.promote(self.meta(),Path('/unused'))
        run.assert_not_called()

    @patch.object(m,'api')
    @patch.dict(os.environ,{'GITHUB_REPOSITORY':'oh-my-brew/omcli','GITHUB_ACTOR':'untrusted'})
    def test_nonwriter_cannot_prepare(self,api):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'event.json';p.write_text('{}')
            api.side_effect=[{'default_branch':'main'},{'permission':'read'}]
            with patch.dict(os.environ,{'GITHUB_EVENT_PATH':str(p)}):
                with self.assertRaisesRegex(ValueError,'repository writers'):m.prepare()
        self.assertEqual(api.call_count,2)

    @patch.object(m,'api')
    @patch.dict(os.environ,{'GITHUB_REPOSITORY':'oh-my-brew/omcli','GITHUB_ACTOR':'writer'})
    def test_fork_cannot_access_signing_pipeline(self,api):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'event.json';p.write_text(json.dumps({'pull_request':{'head':{'repo':{'full_name':'other/fork'}}}}))
            api.side_effect=[{'default_branch':'main'},{'permission':'write'}]
            with patch.dict(os.environ,{'GITHUB_EVENT_PATH':str(p)}):
                with self.assertRaisesRegex(ValueError,'same-repository'):m.prepare()
        self.assertEqual(api.call_count,2)


    @patch.dict(os.environ, {'GITHUB_ACTOR': 'writer'})
    @patch.object(m, 'api')
    def test_release_request_checks_signal_and_live_pr(self, api):
        repo = {'full_name': os.environ['GITHUB_REPOSITORY']}
        signal = dict(conclusion='success', event='pull_request', run_attempt=1,
                      path='.github/workflows/release-request.yml', actor={'login': 'writer'},
                      head_sha='a'*40, head_branch='topic/a&b', head_repository=repo)
        event = dict(action='completed', workflow_run=signal)
        pr = dict(number=7, state='open', draft=False, labels=[{'name': 'release'}],
                  base=dict(repo=repo, ref='main'), head=dict(repo=repo, ref='topic/a&b', sha='a'*40))
        api.return_value = [pr]
        self.assertEqual(m.release_request(event, 'main'), pr)
        self.assertIn('topic%2Fa%26b', api.call_args.args[0])
        for change in (dict(conclusion='failure'), dict(event='push'), dict(run_attempt=2),
                       dict(path='other.yml'), dict(actor={'login':'other'}), dict(head_repository=None),
                       dict(head_repository={'full_name':'fork/repo'}), dict(head_sha='b'*40),
                       dict(head_branch='release/auto-123'), dict(pull_requests=[{'number':42}])):
            self.assertIsNone(m.release_request(dict(event, workflow_run=dict(signal, **change)), 'main'))
        for matches in ([], [pr, pr], [dict(pr, draft=True)], [dict(pr, state='closed')],
                        [dict(pr, labels=[])], [dict(pr, base=dict(pr['base'], ref='other'))],
                        [dict(pr, head=dict(pr['head'], repo=None))]):
            api.return_value = matches
            self.assertIsNone(m.release_request(event, 'main'))
        meta = dict(self.meta(), source_pr=7, source='a'*40, request_branch='topic/a&b', default='main')
        api.return_value = dict(pr, labels=[])
        with self.assertRaisesRegex(ValueError, 'withdrawn'):
            m.current(meta, meta)

    @patch.dict(os.environ, {'GITHUB_ACTOR':'writer', 'GITHUB_RUN_ID':'12', 'GITHUB_EVENT_PATH':'fixture'})
    @patch.object(m, 'api')
    def test_ignored_and_repeated_signal_cannot_allocate(self, api):
        api.side_effect = [{'default_branch':'main'}, {'permission':'write'}]
        with patch.object(m.Path, 'read_text', return_value='{"workflow_run":{}}'), \
                patch.object(m, 'state', return_value=self.meta()), \
                patch.object(m, 'release_request') as request:
            request.return_value = None
            self.assertIsNone(m.prepare())
            request.return_value = dict(draft=False, number=1, head=dict(sha='c'*40, ref='topic',
                                        repo={'full_name':os.environ['GITHUB_REPOSITORY']}))
            api.side_effect = [{'default_branch':'main'}, {'permission':'write'}, {'object':{'sha':'a'*40}}]
            self.assertIsNone(m.prepare())
        self.assertTrue(all(len(c.args) == 1 for c in api.call_args_list))

    @patch.object(m, 'write_state')
    @patch.object(m, 'get_file', return_value=b'2026.10.21.1\n')
    @patch.object(m, 'state', return_value=None)
    @patch.object(m, 'api')
    @patch.dict(os.environ, {'GITHUB_REPOSITORY':'oh-my-brew/omcli','GITHUB_ACTOR':'writer','GITHUB_RUN_ID':'100','PRODUCT':'omcli'})
    def test_prepare_creates_independent_pr_without_rewriting_source(self, api, state, get_file, write_state):
        source='a'*40; candidate='b'*40
        responses=[{'default_branch':'main'},{'permission':'write'},{'object':{'sha':'c'*40}},
            [{'name':'dev'}],[],{},None,{'object':{'sha':source}},
            {'sha':'blob','content':base64.b64encode(b'old').decode()},
            {'commit':{'sha':candidate}},{'tree':{'sha':'tree'}},{'number':7,'html_url':'https://example/pr/7'}]
        with tempfile.TemporaryDirectory() as temp:
            event=Path(temp)/'event.json';event.write_text(json.dumps({'inputs':{'source_ref':source}}))
            api.side_effect = responses
            with patch.dict(os.environ,{'GITHUB_EVENT_PATH':str(event), 'CANDIDATE_SKIP_PR_CI':'0'}):
                result=m.prepare()
            update = next(c for c in api.call_args_list if c.args[:2] == ('contents/VERSION', 'PUT'))
            self.assertNotIn('[skip ci]', update.args[2]['message'])
            api.reset_mock()
            write_state.reset_mock()
            event.write_text('{"workflow_run":{}}')
            pr = dict(draft=False, number=9, head=dict(sha=source, ref='topic',
                      repo={'full_name':os.environ['GITHUB_REPOSITORY']}))
            api.side_effect = responses[:3] + responses[4:]
            with patch.dict(os.environ,{'GITHUB_EVENT_PATH':str(event), 'CANDIDATE_SKIP_PR_CI':'1'}), \
                    patch.object(m, 'release_request', return_value=pr):
                result=m.prepare()
            update = next(c for c in api.call_args_list if c.args[:2] == ('contents/VERSION', 'PUT'))
            self.assertIn('[skip ci]', update.args[2]['message'])
            self.assertEqual((result['source_pr'], result['source'], result['request_branch']), (9, source, 'topic'))
        self.assertEqual(result['candidate'],candidate)
        self.assertEqual(result['pr'],7)
        self.assertTrue(any(c.args[:2]==('pulls','POST') for c in api.call_args_list))
        self.assertFalse(any(c.args[0].startswith('git/refs/heads/') and len(c.args)>1 and c.args[1]=='PATCH' for c in api.call_args_list))
        write_state.assert_called_once()

    @patch.object(m, 'current')
    @patch.object(m, 'api')
    @patch.object(m, 'run')
    def test_merged_tree_substitution_stops_before_tag_or_release(self, run, api, current):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp);meta,_=self.payload(directory)
            api.side_effect=[{'prerelease':True,'draft':False},
                {'head':{'sha':meta['candidate']},'merged':True,'merge_commit_sha':'merged'},
                {'tree':{'sha':'wrong-tree'}}]
            with self.assertRaisesRegex(ValueError,'Merged tree differs'):
                m.promote(meta,directory)
        self.assertEqual(run.call_count,1)
        self.assertEqual(run.call_args.args[:3],('gh','release','download'))


if __name__ == '__main__':unittest.main()
