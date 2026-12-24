"""L 바깥/N 안쪽의 재개 가능한 9칸 실험."""
import fcntl
import json
import time

from analysis import analyze
from common import CellLimit, idle, now, safe_path, save
from load import Load
from recording import Recorder
from runners import control


def collect(remote, manifest):
    runs, jobs = {}, {}
    ci_heads = set()
    for entry in manifest['branches']:
        endpoint = ('actions/runs?per_page=100&event=pull_request&head_sha=' + entry['sha']
                    + '&branch=' + entry['branch'])
        for run in remote.items(endpoint, 'workflow_runs'):
            if run['head_sha'] != entry['sha'] or run['head_branch'] != entry['branch']:
                raise RuntimeError('run head 불일치')
            runs[run['id']] = run
            if run['name'] == 'ci':
                ci_heads.add(entry['branch'])
            path = 'actions/runs/' + str(run['id']) + '/attempts/' + str(run['run_attempt']) + '/jobs?per_page=100'
            for job in remote.items(path, 'jobs'):
                jobs[job['id']] = dict(job, run_id=run['id'], run_attempt=run['run_attempt'])
    complete = (len(ci_heads) == len(manifest['branches']) and bool(runs)
                and all(r['status'] == 'completed' for r in runs.values())
                and bool(jobs) and all(j['status'] == 'completed' for j in jobs.values()))
    return {'collected_at': now(), 'runs': list(runs.values()), 'jobs': list(jobs.values())}, complete


def wait_idle(remote):
    deadline = time.monotonic() + 7200
    while True:
        try:
            idle(remote)
            return
        except RuntimeError as error:
            if str(error) != '저장소에 진행·대기 run 이 있습니다' or time.monotonic() >= deadline:
                raise
            time.sleep(5)


def run(remote, directory, source, selected=None, resume=False, cooldown=180):
    if remote.dry:
        return execute(remote, directory, source, selected, resume, cooldown)
    directory.mkdir(parents=True, exist_ok=True)
    with safe_path(directory / 'driver.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return execute(remote, directory, source, selected, resume, cooldown)


def execute(remote, directory, source, selected, resume, cooldown):
    state_path = directory / 'state.json'
    if state_path.exists() and not remote.dry:
        if not resume:
            raise ValueError('기존 상태는 --resume 으로만 이어갈 수 있습니다')
        state = json.loads(state_path.read_text())
        if state['source'] != source:
            raise ValueError('재개 시 --source 변경 금지')
    else:
        state = {'source': source, 'cells': {}, 'blocked_N': [], 'active': None}
    def checkpoint():
        if not remote.dry:
            save(state_path, state)
    def cool():
        if remote.dry:
            print('sleep ' + str(cooldown) + ' # 쿨다운')
        else:
            time.sleep(cooldown)
    try:
        # 중단된 칸의 run이 종료될 때까지 기다린 뒤 소유 PR/가지만 정리하고 새 시도로 재개.
        if state['active']:
            old = state['active']
            wait_idle(remote)
            Load(remote, directory, source, old).cleanup()
            if state['cells'][old]['status'] not in ('완료', '중단'):
                state['cells'][old].update(status='일시정지', reason='이전 프로세스 중단; 새 시도로 재개')
            state['active'] = None
            checkpoint()
        for load in (2, 4, 8):
            for count in (3, 4, 6):
                if selected and selected != (load, count):
                    continue
                base = f'L{load}-N{count}'
                previous = [c for c in state['cells'].values() if c['L'] == load and c['N'] == count]
                if any(c['status'] in ('완료', '중단', '건너뜀') for c in previous):
                    continue
                key = base if not previous else base + '-try' + str(len(previous) + 1)
                cell = {'L': load, 'N': count, 'status': '실행중', 'started_at': now()}
                state['cells'][key] = cell
                if count in state['blocked_N']:
                    cell.update(status='건너뜀', reason='같은 N의 더 작은 L에서 중단')
                    checkpoint()
                    continue
                wait_idle(remote)
                state['active'] = key
                checkpoint()
                recorder = None
                workload = Load(remote, directory, source, key)
                completed = False
                try:
                    remote.deadline = None if remote.dry else time.monotonic() + 7200
                    control(remote, 'set', count)
                    recorder = Recorder(remote, directory / key / 'samples.csv')
                    recorder.start()
                    def check():
                        if remote.deadline and time.monotonic() >= remote.deadline:
                            raise CellLimit('한 칸 120분 초과')
                        if recorder.reason:
                            raise CellLimit(recorder.reason)
                        if recorder.error:
                            raise RuntimeError('기록기 오류: ' + recorder.error)
                    check()
                    workload.create(load, check, state.get('dev_sha'))
                    if not remote.dry:
                        state['dev_sha'] = workload.state['base_sha']
                        checkpoint()
                    stable = None
                    while True:
                        check()
                        data, finished = collect(remote, workload.state)
                        if remote.dry:
                            print('# 모든 PR의 ci run 출현 및 모든 run/잡 완료까지 5초 간격 조회')
                            break
                        save(directory / key / 'jobs.json', data)
                        check()
                        signature = [(r['id'], r['run_attempt']) for r in data['runs']]
                        if finished and stable == signature:
                            break
                        stable = signature if finished else None
                        time.sleep(5)
                    cell['status'] = '완료'
                    completed = True
                except CellLimit as error:
                    cell.update(status='중단', reason=str(error))
                    if count not in state['blocked_N']:
                        state['blocked_N'].append(count)
                    completed = True
                except BaseException:
                    cell.update(status='일시정지', reason='운영 오류 또는 신호; --resume 필요')
                    raise
                finally:
                    remote.deadline = None
                    # 스레드의 마지막 OOM을 놓치지 않고 최종 상태를 보존한다.
                    if recorder:
                        recorder.stop()
                        if recorder.reason and completed:
                            cell.update(status='중단', reason=recorder.reason)
                            if count not in state['blocked_N']:
                                state['blocked_N'].append(count)
                        if recorder.error and cell['status'] == '완료':
                            cell.update(status='일시정지', reason='기록기 오류: ' + recorder.error)
                            completed = False
                    cell['ended_at'] = now()
                    checkpoint()
                    # 중단 칸의 마지막 jobs 조회는 오류가 나도 이미 저장한 부분 자료를 보존.
                    if not remote.dry and cell['status'] == '중단' and workload.state['branches']:
                        try:
                            data, _ = collect(remote, workload.state)
                            save(directory / key / 'jobs.json', data)
                        except Exception:
                            cell['collection_warning'] = '중단 뒤 마지막 API 수집 실패; 마지막 저장 자료만 사용'
                            checkpoint()
                    workload.cleanup()
                    if recorder and recorder.error and cell['status'] == '일시정지':
                        raise RuntimeError('기록기 오류: ' + recorder.error)
                    if completed:
                        state['active'] = None
                        checkpoint()
                cool()
        analyze(directory, dry=remote.dry)
    finally:
        remote.deadline = None
        # 성공·조건 중단·예외·SIGINT/SIGTERM 모두 복구를 시도한다. 실패는 숨기지 않는다.
        try:
            control(remote, 'set', 3)
            state['restore'] = {'at': now(), 'set': 3, 'ok': True}
        except BaseException:
            state['restore'] = {'at': now(), 'set': 3, 'ok': False}
            checkpoint()
            raise
        checkpoint()
