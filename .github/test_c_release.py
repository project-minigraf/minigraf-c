import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import c_release as pipeline
import release
import storage


class Planning(unittest.TestCase):
    def setUp(self):
        self.env = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REPOSITORY='owner/repo',
                        GITHUB_WORKFLOW_REF='owner/repo/.github/workflows/release.yml@refs/heads/feature',
                        GITHUB_WORKFLOW_SHA='a' * 40, GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1')

    def test_invalid_version_fails_before_any_network_access(self):
        with patch('urllib.request.urlopen', side_effect=AssertionError('network called')):
            with self.assertRaisesRegex(release.ReleaseError, 'v4.0.0'):
                pipeline.plan_release({'inputs': {'version': 'v4.0.0'}}, self.env)

    def test_feature_branch_rehearsal_routes_alias_and_reports_existing_tag(self):
        responses = [dict(default_branch='main'), {'object': {'sha': 'c' * 40, 'type': 'commit'}},
                     {'object': {'sha': 'b' * 40}}]
        def response(request, **kwargs):
            return io.BytesIO(json.dumps(responses.pop(0)).encode())
        event = {'inputs': {'version': 'v3.0.0-alpha', 'rehearsal': 'true', 'source_alias': 'v3', 'candidate': 'd' * 40}}
        with patch('urllib.request.urlopen', side_effect=response):
            result = pipeline.plan_release(event, self.env)
        self.assertEqual((result['source_branch'], result['write_target'], result['production_decision'], result['resume']),
                         ('v3', 'v3', 'resume', False))
        self.assertEqual(result['source_sha'], 'b' * 40)

    def test_repository_dispatch_cannot_enable_rehearsal(self):
        event = {'client_payload': {'version': 'v3.0.0-alpha', 'rehearsal': True}}
        env = dict(self.env, GITHUB_EVENT_NAME='repository_dispatch')
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'{"default_branch":"main"}')):
            with self.assertRaisesRegex(release.ReleaseError, 'default workflow'):
                pipeline.plan_release(event, env)

    def test_recovery_conflict_retains_reporting_outputs(self):
        for tag_type in ['commit', 'tag']:
            with self.subTest(tag_type=tag_type), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / 'output'
                output.touch()
                env = dict(self.env, GITHUB_OUTPUT=str(output),
                           GITHUB_WORKFLOW_REF='owner/repo/.github/workflows/release.yml@refs/heads/main')
                responses = {
                    '/repos/owner/repo': {'default_branch': 'main'},
                    '/repos/owner/repo/git/ref/heads/main': {'object': {'sha': 'b' * 40}},
                    '/repos/owner/repo/git/ref/tags/v3.0.0-alpha': {'object': {'sha': 'c' * 40, 'type': tag_type}},
                    '/repos/owner/repo/git/tags/' + 'c' * 40: {'message': 'invalid pointer', 'object': {'type': 'commit'}},
                }
                def response(request, **kwargs):
                    from urllib.parse import urlparse
                    return io.BytesIO(json.dumps(responses[urlparse(request.full_url).path]).encode())
                with patch.dict(os.environ, env), patch('urllib.request.urlopen', side_effect=response):
                    with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict'):
                        pipeline.plan_release({'inputs': {'version': 'v3.0.0-alpha'}}, env)
                self.assertEqual(dict(line.split('=', 1) for line in output.read_text().splitlines()),
                                 {'tag': 'v3.0.0-alpha', 'semver': '3.0.0-alpha', 'rehearsal': 'false', 'resume': 'true'})

class FailureReporting(unittest.TestCase):
    def test_report_condition_only_covers_possible_publication(self):
        workflow = Path(__file__).with_name('workflows').joinpath('release.yml').read_text()
        report = workflow.split('\n  report:\n', 1)[1]
        condition = report.split('    if:', 1)[1].split('    runs-on:', 1)[0].strip()
        condition = condition.removeprefix('>').strip().replace('&&', ' and ').replace('||', ' or ')
        condition = re.sub(r'needs\.([\w-]+)\.(outputs\.[\w-]+|result)',
                           lambda m: 'values[' + repr(m[0]) + ']', condition)
        jobs = ['prepare', 'test', 'seal', 'tag', 'publish', 'verify-published']
        for rehearsal in ['true', 'false', '']:
            for resume in ['true', 'false', '']:
                for failed in [None, *jobs]:
                    with self.subTest(rehearsal=rehearsal, resume=resume, failed=failed):
                        values = {f'needs.{job}.result': 'failure' if job == failed else 'skipped' for job in jobs}
                        if failed != 'prepare':
                            values['needs.prepare.result'] = 'success'
                        values.update({'needs.prepare.outputs.rehearsal': rehearsal,
                                       'needs.prepare.outputs.resume': resume})
                        actual = eval(' '.join(condition.split()), {'__builtins__': {}},
                                      {'values': values, 'failure': lambda: failed is not None})
                        expected = (failed is not None and rehearsal == 'false'
                                    and (resume == 'true' or failed in ['publish', 'verify-published']))
                        self.assertEqual(actual, expected)

class EvidenceRecovery(unittest.TestCase):
    def fixture(self):
        from test_release import Recovery
        fixture = Recovery()
        fixture.setUp()
        identity = dict(fixture.identity, artifacts={'one.tar.gz': hashlib.sha256(b'archive').hexdigest()})
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as out:
            out.writestr('release.json', json.dumps(identity))
            out.writestr('dist/one.tar.gz', b'archive')
        digest = hashlib.sha256(archive.getvalue()).hexdigest()
        pointer = {'identity': identity, 'artifact_id': 99, 'artifact_digest': digest, 'prepared_sha': 'c' * 40}
        artifact = dict(fixture.artifact, digest='sha256:' + digest)
        responses = {
            '/repos/owner/repo/actions/workflows/release.yml': {'id': 5},
            '/repos/owner/repo/actions/runs/123': fixture.run,
            '/repos/owner/repo/actions/artifacts/99': artifact,
            '/repos/owner/repo/actions/runs/123/attempts/1/jobs?per_page=100&page=1': {'jobs': fixture.jobs},
            '/repos/owner/repo/actions/artifacts/99/zip': archive.getvalue(),
        }
        return pointer, responses

    def test_restore_authenticates_then_checks_original_bytes(self):
        pointer, responses = self.fixture()
        def response(request, **kwargs):
            value = responses[request.full_url.removeprefix('https://api.github.com')]
            return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response):
            root = Path(tmp)
            result = pipeline.restore(pointer, 'owner/repo', 'main', root)
            self.assertEqual(result, pointer['identity'])
            self.assertEqual((root / 'dist/one.tar.gz').read_bytes(), b'archive')

    def test_forged_run_never_downloads_or_restores_archive(self):
        pointer, responses = self.fixture()
        responses['/repos/owner/repo/actions/runs/123']['event'] = 'pull_request'
        del responses['/repos/owner/repo/actions/artifacts/99/zip']
        def response(request, **kwargs):
            return io.BytesIO(json.dumps(responses[request.full_url.removeprefix('https://api.github.com')]).encode())
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response):
            with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict'):
                pipeline.restore(pointer, 'owner/repo', 'main', Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_expired_unavailable_and_changed_originals_fail_closed(self):
        for change in ['expired', 'missing', 'changed']:
            pointer, responses = self.fixture()
            if change == 'expired':
                responses['/repos/owner/repo/actions/artifacts/99']['expired'] = True
            elif change == 'changed':
                responses['/repos/owner/repo/actions/artifacts/99/zip'] = b'changed'
            def response(request, **kwargs):
                path = request.full_url.removeprefix('https://api.github.com')
                if change == 'missing' and path.endswith('/zip'):
                    from urllib.error import HTTPError
                    raise HTTPError(request.full_url, 410, 'expired', {}, None)
                value = responses[path]
                return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response):
                with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict'):
                    pipeline.restore(pointer, 'owner/repo', 'main', Path(tmp))

class CargoResolution(unittest.TestCase):
    def test_unplanned_guard_accepts_both_source_lines(self):
        from test_release import lock_fixture, graph_fixture
        sha = '38b10383d6c94c1ae39091ef34e75f68d3d8c76f'
        git_source = f'git+{pipeline.SETTINGS["core_url"]}?rev={sha}#{sha}'
        cases = [
            ('"2.0.12"', '2.0.12', release.CRATES_IO, 'registry'),
            ('{version = "2.0.12"}', '2.0.13', release.CRATES_IO, 'registry'),
            (f'{{git = "{pipeline.SETTINGS["core_url"]}", rev = "{sha}"}}', '2.0.5', git_source, 'candidate'),
        ]
        for declaration, version, source, kind in cases:
            with self.subTest(declaration=declaration), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'Cargo.toml').write_text('[dependencies]\nminigraf = ' + declaration + '\n')
                (root / 'Cargo.lock').write_text(lock_fixture(version, source))
                graph = graph_fixture()
                graph['packages'][0].update(version=version, source=source)
                with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(graph))):
                    result = pipeline.check_source(root, 'x86_64-unknown-linux-gnu')
                self.assertEqual(result, dict(version=version, source=source, kind=kind, features=['default'],
                                              **({'git_sha': sha} if kind == 'candidate' else {'checksum': 'a' * 64})))

    def test_unplanned_guard_rejects_wrong_sources_and_inexact_git(self):
        from test_release import lock_fixture, graph_fixture
        sha = 'b' * 40
        url = pipeline.SETTINGS['core_url']
        cases = [
            ('"2.0.12"', f'git+{url}?rev={sha}#{sha}'),
            ('{version = "2.0.12", path = "../core"}', None),
            ('{version = "2.0.12", registry = "private"}', release.CRATES_IO),
            (f'{{git = "{url}", rev = "{sha}"}}', f'git+{url}?rev={sha}#' + 'c' * 40),
            (f'{{git = "{url}", branch = "v3"}}', f'git+{url}?branch=v3#{sha}'),
            (f'{{git = "{url}", rev = "bbbbbbb"}}', f'git+{url}?rev=bbbbbbb#{sha}'),
        ]
        for declaration, source in cases:
            with self.subTest(declaration=declaration), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / 'Cargo.toml').write_text('[dependencies]\nminigraf = ' + declaration + '\n')
                lock = lock_fixture('2.0.12', source or release.CRATES_IO)
                if source is None:
                    lock = lock.replace(f'source = "{release.CRATES_IO}"\n', '')
                (root / 'Cargo.lock').write_text(lock)
                graph = graph_fixture()
                graph['packages'][0].update(version='2.0.12', source=source)
                with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(graph))):
                    with self.assertRaisesRegex(release.ReleaseError, 'minigraf'):
                        pipeline.check_source(root, 'x86_64-unknown-linux-gnu')

    def test_release_plan_still_requires_exact_registry_declaration(self):
        from test_release import lock_fixture, graph_fixture
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'Cargo.toml').write_text('[dependencies]\nminigraf = "3.0.0-alpha"\n')
            (root / 'Cargo.lock').write_text(lock_fixture())
            for rehearsal in [False, True]:
                with self.subTest(rehearsal=rehearsal):
                    with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(graph_fixture()))):
                        with self.assertRaisesRegex(release.ReleaseError, 'exactly crates.io'):
                            pipeline.check_source(root, 'x86_64-unknown-linux-gnu',
                                                  {'semver': '3.0.0-alpha', 'candidate': '', 'rehearsal': rehearsal})

    def test_graph_uses_locked_target_filtered_metadata(self):
        from test_release import lock_fixture, graph_fixture
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'Cargo.toml').write_text('[dependencies]\nminigraf = "=3.0.0-alpha"\n')
            (root / 'Cargo.lock').write_text(lock_fixture())
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, json.dumps(graph_fixture()))
            with patch('subprocess.run', side_effect=run):
                result = pipeline.check_source(root, 'x86_64-unknown-linux-gnu', {'semver': '3.0.0-alpha', 'candidate': ''})
            self.assertEqual(calls, [['cargo', 'metadata', '--locked', '--format-version', '1',
                                     '--filter-platform', 'x86_64-unknown-linux-gnu']])
            self.assertEqual(result['features'], ['default'])

    def test_registry_wait_requires_exact_unyanked_sparse_index_entry(self):
        bodies = [b'{"vers":"3.0.0-alpha2","yanked":false}\n',
                  b'{"vers":"3.0.0-alpha","yanked":true}\n',
                  b'{"vers":"3.0.0-alpha","yanked":false}\n']
        sleeps = []
        with patch('urllib.request.urlopen', side_effect=lambda *a, **k: io.BytesIO(bodies.pop(0))), patch('time.sleep', side_effect=sleeps.append):
            pipeline.wait_registry('3.0.0-alpha', attempts=3)
        self.assertEqual(sleeps, [15, 15])
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'{"vers":"3.0.0-alpha","yanked":true}\n')):
            with self.assertRaisesRegex(release.ReleaseError, '3.0.0-alpha'):
                pipeline.wait_registry('3.0.0-alpha', attempts=1)

class Preparation(unittest.TestCase):
    def test_registry_conversion_uses_manifest_pin_not_git_precise_revision(self):
        from test_release import graph_fixture, lock_fixture
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            (source / 'Cargo.toml').write_text('[dependencies]\nminigraf = {git = "old", rev = "old"}\n')
            (source / 'Cargo.lock').write_text(lock_fixture('2.0.5', 'git+old#old'))
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                output = ''
                if args[:2] == ['cargo', 'update']:
                    self.assertEqual(args, ['cargo', 'update', '-p', 'minigraf'])
                    (source / 'Cargo.lock').write_text(lock_fixture('2.0.12'))
                elif args[:2] == ['cargo', 'metadata']:
                    graph = graph_fixture()
                    graph['packages'][0]['version'] = '2.0.12'
                    output = json.dumps(graph)
                elif args[:2] == ['rustc', '-vV']:
                    output = 'host: x86_64-unknown-linux-gnu'
                elif args[:2] == ['git', 'rev-parse']:
                    output = 'c' * 40
                return subprocess.CompletedProcess(args, 0, output)
            plan = dict(release.version('v2.0.12'), candidate='', resume=False)
            with patch('subprocess.run', side_effect=run), patch('urllib.request.urlopen',
                    return_value=io.BytesIO(b'{"vers":"2.0.12","yanked":false}\n')):
                result = pipeline.prepare(plan, source, source / 'prepared')
            self.assertEqual(result['dependency'], dict(version='2.0.12', source=release.CRATES_IO,
                             checksum='a' * 64, kind='registry', features=['default']))
            self.assertEqual(release.dependency((source / 'Cargo.toml').read_text()), {'version': '=2.0.12'})

    def test_candidate_prepare_keeps_features_and_emits_bundle_without_remote_writes(self):
        from test_release import graph_fixture, lock_fixture
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, transport = root / 'source', root / 'prepared'
            source.mkdir()
            (source / 'Cargo.toml').write_text('[dependencies]\nminigraf = {git = "old", rev = "old"}\n')
            (source / 'Cargo.lock').write_text('')
            sha = 'd' * 40
            core_source = f'git+{pipeline.SETTINGS["core_url"]}?rev={sha}#{sha}'
            plan = dict(release.version('v3.0.0-alpha'), rehearsal=True, resume=False, candidate=sha,
                        source_sha='a' * 40, source_branch='v3', write_target='v3')
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                output, status = '', 0
                if args[:2] == ['cargo', 'update']:
                    (source / 'Cargo.lock').write_text(lock_fixture('2.0.5', core_source))
                elif args[:2] == ['rustc', '-vV']:
                    output = 'host: x86_64-unknown-linux-gnu'
                elif args[:2] == ['cargo', 'metadata']:
                    graph = graph_fixture()
                    graph['packages'][0].update(source=core_source, version='2.0.5')
                    output = json.dumps(graph)
                elif args[:3] == ['git', 'diff', '--cached']:
                    status = 1
                elif args[:2] == ['git', 'rev-parse']:
                    output = 'c' * 40
                elif args[:3] == ['git', 'bundle', 'create']:
                    Path(args[3]).write_bytes(b'bundle')
                return subprocess.CompletedProcess(args, status, output)
            with patch('subprocess.run', side_effect=run):
                result = pipeline.prepare(plan, source, transport)
            self.assertEqual(result['prepared_sha'], 'c' * 40)
            self.assertEqual(result['dependency']['git_sha'], sha)
            self.assertEqual((transport / 'source.bundle').read_bytes(), b'bundle')
            self.assertEqual(json.loads((transport / 'plan.json').read_text()), result)
            self.assertFalse(any(args[:2] == ['git', 'push'] for args in calls))
            self.assertEqual(release.dependency((source / 'Cargo.toml').read_text()),
                             {'git': pipeline.SETTINGS['core_url'], 'rev': sha})

    def test_tag_conflict_or_non_containment_prevents_any_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = dict(release.version('v2.0.13'), rehearsal=False, resume=True, candidate='',
                        prepared_sha='c' * 40, source_branch='v2.x')
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args, 1 if args[:2] == ['git', 'merge-base'] else 0, '')
            with patch('subprocess.run', side_effect=run):
                with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict'):
                    pipeline.prepare(plan, root, root / 'prepared')
            self.assertFalse(any(args[0] == 'cargo' or args[:2] in [['git', 'commit'], ['git', 'push']] for args in calls))

    def test_rehearsal_cannot_enter_tag_or_publication_adapter(self):
        for function in [pipeline.tag_release, pipeline.publish_release]:
            with self.subTest(function=function.__name__), tempfile.TemporaryDirectory() as tmp:
                with patch('subprocess.run', side_effect=AssertionError('external command')):
                    with patch('urllib.request.urlopen', side_effect=AssertionError('network')):
                        with self.assertRaisesRegex(release.ReleaseError, 'rehearsal'):
                            function({'rehearsal': True}, Path(tmp))

class Publication(unittest.TestCase):
    def test_atomic_tag_and_branch_push_follows_saved_evidence(self):
        plan = dict(release.version('v2.0.13'), rehearsal=False, resume=False,
                    repository='owner/repo', source_sha='a' * 40, prepared_sha='c' * 40,
                    source_branch='v2.x', write_target='v2.x', pointer={'artifact_id': 99})
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            output = ('a' * 40 + '\trefs/heads/v2.x\n') if args[:2] == ['git', 'ls-remote'] else ''
            return subprocess.CompletedProcess(args, 0, output)
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as tmp, patch('subprocess.run', side_effect=run):
            with patch('urllib.request.urlopen', side_effect=HTTPError('url', 404, 'missing', {}, None)):
                pipeline.tag_release(plan, Path(tmp))
        pushes = [args for args in calls if args[:2] == ['git', 'push']]
        self.assertEqual(pushes, [['git', 'push', '--atomic', 'origin',
                                 'c' * 40 + ':refs/heads/v2.x', 'refs/tags/v2.0.13:refs/tags/v2.0.13']])
        self.assertFalse(any('--force' in args for args in calls))

    def test_advanced_source_branch_prevents_public_tag(self):
        plan = dict(release.version('v2.0.13'), rehearsal=False, resume=False,
                    repository='owner/repo', source_sha='a' * 40, prepared_sha='c' * 40,
                    source_branch='v2.x', write_target='v2.x', pointer={'artifact_id': 99})
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, 'b' * 40 + '\trefs/heads/v2.x\n')
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as tmp, patch('subprocess.run', side_effect=run):
            with patch('urllib.request.urlopen', side_effect=HTTPError('url', 404, 'missing', {}, None)):
                with self.assertRaisesRegex(release.ReleaseError, 'v2.x'):
                    pipeline.tag_release(plan, Path(tmp))
        self.assertFalse(any(args[:2] == ['git', 'push'] for args in calls))



class CSource(unittest.TestCase):
    def test_etl_selection_comes_from_source_and_missing_v3_test_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            (source / 'include').mkdir()
            (source / 'src').mkdir()
            (source / 'include/minigraf.h').write_text('void minigraf_close(void);')
            (source / 'src/lib.rs').write_text('fn minigraf_close() {}')
            self.assertFalse(pipeline.requires_etl(source))
            for file in ['include/minigraf.h', 'src/lib.rs']:
                (source / file).write_text('minigraf_fact_log(')
            with self.assertRaisesRegex(release.ReleaseError, 'tests/c/etl_smoke.c'):
                pipeline.requires_etl(source)
            (source / 'tests/c').mkdir(parents=True)
            (source / 'tests/c/etl_smoke.c').write_text('int main(void) { return 0; }')
            self.assertTrue(pipeline.requires_etl(source))

    def test_test_and_packaging_builds_are_locked_and_mutations_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            (source / 'Cargo.lock').write_text('lock')
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, '')
            with patch('subprocess.run', side_effect=run):
                pipeline.build(source, ['test', '--', '--nocapture'])
                pipeline.build(source, ['zigbuild', '--release', '--lib', '--target', 'x86_64-unknown-linux-gnu.2.17'])
            self.assertEqual(calls, [['cargo', 'test', '--locked', '--', '--nocapture'],
                                    ['cargo', 'zigbuild', '--locked', '--release', '--lib', '--target', 'x86_64-unknown-linux-gnu.2.17']])
            def mutate(args, **kwargs):
                (source / 'Cargo.lock').write_text('changed')
                return subprocess.CompletedProcess(args, 0, '')
            with patch('subprocess.run', side_effect=mutate):
                with self.assertRaisesRegex(release.ReleaseError, 'Cargo.lock'):
                    pipeline.build(source, ['build', '--release'])

    def test_seal_requires_four_named_archives_and_matching_receipts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist, receipts = root / 'dist', root / 'receipts'
            dist.mkdir()
            plan = dict(release.version('v3.0.0-alpha'), prepared_sha='c' * 40,
                        dependency={'features': ['default']})
            names = ['minigraf-c-v3.0.0-alpha-linux-x86_64.tar.gz',
                     'minigraf-c-v3.0.0-alpha-linux-aarch64.tar.gz',
                     'minigraf-c-v3.0.0-alpha-macos-universal2.tar.gz',
                     'minigraf-c-v3.0.0-alpha-windows-x86_64.zip']
            for name in names:
                (dist / name).write_bytes(b'archive')
            digests = {name: hashlib.sha256(b'archive').hexdigest() for name in names}
            for leg in ['ubuntu-latest', 'ubuntu-24.04-arm', 'macos-15', 'windows-latest']:
                storage.write_json(receipts / f'consumer-{leg}.json',
                    dict(leg=leg, result='success', mode='local', version='3.0.0-alpha',
                         prepared_sha='c' * 40, artifacts=digests))
                storage.write_json(dist / f'provenance-{leg}.json',
                    dict(prepared_sha='c' * 40, dependency=plan['dependency']))
            result = pipeline.seal(plan, dist, receipts)
            self.assertEqual(result['artifacts'], digests)
            (dist / names[0]).rename(dist / 'wrong.tar.gz')
            with self.assertRaisesRegex(release.ReleaseError, 'archive'):
                pipeline.seal(plan, dist, receipts)
            (dist / 'wrong.tar.gz').rename(dist / names[0])
            (receipts / 'consumer-windows-latest.json').unlink()
            with self.assertRaisesRegex(release.ReleaseError, 'windows-latest'):
                pipeline.seal(plan, dist, receipts)


class GitHubPublication(unittest.TestCase):
    def fixture(self, tag='v3.0.0-alpha', existing=True, published=b'archive', history=None):
        pointer, responses = EvidenceRecovery().fixture()
        identity = pointer['identity']
        identity.update(release.version(tag), source_branch='main', write_target='main')
        name = f'minigraf-c-{tag}-linux-x86_64.tar.gz'
        identity['artifacts'] = {name: hashlib.sha256(b'archive').hexdigest()}
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as out:
            out.writestr('release.json', json.dumps(identity))
            out.writestr('dist/' + name, b'archive')
        pointer['artifact_digest'] = hashlib.sha256(archive.getvalue()).hexdigest()
        responses['/repos/owner/repo/actions/artifacts/99']['digest'] = 'sha256:' + pointer['artifact_digest']
        responses['/repos/owner/repo/actions/artifacts/99/zip'] = archive.getvalue()
        responses['/repos/owner/repo/git/ref/tags/' + tag] = {'object': {'type': 'tag', 'sha': 'e' * 40}}
        responses['/repos/owner/repo/git/tags/' + 'e' * 40] = {
            'object': {'type': 'commit', 'sha': 'c' * 40}, 'message': json.dumps(pointer)}
        record = dict(id=17, tag_name=tag, prerelease=False, draft=False)
        responses['/repos/owner/repo/releases/tags/' + tag] = record if existing else None
        responses['/repos/owner/repo/releases?per_page=100&page=1'] = history or []
        responses['/repos/owner/repo/releases/17/assets?per_page=100&page=1'] = [
            dict(id=8, name=name, state='uploaded', size=len(published), digest=None)] if published is not None else []
        responses['/repos/owner/repo/releases/assets/8'] = published
        self.writes, self.uploads = [], []
        def http(request, **kwargs):
            from urllib.error import HTTPError
            key = request.full_url.removeprefix('https://api.github.com')
            if request.get_method() != 'GET':
                data = json.loads(request.data)
                self.writes.append((request.get_method(), key, data))
                return io.BytesIO(json.dumps(dict(record, **data)).encode())
            value = responses[key]
            if value is None:
                raise HTTPError(request.full_url, 404, 'missing', {}, None)
            if key.endswith('/assets/8'):
                self.assertEqual(request.get_header('Accept'), 'application/octet-stream')
            return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())
        def run(args, **kwargs):
            self.uploads.append(args)
            self.assertEqual(Path(args[4]).read_bytes(), b'archive')
            return subprocess.CompletedProcess(args, 0, '')
        return dict(identity, default_branch='main'), http, run, responses, name

    def test_matching_bytes_skip_upload_but_repair_prerelease_and_latest(self):
        plan, http, run, _, _ = self.fixture()
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=http), patch('subprocess.run', side_effect=run):
            self.assertEqual(pipeline.publish_release(plan, Path(tmp)), [])
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.writes, [('PATCH', '/repos/owner/repo/releases/17',
                                      {'prerelease': True, 'make_latest': 'false'})])

    def test_missing_asset_uploads_original_once_without_clobber(self):
        plan, http, run, _, name = self.fixture(published=None)
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=http), patch('subprocess.run', side_effect=run):
            self.assertEqual(pipeline.publish_release(plan, Path(tmp)), [name])
            self.assertEqual(self.uploads, [['gh', 'release', 'upload', 'v3.0.0-alpha',
                str(Path(tmp) / 'original/dist' / name), '--repo', 'owner/repo']])

    def test_conflicting_public_bytes_stop_before_metadata_or_upload(self):
        plan, http, run, _, name = self.fixture(published=b'corrupt')
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=http), patch('subprocess.run', side_effect=run):
            with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict.*' + re.escape(name)):
                pipeline.publish_release(plan, Path(tmp))
        self.assertEqual((self.writes, self.uploads), ([], []))

    def test_unavailable_original_stops_before_any_public_change(self):
        plan, http, run, responses, _ = self.fixture()
        responses['/repos/owner/repo/actions/artifacts/99/zip'] = None
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=http), patch('subprocess.run', side_effect=run):
            with self.assertRaisesRegex(release.ReleaseError, 'recovery-conflict'):
                pipeline.publish_release(plan, Path(tmp))
        self.assertEqual((self.writes, self.uploads), ([], []))

    def test_same_major_retry_repairs_classification_without_moving_latest_back(self):
        for tag, expected in [('v2.0.13', 'false'), ('v2.0.14', 'true')]:
            with self.subTest(tag=tag):
                history = [dict(tag_name='v2.0.14', draft=False, prerelease=False)]
                plan, http, run, responses, _ = self.fixture(tag=tag, published=b'archive', history=history)
                responses['/repos/owner/repo/releases/tags/' + tag]['prerelease'] = True
                latest = 'v2.0.14'
                def response(request, **kwargs):
                    nonlocal latest
                    if request.get_method() == 'PATCH' and json.loads(request.data)['make_latest'] == 'true':
                        latest = tag
                    return http(request, **kwargs)
                with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=response), patch('subprocess.run', side_effect=run):
                    self.assertEqual(pipeline.publish_release(plan, Path(tmp)), [])
                self.assertEqual(self.writes, [('PATCH', '/repos/owner/repo/releases/17',
                                              {'prerelease': False, 'make_latest': expected})])
                self.assertEqual(latest, 'v2.0.14')
                self.assertEqual(self.uploads, [])

    def test_new_release_and_lower_major_repair_use_current_history(self):
        for tag, existing, history, expected in [
            ('v3.0.0-alpha', False, [], {'prerelease': True, 'make_latest': 'false'}),
            ('v2.0.13', True, [dict(tag_name='v3.0.0', draft=False, prerelease=False)],
             {'prerelease': False, 'make_latest': 'false'}),
            ('v2.0.13', True, [], {'prerelease': False, 'make_latest': 'true'}),
            ('v3.0.0', True, [], {'prerelease': False, 'make_latest': 'true'}),
        ]:
            with self.subTest(tag=tag, existing=existing):
                plan, http, run, _, _ = self.fixture(tag, existing, history=history)
                with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=http), patch('subprocess.run', side_effect=run):
                    pipeline.publish_release(plan, Path(tmp))
                method, endpoint, body = self.writes[0]
                self.assertEqual(method, 'PATCH' if existing else 'POST')
                self.assertEqual({key: body[key] for key in expected}, expected)
                if not existing:
                    self.assertEqual(body['tag_name'], tag)
                    self.assertEqual(body['name'], 'minigraf-c 3.0.0-alpha')

    def test_release_api_error_is_not_missing_release(self):
        from urllib.error import HTTPError
        plan, http, run, _, _ = self.fixture()
        def fail(request, **kwargs):
            if '/releases/tags/' in request.full_url:
                raise HTTPError(request.full_url, 503, 'unavailable', {}, None)
            return http(request, **kwargs)
        with tempfile.TemporaryDirectory() as tmp, patch('urllib.request.urlopen', side_effect=fail), patch('subprocess.run', side_effect=run):
            with self.assertRaisesRegex(release.ReleaseError, '503'):
                pipeline.publish_release(plan, Path(tmp))
        self.assertEqual((self.writes, self.uploads), ([], []))

class ConsumerContract(unittest.TestCase):
    def test_local_and_registry_use_source_contract_and_record_exact_version(self):
        for mode in ['local', 'registry']:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                dist = root / 'dist'
                dist.mkdir()
                name = 'minigraf-c-v3.0.0-alpha-linux-x86_64.tar.gz'
                (dist / name).write_bytes(b'archive')
                calls = []
                def run(args, **kwargs):
                    calls.append((args, kwargs['cwd']))
                    return subprocess.CompletedProcess(args, 0, 'c' * 40)
                receipt = root / 'receipt.json'
                with patch('subprocess.run', side_effect=run):
                    pipeline.consumer(root, mode, dist, '3.0.0-alpha', 'ubuntu-latest', receipt)
                command = ['bash', 'consumer-test/run.sh', mode]
                if mode == 'local':
                    command.append(str(dist))
                command.append('3.0.0-alpha')
                self.assertEqual(calls, [(['git', 'rev-parse', 'HEAD'], root), (command, root)])
                self.assertEqual(json.loads(receipt.read_text()), dict(leg='ubuntu-latest', result='success',
                    mode=mode, prepared_sha='c' * 40, version='3.0.0-alpha',
                    artifacts={name: hashlib.sha256(b'archive').hexdigest()} if mode == 'local' else {}))

    def test_invalid_consumer_version_and_archive_version_fail_before_commands(self):
        with tempfile.TemporaryDirectory() as tmp, patch('subprocess.run', side_effect=AssertionError('command')):
            for version in ['v3.0.0-alpha', '3.0.0-rc10', '$(touch bad)', '']:
                with self.subTest(version=version):
                    with self.assertRaisesRegex(release.ReleaseError, 'unsupported version'):
                        pipeline.consumer(Path(tmp), 'local', Path(tmp), version, 'ubuntu-latest', Path(tmp) / 'receipt.json')
                    with self.assertRaisesRegex(release.ReleaseError, 'unsupported version'):
                        pipeline.archive_names(version)
        self.assertEqual(pipeline.archive_names('0.0.0-ci'), {
            'minigraf-c-v0.0.0-ci-linux-x86_64.tar.gz', 'minigraf-c-v0.0.0-ci-linux-aarch64.tar.gz',
            'minigraf-c-v0.0.0-ci-macos-universal2.tar.gz', 'minigraf-c-v0.0.0-ci-windows-x86_64.zip'})


class CrossPlatformExecution(unittest.TestCase):
    def test_windows_commands_use_the_path_selected_executable(self):
        import sys
        for tool in ['python', 'python3', 'bash', 'npm', 'npx', 'cargo', 'rustc', 'git', 'gh', 'maturin']:
            resolved = 'C:/selected tools/' + tool + ('.cmd' if tool in {'npm', 'npx'} else '.exe')
            def spawn(args, **kwargs):
                if args[0] != resolved:
                    raise FileNotFoundError('Windows selected an application-directory or System32 executable')
                return subprocess.CompletedProcess(args, 0, 'selected PATH tool\n')
            with self.subTest(tool=tool), patch.object(sys, 'platform', 'win32'), \
                    patch('shutil.which', return_value=resolved), patch('subprocess.run', side_effect=spawn):
                self.assertEqual(pipeline.command([tool, '--version'], capture=True), 'selected PATH tool')

    def test_missing_windows_tool_fails_before_spawning(self):
        import sys
        with patch.object(sys, 'platform', 'win32'), patch('shutil.which', return_value=None), \
                patch('subprocess.run', side_effect=AssertionError('must not spawn')):
            with self.assertRaisesRegex(pipeline.ReleaseError, 'missing-tool'):
                pipeline.command(['missing-tool'])

    def test_materialize_accepts_git_crlf_but_rejects_content_changes(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, prepared = root / 'source', root / 'prepared'
            source.mkdir()
            prepared.mkdir()
            text = b'version = 4\n[[package]]\nname = "minigraf"\n'
            plan = dict(prepared_sha='c' * 40, lock_digest=hashlib.sha256(text).hexdigest())
            (prepared / 'plan.json').write_text(json.dumps(plan))
            def spawn(args, **kwargs):
                return subprocess.CompletedProcess(args, 0, 'c' * 40)
            with patch('subprocess.run', side_effect=spawn):
                (source / 'Cargo.lock').write_bytes(text.replace(b'\n', b'\r\n'))
                pipeline.materialize(source, prepared)
                for changed in [text.replace(b'minigraf', b'other'), text + b'\n', text.replace(b'\n', b'\r')]:
                    (source / 'Cargo.lock').write_bytes(changed)
                    with self.assertRaisesRegex(pipeline.ReleaseError, 'Cargo.lock'):
                        pipeline.materialize(source, prepared)


class CargoArguments(unittest.TestCase):
    def test_test_separator_reaches_cargo_unchanged(self):
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            (source / 'Cargo.lock').write_bytes(b'lock\n')
            with patch.object(sys, 'argv', ['c_release.py', '--source', str(source), 'build', '--cargo-args', 'test', '--', '--nocapture']), \
                    patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, '')) as spawn:
                pipeline.main()
            self.assertEqual(spawn.call_args.args[0], ['cargo', 'test', '--locked', '--', '--nocapture'])


class CheckoutEol(unittest.TestCase):
    def test_workflow_checkout_ignores_runner_git_eol_settings(self):
        import os
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'gitconfig'
            config.write_text('[core]\n    autocrlf = true\n    eol = crlf\n')
            for name in ['ci', 'package', 'release', 'verify-published']:
                text = (repo / f'.github/workflows/{name}.yml').read_text()
                match = re.search(r'^env:\n((?:  .*\n|\n)*)', text, re.MULTILINE)
                settings = dict(line.strip().split(': ', 1) for line in match[1].splitlines()
                                if line.strip().startswith('GIT_CONFIG_')) if match else {}
                env = dict(os.environ, GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM='1',
                           **{key: value.strip("'\"") for key, value in settings.items()})
                for file in ['Cargo.lock', 'README.md', 'consumer-test/run.sh']:
                    with self.subTest(workflow=name, file=file):
                        blob = subprocess.check_output(['git', 'cat-file', 'blob', 'HEAD:' + file], cwd=repo)
                        checkout = subprocess.check_output(['git', 'cat-file', '--filters', 'HEAD:' + file], cwd=repo, env=env)
                        self.assertEqual(checkout, blob)
