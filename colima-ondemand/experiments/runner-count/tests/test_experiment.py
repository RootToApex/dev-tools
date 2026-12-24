import contextlib
import csv
import io
import json
import os
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import analysis
import cli
import common
import driver
import load
import recording
import runners

GIB = 1024**3


class Workspace(unittest.TestCase):
    def setUp(self):
        root = patch.object(common, 'ROOT', ROOT / 'tests')
        root.start()
        self.addCleanup(root.stop)
        self.base = common.result_dir('20000101T000000Z-' + str(os.getpid()))
        self.base.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='test-', dir=self.base)
        self.path = Path(self.temp.name)
        self.addCleanup(self.clean)

    def clean(self):
        self.temp.cleanup()
        if not any(self.base.iterdir()):
            self.base.rmdir()

    def fake_commands(self, data):
        directory = self.path / 'fakebin'
        directory.mkdir()
        payload = self.path / 'api.json'
        payload.write_text(json.dumps(data))
        log = self.path / 'calls.jsonl'
        ssh = '''import json, os, shlex, subprocess, sys
with open(os.environ['FAKE_CALLS'], 'a') as stream:
    stream.write(json.dumps(['ssh'] + sys.argv[1:]) + '\\n')
parts = shlex.split(sys.argv[-1])
if not parts or parts[0] != '/opt/homebrew/bin/gh':
    sys.exit(90)
sys.exit(subprocess.run([os.environ['FAKE_GH']] + parts[1:]).returncode)
'''
        gh = '''import json, os, sys
with open(os.environ['FAKE_CALLS'], 'a') as stream:
    stream.write(json.dumps(['gh'] + sys.argv[1:]) + '\\n')
with open(os.environ['FAKE_PAYLOAD']) as stream:
    values = json.load(stream)
endpoint = sys.argv[4]
if endpoint not in values:
    sys.exit(91)
print(json.dumps(values[endpoint]))
'''
        for name, body in (('ssh', ssh), ('gh', gh)):
            file = directory / name
            file.write_text('#!' + sys.executable + '\n' + body)
            file.chmod(0o755)
        environment = dict(os.environ, PATH=str(directory) + os.pathsep + os.environ.get('PATH', ''),
                           FAKE_CALLS=str(log), FAKE_GH=str(directory / 'gh'), FAKE_PAYLOAD=str(payload))
        return patch.dict(os.environ, environment), log


class DryRunTests(Workspace):
    def test_repository_and_service_names(self):
        self.assertEqual(common.REPO, 'RootToApex/sample-app-2')
        for k in range(1, 7):
            repo = 'sample-app-1' if k <= 3 else 'sample-app-2'
            self.assertEqual(runners.service(k),
                             'actions.runner.RootToApex-' + repo + '.node-' + str(k) + '.service')

    def test_all_entry_commands_make_no_calls_or_files(self):
        environment, log = self.fake_commands({})
        arguments = [
            ['runners', 'status'], ['runners', 'register', '4'],
            ['runners', 'unregister', '6'], ['runners', 'set', '4'],
            ['load', 'create', '--source', '/existing/sample-app-2', '--cell', 'L2-N3'],
            ['load', 'cleanup', '--cell', 'L2-N3'],
            ['record', '--cell', 'L2-N3', '--seconds', '1'], ['analyze'],
            ['run', '--source', '/existing/sample-app-2']]
        before = set(self.base.rglob('*'))
        output = io.StringIO()
        with environment, contextlib.redirect_stdout(output):
            for args in arguments:
                if args[0] != 'runners':
                    args += ['--stamp', self.base.name]
                cli.main(args + ['--dry-run'])
        self.assertFalse(log.exists())
        self.assertEqual(before, set(self.base.rglob('*')))
        plan = output.getvalue()
        self.assertIn('<TOKEN>', plan)
        self.assertIn('/mnt/lima-colima/runners/runner-4', plan)
        self.assertIn('self-hosted,Linux,ARM64,my-remote', plan)
        self.assertIn('svc.sh install operator', plan)
        self.assertIn('registration-token', plan)
        self.assertNotIn('--token ', plan)
        copy = next(line for line in plan.splitlines() if 'cp -a' in line).split('sudo cp -a ', 1)[1].split(';', 1)[0]
        for forbidden in ('_work', '_diag', '.credentials', '.runner', '.env', '.path', '.service'):
            self.assertNotIn(forbidden, copy)
        self.assertEqual(shlex.split(copy)[:-1], [
            'bin', 'externals', 'config.sh', 'env.sh', 'run.sh', 'safe_sleep.sh',
            'run-helper.sh.template', 'run-helper.cmd.template'])

    def test_original_runners_cannot_be_unregistered_or_registered(self):
        for action in ('register', 'unregister'):
            for count in (1, 2, 3, 7):
                remote = Mock()
                with self.assertRaises(ValueError):
                    runners.control(remote, action, count)
                remote.assert_not_called()
                self.assertFalse(remote.method_calls)

    def test_existing_registration_is_skipped(self):
        remote = Mock(dry=False)
        remote.items.return_value = [{'name': 'node-4', 'id': 4}]
        self.assertIn('이미 등록됨', runners.control(remote, 'register', 4))
        remote.vm.assert_not_called()

    def test_status_uses_each_runner_service_name(self):
        remote = Mock()
        runners.control(remote, 'status')
        command = remote.vm.call_args.args[0]
        for k in range(1, 7):
            repo = 'sample-app-1' if k <= 3 else 'sample-app-2'
            self.assertIn('actions.runner.RootToApex-' + repo + '.node-' + str(k) + '.service', command)

    def test_unregister_checks_new_service_and_uses_remove_token(self):
        for k in (4, 5, 6):
            with self.subTest(k=k):
                remote = Mock(dry=False)
                remote.items.return_value = [{'name': 'node-' + str(k)}]
                with patch.object(runners, 'token_pipe') as token:
                    runners.control(remote, 'unregister', k)
                command = remote.vm.call_args.args[0]
                self.assertIn('actions.runner.RootToApex-sample-app-2.node-' + str(k) + '.service', command)
                self.assertLess(command.index('sed -n'), command.index('./svc.sh stop'))
                self.assertIn('./svc.sh uninstall', command)
                token.assert_called_once_with(remote, k, removing=True)

    def test_set_stops_extra_services_before_start(self):
        remote = Mock(dry=False)
        runners.control(remote, 'set', 4)
        commands = [call.args[0] for call in remote.vm.call_args_list]
        self.assertIn('LoadState', commands[0])
        self.assertIn('stop ' + runners.service(5), commands[1])
        self.assertIn('stop ' + runners.service(6), commands[1])
        self.assertNotIn('stop ' + runners.service(3), commands[1])
        self.assertIn('start ' + runners.service(1), commands[2])
        self.assertIn(runners.service(4), commands[2])
        self.assertNotIn(runners.service(5), commands[2])

    def test_token_is_only_a_pipe_not_captured_or_in_arguments(self):
        first, second = Mock(), Mock()
        for child in (first, second):
            child.returncode = 0
            child.poll.return_value = 0
        with patch.object(runners.subprocess, 'Popen', side_effect=[first, second]) as popen:
            runners.token_pipe(Mock(dry=False), 4)
        producer, consumer = popen.call_args_list
        self.assertIn('registration-token', producer.args[0][-1])
        self.assertIn('repos/RootToApex/sample-app-2/', producer.args[0][-1])
        self.assertIn('--url https://github.com/RootToApex/sample-app-2', consumer.args[0][-1])
        self.assertEqual(consumer.kwargs['stdin'], first.stdout)
        self.assertIs(producer.kwargs['stdout'], subprocess.PIPE)
        self.assertEqual(consumer.kwargs['stdout'], subprocess.DEVNULL)
        self.assertEqual(consumer.kwargs['stderr'], subprocess.DEVNULL)
        self.assertNotIn('--token', consumer.args[0][-1])
        self.assertIn('--unattended', consumer.args[0][-1])
        self.assertIn('IFS= read -r ACTIONS_RUNNER_INPUT_TOKEN', consumer.args[0][-1])
        self.assertIn('--preserve-env=ACTIONS_RUNNER_INPUT_TOKEN', consumer.args[0][-1])
        first.stdout.close.assert_called_once()

    def test_output_path_rejects_escape_and_symlink(self):
        for stamp in ('../elsewhere', 'bad', '/tmp', '20261024T000000Z/../other'):
            with self.assertRaises(ValueError):
                common.result_dir(stamp)
        link = self.path / 'link'
        link.symlink_to(self.path, target_is_directory=True)
        with self.assertRaises(ValueError):
            common.save(link / 'escape.json', {})

    def test_marker_triggers_all_scopes_from_input(self):
        import runpy
        path = ROOT / 'inputs' / 'ci-scope.py'
        if not path.is_file():
            self.skipTest('대상 저장소의 잡 선택 스크립트가 없음: inputs/ci-scope.py')
        scope = runpy.run_path(str(path))
        enabled, _ = scope['classify_files']([load.MARKER])
        self.assertTrue(enabled and all(enabled.values()))


def fixture_data():
    run = dict(id=10, name='ci', run_attempt=1, head_branch='ci-load-1', head_sha='a' * 40,
               created_at='2026-10-24T00:00:00Z', status='completed')
    jobs = [dict(id=11, name='build', created_at='2026-10-24T00:00:00Z',
                 started_at='2026-10-24T00:00:02Z', completed_at='2026-10-24T00:00:12Z',
                 status='completed', conclusion='success'),
            dict(id=12, name='test', created_at='2026-10-24T00:00:02Z',
                 started_at='2026-10-24T00:00:06Z', completed_at='2026-10-24T00:00:20Z',
                 status='completed', conclusion='failure')]
    return run, jobs


class AnalysisTests(Workspace):
    def test_fake_ssh_gh_api_to_analyzer_exact_metrics(self):
        run, jobs = fixture_data()
        endpoint = 'repos/' + common.REPO + '/'
        data = {endpoint + 'actions/runs?per_page=100&event=pull_request&head_sha=' + 'a' * 40
                + '&branch=ci-load-1': [{'total_count': 1, 'workflow_runs': [run]}],
                endpoint + 'actions/runs/10/attempts/1/jobs?per_page=100': [{'total_count': 2, 'jobs': jobs}]}
        environment, log = self.fake_commands(data)
        with environment:
            collected, complete = driver.collect(common.Remote(), {'branches': [dict(branch='ci-load-1', sha='a'*40)]})
        self.assertTrue(complete)
        self.assertEqual(4, len(log.read_text().splitlines()))  # ssh와 gh 각 2회
        cell = self.path / 'L2-N3'
        cell.mkdir()
        common.save(cell / 'jobs.json', collected)
        with (cell / 'samples.csv').open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=recording.FIELDS)
            writer.writeheader()
            for i, available in enumerate((14, 12, 10, 13)):
                writer.writerow(dict(timestamp=f'2026-10-24T00:00:{i*5:02d}Z',
                                     mem_total_kib=16*1024**2, mem_available_kib=available*1024**2,
                                     cpu_total=(100, 200, 400, 500)[i], cpu_idle=(50, 100, 150, 170)[i],
                                     root_free_bytes=(5-i)*GIB, data_free_bytes=(8-i)*GIB,
                                     oom_count=int(i == 2), oom_lines='[]', host_footprint_bytes=16*GIB))
        common.save(self.path / 'state.json', {'cells': {'L2-N3': dict(L=2, N=3, status='완료')}})
        rows = analysis.analyze(self.path)
        row = rows[0]
        self.assertEqual(20, row['finish_seconds'])
        self.assertEqual(3, row['wait_p50_seconds'])
        self.assertAlmostEqual(3.8, row['wait_p90_seconds'])
        self.assertEqual(4, row['wait_max_seconds'])
        self.assertEqual(6*GIB, row['vm_used_max_bytes'])
        self.assertEqual(10*GIB, row['mem_available_min_bytes'])
        self.assertEqual(1, row['oom_count'])
        self.assertEqual(70, row['cpu_mean_percent'])
        self.assertEqual(80, row['cpu_max_percent'])
        self.assertEqual(2*GIB, row['root_free_min_bytes'])
        self.assertEqual(5*GIB, row['data_free_min_bytes'])
        self.assertEqual(['10/test:failure'], row['failed_jobs'])
        self.assertEqual(4*GIB, row['one_job_increase_upper_bytes'])
        summary = (self.path / 'summary.md').read_text()
        self.assertIn('VM 필요 메모리 ≥', summary)
        self.assertIn(str(17*GIB) + '.00', summary)
        self.assertIn('상한', summary)
        self.assertTrue((self.path / 'summary.csv').exists())

    def test_missing_samples_are_unknown_not_zero(self):
        cell = self.path / 'L2-N3'
        cell.mkdir()
        row = analysis.cell_metrics(cell, dict(L=2, N=3, status='중단'))
        self.assertIsNone(row['cpu_mean_percent'])
        self.assertIsNone(row['vm_used_max_bytes'])
        self.assertIsNone(row['oom_count'])
        self.assertIsNone(row['finish_seconds'])

    def test_api_missing_and_duplicate_pages_fail_closed(self):
        for pages in ([{'total_count': 2, 'jobs': [{'id': 1}]}],
                      [{'total_count': 2, 'jobs': [{'id': 1}, {'id': 1}]}]):
            remote = common.Remote()
            with patch.object(remote, 'api', return_value=pages), self.assertRaises(RuntimeError):
                remote.items('fake', 'jobs')

    def test_no_ci_run_is_not_complete_even_if_other_workflow_finished(self):
        run, jobs = fixture_data()
        run['name'] = 'other'
        remote = Mock()
        remote.items.side_effect = [[run], jobs]
        _, complete = driver.collect(remote, {'branches': [dict(branch='ci-load-1', sha='a'*40)]})
        self.assertFalse(complete)


class RecorderTests(Workspace):
    def test_linux_and_footprint_parsing_and_limits(self):
        vm = ('MemTotal: 16777216\nMemAvailable: 10485760\n'
              'cpu  100 0 40 500 10 2 3 0 50 0\n'
              'Filesystem 1024-blocks Used Available Capacity Mounted on\n'
              '/dev/vda 20000000 10000000 5000000 50% /\n'
              '/dev/vdb 60000000 20000000 10000000 33% /mnt/lima-colima\n'
              'OOM_LINES\n[123] Out of memory: Killed process 99\n')
        row, lines = recording.parse_sample(vm, 'Footprint: 16 GB\n')
        self.assertEqual(655, row['cpu_total'])  # guest는 두 번 더하지 않음
        self.assertEqual(510, row['cpu_idle'])
        self.assertEqual(16*GIB, row['host_footprint_bytes'])
        self.assertEqual(5000000*1024, row['root_free_bytes'])
        self.assertEqual(1, len(lines))
        row.update(oom_count=0, root_free_bytes=2*GIB, data_free_bytes=4*GIB)
        self.assertEqual('', recording.stop_reason(row, 1))
        for change, expected in (({'oom_count': 1}, 'OOM'), ({'root_free_bytes': GIB}, '루트'),
                                 ({'data_free_bytes': 2*GIB}, 'lima-colima')):
            self.assertIn(expected, recording.stop_reason(dict(row, **change), 1))
        self.assertIn('120분', recording.stop_reason(row, 7200))
        with self.assertRaises(ValueError):
            recording.parse_sample(vm, 'RSS: 16 GB')

    def test_old_oom_is_baseline_new_oom_stops_and_csv_retains_lines(self):
        recorder = recording.Recorder(Mock(), self.path / 'samples.csv')
        row = dict(timestamp='2026-10-24T00:00:00Z', mem_total_kib=10, mem_available_kib=9,
                   cpu_total=1, cpu_idle=1, root_free_bytes=2*GIB, data_free_bytes=4*GIB,
                   host_footprint_bytes=GIB)
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=recording.FIELDS)
        old, new = '[1] Out of memory: Killed process 1', '[2] Out of memory: Killed process 2'
        with patch.object(recording, 'parse_sample', side_effect=[(dict(row), {old}), (dict(row), {old, new})]):
            recorder.sample(writer, stream)
            self.assertEqual(0, recorder.latest['oom_count'])
            self.assertEqual('', recorder.reason)
            recorder.sample(writer, stream)
        self.assertEqual(1, recorder.latest['oom_count'])
        self.assertIn(new, recorder.latest['oom_lines'])
        self.assertNotIn(old, recorder.latest['oom_lines'])
        self.assertIn('OOM', recorder.reason)


class DriverTests(Workspace):
    def components(self, abort=None, interrupt=False):
        events = []
        class FakeRecorder:
            def __init__(self, remote, path):
                self.key = path.parent.name
                self.reason = 'OOM 발생' if self.key == abort else ''
                self.error = None
            def start(self):
                events.append(('record-start', self.key))
            def stop(self):
                events.append(('record-stop', self.key))
        class FakeLoad:
            def __init__(self, remote, directory, source, key):
                self.key = key
                self.state = {'branches': [], 'base_sha': 'a'*40}
            def create(self, count, check, expected_base):
                events.append(('load', self.key))
                if interrupt:
                    raise KeyboardInterrupt()
                check()
            def cleanup(self):
                events.append(('cleanup', self.key))
        patches = [patch.object(driver, 'Recorder', FakeRecorder), patch.object(driver, 'Load', FakeLoad),
                   patch.object(driver, 'control', side_effect=lambda remote, action, n: events.append(('set', n))),
                   patch.object(driver, 'idle', side_effect=lambda remote: events.append(('idle',))),
                   patch.object(driver, 'collect', return_value=({'runs': [], 'jobs': []}, True)),
                   patch.object(driver.time, 'sleep', side_effect=lambda seconds: events.append(('sleep', seconds))),
                   patch.object(driver, 'analyze', side_effect=lambda *a, **k: events.append(('analyze',)))]
        return events, patches

    def invoke(self, patches, **kwargs):
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            driver.run(common.Remote(), self.path, '/source', **kwargs)

    def test_nine_cell_order_and_cleanup_then_cooldown_then_restore(self):
        events, patches = self.components()
        self.invoke(patches)
        expected = [f'L{l}-N{n}' for l in (2, 4, 8) for n in (3, 4, 6)]
        self.assertEqual(expected, [e[1] for e in events if e[0] == 'load'])
        first = events[:8]
        self.assertEqual([('idle',), ('set', 3), ('record-start', 'L2-N3'), ('load', 'L2-N3'),
                          ('sleep', 5), ('record-stop', 'L2-N3'), ('cleanup', 'L2-N3'), ('sleep', 180)], first)
        self.assertEqual(('set', 3), events[-1])
        state = json.loads((self.path / 'state.json').read_text())
        self.assertEqual(9, len(state['cells']))
        self.assertTrue(state['restore']['ok'])
        self.assertIsNone(state['active'])

    def test_abort_skips_only_larger_load_same_n(self):
        events, patches = self.components(abort='L2-N3')
        self.invoke(patches)
        state = json.loads((self.path / 'state.json').read_text())
        self.assertEqual('중단', state['cells']['L2-N3']['status'])
        self.assertEqual('건너뜀', state['cells']['L4-N3']['status'])
        self.assertEqual('건너뜀', state['cells']['L8-N3']['status'])
        self.assertEqual('완료', state['cells']['L8-N6']['status'])
        self.assertNotIn(('load', 'L2-N3'), events)  # 초기 표본 위험이면 push 전 중단
        self.assertEqual(('set', 3), events[-1])

    def test_interrupt_restore_and_resume_preserves_previous_attempt(self):
        events, patches = self.components(interrupt=True)
        with self.assertRaises(KeyboardInterrupt):
            self.invoke(patches, selected=(2, 3))
        self.assertEqual(('set', 3), events[-1])
        state = json.loads((self.path / 'state.json').read_text())
        self.assertEqual('L2-N3', state['active'])
        self.assertIn(('cleanup', 'L2-N3'), events)
        events, patches = self.components()
        self.invoke(patches, selected=(2, 3), resume=True)
        state = json.loads((self.path / 'state.json').read_text())
        self.assertEqual('일시정지', state['cells']['L2-N3']['status'])
        self.assertEqual('완료', state['cells']['L2-N3-try2']['status'])
        self.assertIn(('cleanup', 'L2-N3'), events)
        self.assertIn(('load', 'L2-N3-try2'), events)
        self.assertEqual(('set', 3), events[-1])

    def test_resume_does_not_repeat_completed_pilot(self):
        events, patches = self.components()
        self.invoke(patches, selected=(2, 3))
        events, patches = self.components()
        self.invoke(patches, resume=True)
        self.assertNotIn(('load', 'L2-N3'), events)
        self.assertEqual(8, len([e for e in events if e[0] == 'load']))

    def test_remote_deadline_prevents_any_call_after_120_minutes(self):
        remote = common.Remote()
        remote.deadline = 10
        with patch.object(common.time, 'monotonic', return_value=11), patch.object(common.subprocess, 'run') as execute:
            with self.assertRaises(common.CellLimit):
                remote.host('never')
        execute.assert_not_called()


class LoadTests(Workspace):
    def test_existing_pr_causes_no_git_write(self):
        remote = Mock(dry=False)
        remote.api.return_value = [{'number': 1}]
        work = load.Load(remote, self.path, '/source', 'L2-N3')
        with self.assertRaises(RuntimeError):
            work.create(2)
        remote.host.assert_not_called()

    def test_cleanup_only_closes_owned_pr_and_deletes_owned_branches(self):
        remote = Mock(dry=False)
        sha = 'a'*40
        remote.api.side_effect = [[{'number': 12, 'head': {'sha': sha}}], None]
        work = load.Load(remote, self.path, '/source', 'L2-N3')
        work.state['branches'] = [dict(branch='ci-load-1', sha=sha, pr=12, cleaned=False)]
        work.cleanup()
        self.assertEqual(('pulls/12', 'PATCH', {'state': 'closed'}), remote.api.call_args_list[1].args)
        script = remote.host.call_args.args[0]
        self.assertIn('--force-with-lease=refs/heads/ci-load-1:' + sha, script)
        self.assertIn('origin :refs/heads/ci-load-1', script)
        self.assertIn('update-ref -d refs/heads/ci-load-1 ' + sha, script)
        for forbidden in ('rm ', 'cancel', 'main', 'refs/heads/dev'):
            self.assertNotIn(forbidden, script)
        self.assertTrue(work.state['branches'][0]['cleaned'])

    def test_cleanup_refuses_changed_pr_or_protected_branch(self):
        remote = Mock(dry=False)
        remote.api.return_value = [{'number': 12, 'head': {'sha': 'b'*40}}]
        work = load.Load(remote, self.path, '/source', 'L2-N3')
        work.state['branches'] = [dict(branch='ci-load-1', sha='a'*40, cleaned=False)]
        with self.assertRaises(RuntimeError):
            work.cleanup()
        remote.host.assert_not_called()
        work.state['branches'][0]['branch'] = 'dev'
        with self.assertRaises(ValueError):
            work.cleanup()

    def test_load_uses_exact_pr_title_and_korean_single_line_commit(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            load.Load(common.Remote(dry=True), self.path, '/source', 'L2-N3').create(2)
        plan = output.getvalue()
        self.assertIn('ci: 실행기 부하 실험 2 (머지하지 않음)', plan)
        self.assertIn('draft=true', plan)
        self.assertIn('실행기 부하 실험용 변경 추가', plan)
        self.assertIn('dev:refs/remotes/origin/dev', plan)
        for repo in ('sample-app-1', 'sample-app-2'):
            self.assertIn('https://github.com/RootToApex/' + repo + '*', plan)
            self.assertIn('git@github.com:RootToApex/' + repo + '*', plan)
        self.assertEqual(2, plan.count(' api -X POST '))

    def test_dry_run_unknown_sha_is_visible_and_quoted(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            work = load.Load(common.Remote(dry=True), self.path, '/source', 'L2-N3')
            work.create(2)
            work.cleanup()
        self.assertEqual('<SHA>', work.state['branches'][0]['sha'])
        self.assertIn("'--force-with-lease=refs/heads/ci-load-1:<SHA>'", output.getvalue())

    def test_pr_future_preserves_120_minute_stop_condition(self):
        remote = Mock(dry=False)
        remote.host.side_effect = ['', 'd'*40, 'a'*40, '', 'b'*40, '']
        def api(endpoint, *args, **kwargs):
            if endpoint == 'pulls':
                raise common.CellLimit('한 칸 120분 초과')
            return []
        remote.api.side_effect = api
        work = load.Load(remote, self.path, '/source', 'L2-N3')
        with self.assertRaises(common.CellLimit):
            work.create(2)
        saved = json.loads(work.file.read_text())
        self.assertEqual(2, len(saved['branches']))


if __name__ == '__main__':
    unittest.main()
