import os
import shlex
import subprocess
import sys
from unittest.mock import patch, Mock

from .test_experiment import Workspace, runners


class RegistrationTests(Workspace):
    def remote(self, k, generated='correct', changed_unit=None):
        source = self.path / 'runner-1'
        source.mkdir()
        dest = self.path / ('runner-' + str(k))
        allowed = ['bin', 'externals', 'config.sh', 'env.sh', 'run.sh', 'safe_sleep.sh',
                   'run-helper.sh.template', 'run-helper.cmd.template']
        forbidden = ['svc.sh', 'runsvc.sh', '.service', '.runner', '.credentials',
                     '.credentials_rsaparams', '.env', '.path', '_work', '_diag']
        for name in allowed + forbidden:
            if name in ('bin', 'externals', '_work', '_diag'):
                (source / name).mkdir()
            else:
                (source / name).write_text('source')
        fakebin = self.path / 'fakebin'
        fakebin.mkdir()
        sudo = fakebin / 'sudo'
        sudo.write_text('#!/bin/sh\nif [ "$1" = chown ]; then exit 0; fi\nexec "$@"\n')
        sudo.chmod(0o755)
        systemctl = fakebin / 'systemctl'
        systemctl.write_text(
            '#!/bin/sh\ncase "$*" in\n' + ''.join(
                '*"' + runners.service(i) + '") echo ' + shlex.quote(
                    '/wrong' if changed_unit == i else '/home/operator.guest/runner-' + str(i))
                + ';;\n' for i in range(1, 4)) + '*) exit 91;;\nesac\n')
        systemctl.chmod(0o755)
        events = []
        installed = self.path / 'installed'

        class FakeRemote:
            dry = False

            def items(self, endpoint, key):
                return []

            def vm(self, command):
                events.append(command)
                source_cd = 'cd /home/operator.guest/runner-1;'
                if source_cd in command:
                    _, after = command.split(source_cd)
                    # VM 경로와 폴더 생성을 로컬 시험 영역에 대응시킨다.
                    dest.mkdir(exist_ok=True)
                    local = ('set -eu; test ! -e ' + shlex.quote(str(dest / '.runner'))
                             + '; ' + after.replace(runners.folder(k), str(dest)))
                    cwd = source
                else:
                    local = command.replace('cd ' + runners.folder(k) + ';', '')
                    local = local.replace('cd ' + runners.folder(k) + ' &&', '')
                    cwd = dest
                done = subprocess.run(
                    ['/bin/sh', '-c', local], capture_output=True, text=True,
                    cwd=cwd,
                    env=dict(os.environ, PATH=str(fakebin) + os.pathsep + os.environ['PATH']))
                if done.returncode:
                    raise RuntimeError('가짜 원격 명령 실패: ' + done.stderr)
                return done.stdout

        def configure(remote, number):
            events.append('config.sh')
            self.assertEqual(number, k)
            self.assertEqual(sorted(p.name for p in dest.iterdir()), sorted(allowed))
            if generated == 'missing':
                return
            name = ('actions.runner.RootToApex-sample-app-2.node-' + str(k) + '.service'
                    if generated == 'correct' else
                    'actions.runner.RootToApex-sample-app-1.node-' + str(k) + '.service')
            svc = dest / 'svc.sh'
            assignment = '' if generated == 'no_name' else 'SVC_NAME="' + name + '"\n'
            svc.write_text('#!/bin/sh\n' + assignment +
                           'test "$1" = install || exit 92\n'
                           'echo "$SVC_NAME" > ../installed\n')
            svc.chmod(0o755)

        return FakeRemote(), configure, events, installed

    def test_retry_existing_unconfigured_folder(self):
        remote, configure, events, installed = self.remote(4)
        dest = self.path / 'runner-4'
        dest.mkdir()
        (dest / 'config.sh').write_text('previous failed attempt')
        with patch.object(runners, 'token_pipe', side_effect=configure):
            runners.control(remote, 'register', 4)
        self.assertEqual(installed.read_text().strip(), runners.service(4))

    def test_existing_runner_marker_prevents_configuration(self):
        remote, configure, events, installed = self.remote(4)
        dest = self.path / 'runner-4'
        dest.mkdir()
        (dest / '.runner').write_text('registered')
        with patch.object(runners, 'token_pipe') as configure:
            with self.assertRaises(RuntimeError):
                runners.control(remote, 'register', 4)
        configure.assert_not_called()
        self.assertEqual((dest / '.runner').read_text(), 'registered')

    def test_fake_vm_token_environment_and_unattended_for_register_and_remove(self):
        # 합성 토큰은 메모리와 파이프에서만 만들고 argv/파일에 기록하지 않는다.
        token = ''.join(chr(i) for i in (32, 116, 39, 34, 36, 96, 92, 32))
        fakebin = self.path / 'fakebin'
        fakebin.mkdir()
        sudo = fakebin / 'sudo'
        sudo.write_text('#!' + sys.executable + '\n'
                        'import os, sys\n'
                        'token = os.environ.get("ACTIONS_RUNNER_INPUT_TOKEN")\n'
                        'if not token or any(token in arg for arg in sys.argv): sys.exit(93)\n'
                        'if sys.argv[1:4] != ["--preserve-env=ACTIONS_RUNNER_INPUT_TOKEN", '
                        '"-u", "operator"]: sys.exit(94)\n'
                        'os.execv(sys.argv[4], sys.argv[4:])\n')
        sudo.chmod(0o755)
        config = self.path / 'config.sh'
        config.write_text('#!' + sys.executable + '\n'
                          'import os, sys\n'
                          'token = os.environ.get("ACTIONS_RUNNER_INPUT_TOKEN")\n'
                          'expected = "".join(chr(i) for i in (32, 116, 39, 34, 36, 96, 92, 32))\n'
                          'if token != expected or any(token in arg for arg in sys.argv): sys.exit(95)\n'
                          'if "--unattended" not in sys.argv: sys.exit(96)\n'
                          'with open("configured", "a") as stream:\n'
                          '    stream.write("remove\\n" if "remove" in sys.argv else "register\\n")\n')
        config.chmod(0o755)
        real_popen = subprocess.Popen
        environment = dict(os.environ, PATH=str(fakebin) + os.pathsep + os.environ['PATH'])
        for removing in (False, True):
            with self.subTest(removing=removing):
                read_fd, write_fd = os.pipe()
                with os.fdopen(write_fd, 'w') as stream:
                    stream.write(token + '\n')
                producer = Mock(stdout=os.fdopen(read_fd, 'rb'), returncode=0)
                producer.poll.return_value = 0

                def popen(argv, **kwargs):
                    self.assertTrue(all(token not in arg for arg in argv), 'argv 토큰 노출')
                    if 'registration-token' in argv[-1] or 'remove-token' in argv[-1]:
                        return producer
                    parts = shlex.split(argv[-1])
                    self.assertEqual(parts[:5], ['colima', 'ssh', '--', 'sh', '-c'])
                    # 기존 가짜 VM과 같이 원격 cd를 로컬 cwd로 대응시킨다.
                    script = parts[5].replace('cd ' + runners.folder(4) + ' && ', '')
                    return real_popen(['/bin/sh', '-c', script], cwd=self.path,
                                      env=environment, **kwargs)

                with patch.object(runners.subprocess, 'Popen', side_effect=popen):
                    runners.token_pipe(Mock(dry=False), 4, removing=removing)
        self.assertEqual((self.path / 'configured').read_text(), 'register\nremove\n')

    def test_distribution_copy_and_install_order_for_each_new_runner(self):
        for k in (4, 5, 6):
            with self.subTest(k=k), self.temp_directory():
                remote, configure, events, installed = self.remote(k)
                with patch.object(runners, 'token_pipe', side_effect=configure):
                    runners.control(remote, 'register', k)
                self.assertEqual(installed.read_text().strip(), runners.service(k))
                install_index = next(i for i, cmd in enumerate(events) if './svc.sh install' in cmd)
                self.assertLess(events.index('config.sh'), install_index)
                post = events[install_index + 1:]
                for i in (1, 2, 3):
                    self.assertTrue(any('WorkingDirectory' in cmd and runners.service(i) in cmd
                                        and '/home/operator.guest/runner-' + str(i) in cmd
                                        for cmd in post))

    def temp_directory(self):
        # 각 하위 사례의 가짜 원격 파일을 서로 분리한다.
        import contextlib
        import tempfile
        from pathlib import Path

        @contextlib.contextmanager
        def directory():
            original = self.path
            with tempfile.TemporaryDirectory(dir=original) as path:
                self.path = Path(path)
                try:
                    yield
                finally:
                    self.path = original
        return directory()

    def test_missing_or_wrong_service_stops_before_install(self):
        for generated in ('missing', 'wrong', 'no_name'):
            with self.subTest(generated=generated), self.temp_directory():
                remote, configure, events, installed = self.remote(4, generated)
                with patch.object(runners, 'token_pipe', side_effect=configure):
                    with self.assertRaises(RuntimeError):
                        runners.control(remote, 'register', 4)
                self.assertFalse(installed.exists())

    def test_changed_original_working_directory_fails_after_install(self):
        for i in (1, 2, 3):
            with self.subTest(unit=i), self.temp_directory():
                remote, configure, events, installed = self.remote(4, changed_unit=i)
                with patch.object(runners, 'token_pipe', side_effect=configure):
                    with self.assertRaises(RuntimeError):
                        runners.control(remote, 'register', 4)
                self.assertTrue(installed.exists())
