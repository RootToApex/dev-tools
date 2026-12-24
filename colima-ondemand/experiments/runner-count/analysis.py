"""gh API 원본과 CSV를 읽는 표준 라이브러리 분석기."""
import csv
import datetime as dt
import json
import math

from common import safe_path


def seconds(value):
    return dt.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def percentile(values, percent):
    if not values:
        return None
    values = sorted(values)
    index = (len(values) - 1) * percent / 100
    low, high = math.floor(index), math.ceil(index)
    return values[low] + (values[high] - values[low]) * (index - low)


def cell_metrics(directory, metadata):
    csv_path, jobs_path = directory / 'samples.csv', directory / 'jobs.json'
    samples = []
    if csv_path.exists():
        with csv_path.open(encoding='utf-8') as stream:
            samples = list(csv.DictReader(stream))
    data = json.loads(jobs_path.read_text()) if jobs_path.exists() else {'runs': [], 'jobs': []}
    jobs, runs = data['jobs'], data['runs']
    waits = [seconds(j['started_at']) - seconds(j['created_at']) for j in jobs
             if j.get('started_at') and j.get('created_at')]
    if any(value < 0 for value in waits):
        raise ValueError('잡 시각 역전: ' + directory.name)
    starts = [seconds(r['created_at']) for r in runs]
    ends = [seconds(j['completed_at']) for j in jobs if j.get('completed_at')]
    failures = [str(j['run_id']) + '/' + j['name'] + ':' + str(j.get('conclusion')) for j in jobs
                if j.get('status') == 'completed' and j.get('conclusion') not in ('success', 'skipped', 'neutral')]
    result = {'cell': directory.name, 'L': metadata['L'], 'N': metadata['N'],
              'status': metadata['status'], 'reason': metadata.get('reason', ''),
              'finish_seconds': max(ends) - min(starts) if starts and ends else None,
              'wait_p50_seconds': percentile(waits, 50), 'wait_p90_seconds': percentile(waits, 90),
              'wait_max_seconds': max(waits) if waits else None,
              'failed_jobs': failures, 'run_count': len(runs), 'job_count': len(jobs),
              'incomplete_jobs': sum(j.get('status') != 'completed' for j in jobs),
              'samples': len(samples)}
    if not samples:
        result.update(dict.fromkeys(('vm_used_max_bytes', 'mem_available_min_bytes', 'oom_count',
                                     'cpu_mean_percent', 'cpu_max_percent', 'root_free_min_bytes',
                                     'data_free_min_bytes', 'host_footprint_max_bytes',
                                     'idle_used_bytes', 'one_job_increase_upper_bytes')))
        return result
    used = [(int(s['mem_total_kib']) - int(s['mem_available_kib'])) * 1024 for s in samples]
    cpu = []
    for previous, current in zip(samples, samples[1:]):
        total = int(current['cpu_total']) - int(previous['cpu_total'])
        idle = int(current['cpu_idle']) - int(previous['cpu_idle'])
        if total <= 0 or idle < 0 or idle > total:
            raise ValueError('CPU 카운터 역전/재부팅: ' + directory.name)
        cpu.append((total - idle, total))
    # 동시에 돈 잡의 메모리를 나눠 과소평가하지 않는다. 각 잡 구간의 VM 증가 전부를
    # 그 잡에 귀속한 보수적 상한이다. 단독 실행 잡별 귀속 측정과 구별해 보고한다.
    increases = [max(0, value - used[0]) for s, value in zip(samples, used)
                 if any(j.get('started_at') and j.get('completed_at')
                        and seconds(j['started_at']) <= seconds(s['timestamp']) <= seconds(j['completed_at'])
                        for j in jobs)]
    result.update(vm_used_max_bytes=max(used),
                  mem_available_min_bytes=min(int(s['mem_available_kib']) * 1024 for s in samples),
                  oom_count=sum(int(s['oom_count']) for s in samples),
                  cpu_mean_percent=100 * sum(b for b, t in cpu) / sum(t for b, t in cpu) if cpu else None,
                  cpu_max_percent=max(100 * b / t for b, t in cpu) if cpu else None,
                  root_free_min_bytes=min(int(s['root_free_bytes']) for s in samples),
                  data_free_min_bytes=min(int(s['data_free_bytes']) for s in samples),
                  host_footprint_max_bytes=max(int(s['host_footprint_bytes']) for s in samples),
                  idle_used_bytes=used[0],
                  one_job_increase_upper_bytes=max(increases) if increases else None)
    return result


def analyze(directory, dry=False):
    if dry:
        print('python3 experiments/runner-count/cli.py analyze --stamp ' + directory.name)
        return []
    state = json.loads((directory / 'state.json').read_text())
    results = [cell_metrics(directory / key, cell) for key, cell in state['cells'].items()]
    columns = ['cell', 'L', 'N', 'status', 'finish_seconds', 'wait_p50_seconds', 'wait_p90_seconds',
               'wait_max_seconds', 'vm_used_max_bytes', 'mem_available_min_bytes', 'oom_count',
               'cpu_mean_percent', 'cpu_max_percent', 'root_free_min_bytes', 'data_free_min_bytes',
               'host_footprint_max_bytes', 'failed_jobs', 'incomplete_jobs', 'samples', 'reason']
    with safe_path(directory / 'summary.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        for row in results:
            writer.writerow(dict(row, failed_jobs=json.dumps(row['failed_jobs'], ensure_ascii=False)))
    text = ['# 실행기 개수·VM 메모리 실험', '',
            '단위: 시간 초, 메모리·디스크 bytes, CPU %. 미측정은 —. 대기 분위수는 선형 보간.', '',
            '| 칸 | 상태 | 완료 시간 | 대기 p50/p90/최대 | VM 최대 사용 | 최소 MemAvailable | OOM | CPU 평균/최대 | 디스크 최소 / · data |',
            '| --- | --- | ---: | --- | ---: | ---: | ---: | --- | --- |']
    def number(value):
        return '—' if value is None else (f'{value:.2f}' if isinstance(value, float) else str(value))
    for row in results:
        text.append('| ' + ' | '.join([
            row['cell'], row['status'], number(row['finish_seconds']),
            '/'.join(number(row[c]) for c in ('wait_p50_seconds', 'wait_p90_seconds', 'wait_max_seconds')),
            number(row['vm_used_max_bytes']), number(row['mem_available_min_bytes']), number(row['oom_count']),
            '/'.join(number(row[c]) for c in ('cpu_mean_percent', 'cpu_max_percent')),
            '/'.join(number(row[c]) for c in ('root_free_min_bytes', 'data_free_min_bytes'))]) + ' |')
    text += ['', '완료 시간은 첫 run 생성부터 마지막 관측 잡 완료까지다. 중단·불완전 칸은 하한이며 성능 비교에서 제외한다.',
             'CPU는 /proc/stat의 guest 중복을 뺀 전체 8개 카운터의 차분으로 계산하고 평균은 시간 가중한다.',
             '호스트 메모리는 footprint만 수집한다. ps RSS는 판정에 사용하지 않는다.', '', '## 메모리 추정', '',
             'VM 필요 메모리 ≥ 쉴 때 사용량 + N × 잡 하나 최대 증가분 × 1.25', '',
             '각 칸 첫 표본(부하 전)을 쉴 때 사용량으로 사용한다. 잡 하나 증가분은 잡 실행 구간의 VM 증가 전부를 귀속한 상한이다.',
             '동시 실행의 영향을 포함하므로 단독 잡의 실측 최대치로 해석하면 안 된다. 5초 사이의 순간 최대는 미관측이다.', '']
    usable = [r for r in results if r['status'] == '완료' and r['one_job_increase_upper_bytes'] is not None]
    idle = max((r['idle_used_bytes'] for r in usable), default=None)
    increase = max((r['one_job_increase_upper_bytes'] for r in usable), default=None)
    for n in (3, 4, 6):
        estimate = idle + n * increase * 1.25 if idle is not None else None
        text.append(f'- N={n}: 보수적 필요 메모리 상한 추정 {number(estimate)} bytes')
    text += ['', '## 실패·자료 완전성', '']
    for row in results:
        text.append('- ' + row['cell'] + ': 실패 잡 ' + json.dumps(row['failed_jobs'], ensure_ascii=False)
                    + f"; run={row['run_count']}, job={row['job_count']}, 미완료={row['incomplete_jobs']}, 표본={row['samples']}"
                    + '; ' + row['reason'])
    safe_path(directory / 'summary.md').write_text('\n'.join(text) + '\n', encoding='utf-8')
    return results
