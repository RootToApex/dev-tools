"""node-1~3의 등록/폴더를 건드리지 않는 서비스 조절."""
import subprocess

from common import GH, REPO, quote


def service(k):
    repo = 'sample-app-1' if k in (1, 2, 3) else 'sample-app-2'
    return 'actions.runner.RootToApex-' + repo + '.node-' + str(k) + '.service'


def folder(k):
    return '/mnt/lima-colima/runners/runner-' + str(k)


def token_pipe(remote, k, removing=False):
    endpoint = 'remove-token' if removing else 'registration-token'
    producer = (GH + ' api -X POST repos/' + REPO + '/actions/runners/'
                + endpoint + ' --jq .token')
    args = ('./config.sh remove --unattended' if removing else
            './config.sh --url https://github.com/' + REPO + ' --name node-' + str(k)
            + ' --labels self-hosted,Linux,ARM64,my-remote --work _work --unattended')
    # VM 안에서만 토큰을 읽고 환경으로 전달한다. sudo argv에는 값을 넣지 않는다.
    consumer = 'colima ssh -- sh -c ' + quote(
        'IFS= read -r ACTIONS_RUNNER_INPUT_TOKEN && export ACTIONS_RUNNER_INPUT_TOKEN'
        + ' && cd ' + folder(k)
        + ' && sudo --preserve-env=ACTIONS_RUNNER_INPUT_TOKEN -u operator ' + args)
    if remote.dry:
        print('ssh my-remote ' + quote(producer) + ' | ssh my-remote ' + quote(consumer)
              + '  # stdin=<TOKEN>; stdout/stderr 폐기')
        return
    first = subprocess.Popen(['ssh', '-o', 'BatchMode=yes', 'my-remote', producer],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    second = None
    try:
        second = subprocess.Popen(['ssh', '-o', 'BatchMode=yes', 'my-remote', consumer],
                                  stdin=first.stdout, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        first.stdout.close()
        second.wait(timeout=180)
        first.wait(timeout=30)
        if first.returncode or second.returncode:
            raise RuntimeError('토큰 파이프/실행기 구성 실패 (출력 폐기)')
    finally:
        for child in (first, second):
            if child is not None and child.poll() is None:
                child.kill()
                child.wait()


def control(remote, action, count=None):
    if action in ('register', 'unregister') and count not in (4, 5, 6):
        raise ValueError('등록/해제는 node-4~6만 허용합니다')
    if action == 'set' and count not in (3, 4, 6):
        raise ValueError('실행기 수는 3, 4, 6만 허용합니다')
    if action == 'status':
        return remote.vm('systemctl --no-pager status ' + ' '.join(service(k) for k in range(1, 7))
                         + '; systemctl --no-pager list-units "actions.runner.*"')
    if action == 'set':
        # 먼저 설치 여부를 확인하여 일부 서비스만 켜지는 오류를 피한다.
        remote.vm('set -eu; ' + '; '.join(
            'test "$(systemctl show -p LoadState --value ' + service(k) + ')" = loaded'
            for k in range(1, count + 1)))
        remote.vm('set -eu; ' + '; '.join(
            'if [ "$(systemctl show -p LoadState --value ' + service(k) + ')" = loaded ]; '
            'then sudo systemctl stop ' + service(k) + '; fi' for k in range(count + 1, 7)))
        remote.vm('sudo systemctl start ' + ' '.join(service(k) for k in range(1, count + 1)))
        return
    runners = remote.items('actions/runners?per_page=100', 'runners')
    exists = any(r['name'] == 'node-' + str(count) for r in runners)
    svc_check = ('test -f ./svc.sh; '
                 'test "$(sed -n \'s/^SVC_NAME="\\(.*\\)"$/\\1/p\' ./svc.sh)" = '
                 + quote(service(count)))
    if action == 'register':
        if exists:
            return '이미 등록됨: node-' + str(count)
        dest = folder(count)
        remote.vm('set -eu; test ! -e ' + dest + '/.runner; '
                  'sudo install -d -o operator -g operator ' + dest + '; '
                  'cd /home/operator.guest/runner-1; '
                  'sudo cp -a bin externals config.sh env.sh run.sh safe_sleep.sh '
                  'run-helper.sh.template run-helper.cmd.template ' + dest + '/; '
                  'sudo chown -R operator:operator ' + dest)
        token_pipe(remote, count)
        remote.vm('set -eu; cd ' + dest + '; ' + svc_check + '; sudo ./svc.sh install operator')
        remote.vm('set -eu; ' + '; '.join(
            'test "$(systemctl show -p WorkingDirectory --value ' + service(k) + ')" = '
            + quote('/home/operator.guest/runner-' + str(k)) for k in range(1, 4)))
    elif action == 'unregister':
        if not exists and not remote.dry:
            return '등록 없음: node-' + str(count)
        remote.vm('set -eu; cd ' + folder(count) + '; ' + svc_check
                  + '; sudo ./svc.sh stop && sudo ./svc.sh uninstall')
        token_pipe(remote, count, removing=True)
    else:
        raise ValueError('알 수 없는 실행기 명령')
