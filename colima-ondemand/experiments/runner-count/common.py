"""실험의 유일한 외부 명령 경계와 결과 경로."""
import datetime as dt
import json
from pathlib import Path
import re
import shlex
import subprocess
import time

ROOT = Path(__file__).resolve().parent
REPO = 'RootToApex/sample-app-2'
GH = '/opt/homebrew/bin/gh'
STAMP = re.compile(r'\d{8}T\d{6}Z(?:-\d+)?\Z')


class CellLimit(Exception):
    pass


def quote(value):
    return shlex.quote(str(value))


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def result_dir(stamp):
    if not STAMP.fullmatch(stamp):
        raise ValueError('시각은 YYYYMMDDTHHMMSSZ 형식이어야 합니다')
    path = ROOT / 'results' / stamp
    if (ROOT / 'results').is_symlink() or path.is_symlink():
        raise ValueError('결과 경로 심볼릭 링크 금지')
    return path


def save(path, value):
    path = safe_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    if temporary.is_symlink():
        raise ValueError('임시 파일 심볼릭 링크 금지')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def safe_path(path):
    path = Path(path)
    result_root = ROOT / 'results'
    relative = path.relative_to(result_root)
    if not relative.parts or not STAMP.fullmatch(relative.parts[0]) or '..' in relative.parts:
        raise ValueError('결과는 results/<시각>/ 안에만 허용합니다')
    current = result_root
    if current.is_symlink():
        raise ValueError('결과 경로 심볼릭 링크 금지')
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('결과 경로 심볼릭 링크 금지')
    return path


class Remote:
    def __init__(self, dry=False):
        self.dry = dry
        self.deadline = None

    def host(self, command, timeout=60):
        if self.dry:
            print('ssh my-remote ' + quote(command))
            return ''
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise CellLimit('한 칸 120분 초과')
            timeout = min(timeout, remaining)
        # stderr에는 원격 명령의 인수가 반사될 수 있어 오류도 원문을 기록하지 않는다.
        try:
            done = subprocess.run(['ssh', '-o', 'BatchMode=yes', 'my-remote', command],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise CellLimit('한 칸 120분 초과') from None
            raise RuntimeError('원격 명령 시간 초과') from None
        if done.returncode:
            raise RuntimeError('원격 명령 실패: 종료 코드 ' + str(done.returncode))
        return done.stdout

    def vm(self, command, timeout=60):
        return self.host('colima ssh -- sh -c ' + quote(command), timeout)

    def api(self, endpoint, method='GET', fields=None, pages=False, timeout=60):
        command = [GH, 'api', '-X', method, 'repos/' + REPO + '/' + endpoint]
        if pages:
            command += ['--paginate', '--slurp']
        for key, value in (fields or {}).items():
            command += ['-F' if isinstance(value, bool) else '-f',
                        key + '=' + (str(value).lower() if isinstance(value, bool) else str(value))]
        output = self.host(shlex.join(command), timeout)
        return None if self.dry else (json.loads(output) if output.strip() else None)

    def items(self, endpoint, key):
        pages = self.api(endpoint, pages=True)
        if self.dry:
            return []
        items = [item for page in pages for item in page[key]]
        if len({item['id'] for item in items}) != len(items):
            raise RuntimeError('API 페이지 중복')
        if any(page.get('total_count', len(items)) != len(items) for page in pages):
            raise RuntimeError('API 페이지 누락 또는 조회 중 변경')
        return items


def idle(remote):
    active = []
    for status in ('queued', 'in_progress', 'requested', 'waiting', 'pending'):
        active += remote.items('actions/runs?per_page=100&status=' + status, 'workflow_runs')
    if active:
        raise RuntimeError('저장소에 진행·대기 run 이 있습니다')
