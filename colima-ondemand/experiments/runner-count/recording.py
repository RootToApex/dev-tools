"""5초 간격 게스트 자원과 호스트 footprint 기록. RSS는 수집하지 않는다."""
import csv
import json
import re
import threading
import time

from common import now, safe_path

VM_SAMPLE = r'''set -eu
awk '/^(MemTotal|MemAvailable):/ {print $1, $2}' /proc/meminfo
head -n 1 /proc/stat
df -Pk / /mnt/lima-colima
messages=$(sudo dmesg --color=never)
printf '\nOOM_LINES\n'
printf '%s\n' "$messages" | awk 'tolower($0) ~ /oom-kill|out of memory|killed process/'
'''
HOST_SAMPLE = '''set -eu
pid=$(cat "$HOME/.colima/_lima/colima/vz.pid")
case "$pid" in ''|*[!0-9]*) exit 1;; esac
/usr/bin/footprint -p "$pid"
'''
FIELDS = ['timestamp', 'mem_total_kib', 'mem_available_kib', 'cpu_total', 'cpu_idle',
          'root_free_bytes', 'data_free_bytes', 'oom_count', 'oom_lines', 'host_footprint_bytes']


def parse_sample(vm, host):
    body, oom = vm.split('OOM_LINES\n', 1)
    lines = body.splitlines()
    memory = dict(re.findall(r'(MemTotal|MemAvailable):\s+(\d+)', body))
    cpu = next(line for line in lines if line.startswith('cpu ')).split()[1:9]
    disks = [line.split() for line in lines if line.split() and line.split()[-1] in ('/', '/mnt/lima-colima')]
    free = {parts[-1]: int(parts[3]) * 1024 for parts in disks}
    footprint = re.search(r'(?:physical\s+)?footprint:\s*([\d.]+)\s*(bytes|[KMGT]?i?B)\b', host, re.I)
    if not footprint or len(cpu) != 8:
        raise ValueError('자원 출력 형식 미확인')
    units = {'bytes': 1, 'b': 1, 'kb': 1024, 'kib': 1024, 'mb': 1024**2,
             'mib': 1024**2, 'gb': 1024**3, 'gib': 1024**3, 'tb': 1024**4}
    row = dict(timestamp=now(), mem_total_kib=int(memory['MemTotal']),
               mem_available_kib=int(memory['MemAvailable']), cpu_total=sum(map(int, cpu)),
               cpu_idle=int(cpu[3]) + int(cpu[4]), root_free_bytes=free['/'],
               data_free_bytes=free['/mnt/lima-colima'],
               host_footprint_bytes=int(float(footprint[1]) * units[footprint[2].lower()]))
    return row, set(filter(None, oom.splitlines()))


def stop_reason(row, elapsed):
    if int(row.get('oom_count', 0)) > 0:
        return 'OOM 발생'
    if int(row['root_free_bytes']) < 1.5 * 1024**3:
        return 'VM 루트 여유 1.5GiB 미만'
    if int(row['data_free_bytes']) < 3 * 1024**3:
        return '/mnt/lima-colima 여유 3GiB 미만'
    if elapsed >= 120 * 60:
        return '한 칸 120분 초과'
    return ''


class Recorder:
    def __init__(self, remote, path):
        self.remote, self.path = remote, path
        self.stopped = threading.Event()
        self.thread = None
        self.latest = None
        self.reason = ''
        self.error = None
        self.seen = None
        self.started = time.monotonic()

    def sample(self, writer, stream):
        row, lines = parse_sample(self.remote.vm(VM_SAMPLE, timeout=20),
                                  self.remote.host(HOST_SAMPLE, timeout=20))
        fresh = set() if self.seen is None else lines - self.seen
        self.seen = lines if self.seen is None else self.seen | lines
        # Linux의 한 OOM kill당 한 줄인 'Killed process'를 센다. 다른 OOM 줄도 중단 근거다.
        row['oom_count'] = sum('killed process' in line.lower() for line in fresh)
        if fresh and not row['oom_count']:
            row['oom_count'] = 1
        row['oom_lines'] = json.dumps(sorted(fresh), ensure_ascii=False)
        writer.writerow(row)
        stream.flush()
        self.latest = row
        self.reason = self.reason or stop_reason(row, time.monotonic() - self.started)

    def start(self):
        if self.remote.dry:
            self.remote.vm(VM_SAMPLE)
            self.remote.host(HOST_SAMPLE)
            print('# CSV ' + str(self.path) + ' (5초마다 반복)')
            return
        safe_path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open('x', newline='', encoding='utf-8')
        self.writer = csv.DictWriter(self.stream, fieldnames=FIELDS)
        self.writer.writeheader()
        try:
            self.sample(self.writer, self.stream)
        except BaseException:
            self.stream.close()
            raise
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def loop(self):
        deadline = self.started + 5
        try:
            while not self.stopped.wait(max(0, deadline - time.monotonic())):
                self.sample(self.writer, self.stream)
                deadline += 5
                if deadline < time.monotonic():
                    raise RuntimeError('5초 수집 간격 초과')
        except Exception as error:
            self.error = str(error)

    def stop(self):
        if self.remote.dry:
            print('# 기록기 정지: ' + str(self.path))
            return
        self.stopped.set()
        if self.thread:
            self.thread.join()
        self.stream.close()
