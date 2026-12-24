"""my-remote의 별도 bare 저장소에만 ci-load-N 가지를 만들고 소유한 가지/PR만 정리."""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import time

from common import CellLimit, GH, REPO, quote, save

MARKER = 'ci-load-marker.txt'  # 입력 ci-scope.py의 미분류 경로 → 모든 범위


class Load:
    def __init__(self, remote, directory, source, key):
        if not re.fullmatch(r'L[248]-N[346](?:-try\d+)?', key):
            raise ValueError('잘못된 칸 이름')
        self.remote, self.directory, self.source = remote, directory, source
        self.file = directory / key / 'load.json'
        # SSH my-remote의 HOME 기준 상대 경로도 results/<시각>/ 안에만 쓴다.
        self.scratch = 'experiments/runner-count/results/' + directory.name + '/' + key + '/load.git'
        self.git = ('git --git-dir=' + quote(self.scratch)
                    + ' -c credential.helper=' + quote('!' + GH + ' auth git-credential'))
        self.state = json.loads(self.file.read_text()) if self.file.exists() else {'branches': []}

    def checkpoint(self):
        if not self.remote.dry:
            save(self.file, self.state)

    def create(self, count, check=lambda: None, expected_base=None):
        if count not in (2, 4, 8):
            raise ValueError('부하는 2, 4, 8만 허용합니다')
        if self.state['branches']:
            raise RuntimeError('기존 부하 상태를 먼저 cleanup 하세요')
        if not self.source or not self.source.startswith('/'):
            raise ValueError('my-remote 안 기존 CI 저장소의 절대경로 --source 필요')
        # 기존 가지/PR 충돌을 쓰기 전에 전부 확인한다.
        for k in range(1, count + 1):
            check()
            branch = 'ci-load-' + str(k)
            query = 'pulls?state=open&head=RootToApex:' + branch + '&per_page=100'
            prs = self.remote.api(query)
            if prs:
                raise RuntimeError('이미 열린 실험 PR: ' + branch)
        init = ('set -eu; url=$(git -C ' + quote(self.source) + ' remote get-url origin); '
                'case "$url" in https://github.com/RootToApex/sample-app-1*|'
                'git@github.com:RootToApex/sample-app-1*|'
                'https://github.com/RootToApex/sample-app-2*|git@github.com:RootToApex/sample-app-2*) ;; '
                '*) exit 1;; esac; '
                'test ! -d ' + quote(self.scratch) + '; git init --bare ' + quote(self.scratch) + '; '
                + self.git + ' remote add origin "$url"; '
                + self.git + ' fetch origin dev:refs/remotes/origin/dev; '
                + self.git + ' ls-remote --heads origin ' + ' '.join('ci-load-' + str(k) for k in range(1, count + 1)))
        output = self.remote.host(init, timeout=180)
        check()
        # git init/fetch 메시지와 분리하기 위해 ls-remote의 ref 줄만 판정한다.
        if re.search(r'\brefs/heads/ci-load-\d+', output):
            raise RuntimeError('원격 ci-load 가지가 이미 존재합니다')
        self.state['base_sha'] = self.remote.host(self.git + ' rev-parse origin/dev').strip()
        if expected_base and self.state['base_sha'] != expected_base:
            raise RuntimeError('origin/dev 변경: 같은 기준으로 비교하려면 새 실험 필요')
        for k in range(1, count + 1):
            check()
            branch = 'ci-load-' + str(k)
            script = ('set -eu; export GIT_INDEX_FILE="$HOME/' + self.scratch + '/index"; '
                      + self.git + ' read-tree origin/dev; '
                      'blob=$(printf %s ' + quote('실행기 부하 실험 ' + self.directory.name + '/' + self.file.parent.name + '/' + str(k) + '\n')
                      + ' | ' + self.git + ' hash-object -w --stdin); '
                      + self.git + ' update-index --add --cacheinfo "100644,$blob,' + MARKER + '"; '
                      'tree=$(' + self.git + ' write-tree); '
                      'sha=$(' + self.git + ' commit-tree "$tree" -p origin/dev -m '
                      + quote('실행기 부하 실험용 변경 추가') + '); '
                      + self.git + ' update-ref refs/heads/' + branch + ' "$sha"; printf %s "$sha"')
            sha = self.remote.host(script).strip()
            if self.remote.dry:
                sha = '<SHA>'
            if not self.remote.dry and not re.fullmatch(r'[0-9a-f]{40}', sha):
                raise RuntimeError('커밋 SHA 형식 오류')
            entry = {'branch': branch, 'sha': sha, 'pr': None, 'cleaned': False}
            self.state['branches'].append(entry)
            self.checkpoint()  # push 성공 응답 유실 뒤에도 소유 SHA를 안다.
            self.remote.host(self.git + ' push --force-with-lease=refs/heads/' + branch
                             + ': origin refs/heads/' + branch, timeout=60)
        check()
        # 모든 push를 마친 뒤 PR POST만 병렬로 실행한다. 30초는 최초 요청~마지막 응답.
        started = time.monotonic()
        def open_pr(entry):
            return self.remote.api('pulls', 'POST', {
                'head': entry['branch'], 'base': 'dev', 'draft': True,
                'title': 'ci: 실행기 부하 실험 ' + str(count) + ' (머지하지 않음)',
                'body': '실행기 개수와 VM 메모리 측정용입니다. 머지하지 않습니다.'}, timeout=30)
        if self.remote.dry:
            for entry in self.state['branches']:
                open_pr(entry)
        else:
            with ThreadPoolExecutor(max_workers=count) as pool:
                futures = [pool.submit(open_pr, entry) for entry in self.state['branches']]
                errors = []
                limit = None
                for entry, future in zip(self.state['branches'], futures):
                    try:
                        entry['pr'] = future.result()['number']
                        self.checkpoint()
                    except CellLimit as error:
                        limit = error
                    except Exception:
                        errors.append(entry['branch'])
                self.state['pr_open_seconds'] = time.monotonic() - started
                self.checkpoint()
                if limit:
                    raise limit
                if errors or self.state['pr_open_seconds'] > 30:
                    raise RuntimeError('PR 생성 실패 또는 30초 초과: 결과 load.json 확인')
        check()
        return self.state

    def cleanup(self):
        for entry in self.state['branches']:
            if entry['cleaned']:
                continue
            branch, sha = entry['branch'], entry['sha']
            if not re.fullmatch(r'ci-load-[1-8]', branch) or (not self.remote.dry and not re.fullmatch(r'[0-9a-f]{40}', sha)):
                raise ValueError('정리 소유권 상태 오류')
            # POST 응답을 잃어도 head SHA로 자신이 연 PR만 찾아 닫는다.
            prs = self.remote.api('pulls?state=open&head=RootToApex:' + branch + '&per_page=100')
            if self.remote.dry:
                prs = [{'number': '<PR>', 'head': {'sha': sha}}]
            for pr in prs:
                if pr['head']['sha'] != sha:
                    raise RuntimeError('PR head 변경: 자동 정리 중지')
                self.remote.api('pulls/' + str(pr['number']), 'PATCH', {'state': 'closed'})
            script = ('set -eu; current=$(' + self.git + ' ls-remote --heads origin refs/heads/' + branch + '); '
                      'if [ -n "$current" ]; then ' + self.git + ' push '
                      + quote('--force-with-lease=refs/heads/' + branch + ':' + sha)
                      + ' origin :refs/heads/' + branch + '; fi; '
                      + self.git + ' update-ref -d refs/heads/' + branch + ' ' + quote(sha))
            self.remote.host(script)
            entry['cleaned'] = True
            self.checkpoint()
