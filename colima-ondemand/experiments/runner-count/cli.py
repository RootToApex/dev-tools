#!/usr/bin/env python3
"""실제 VM과 저장소를 바꾸는 명령이다. 시험은 가짜 명령만 쓴다."""
import argparse
import signal
import sys
import time

from analysis import analyze
from common import Remote, result_dir
from driver import run
from load import Load
from recording import Recorder
from runners import control


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    dry = '--dry-run' in argv
    argv = [arg for arg in argv if arg != '--dry-run']
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='명령만 출력; 외부 호출/결과 쓰기 없음')
    commands = parser.add_subparsers(dest='command', required=True)
    runners = commands.add_parser('runners')
    runners.add_argument('action', choices=('status', 'register', 'set', 'unregister'))
    runners.add_argument('count', type=int, nargs='?')
    for name in ('run', 'load', 'record', 'analyze'):
        sub = commands.add_parser(name)
        sub.add_argument('--stamp', required=True, help='YYYYMMDDTHHMMSSZ; 새 실험은 새 시각')
        if name in ('run', 'load'):
            sub.add_argument('--source', help='my-remote 안 CI 저장소 기존 체크아웃 절대경로 (읽기만)')
        if name == 'run':
            sub.add_argument('--cell', choices=('2,3', '2,4', '2,6', '4,3', '4,4', '4,6', '8,3', '8,4', '8,6'))
            sub.add_argument('--resume', action='store_true')
            sub.add_argument('--cooldown', type=int, default=180)
        if name in ('load', 'record'):
            sub.add_argument('--cell', required=True, choices=tuple(f'L{l}-N{n}' for l in (2, 4, 8) for n in (3, 4, 6)))
        if name == 'load':
            sub.add_argument('action', choices=('create', 'cleanup'))
        if name == 'record':
            sub.add_argument('--seconds', type=int, default=7200)
    args = parser.parse_args(argv)
    remote = Remote(dry)
    if args.command == 'runners':
        if (args.action == 'status' and args.count is not None) or (args.action != 'status' and args.count is None):
            parser.error('status 외 명령은 개수가 필요합니다')
        output = control(remote, args.action, args.count)
        if output and not dry:
            print(output, end='' if output.endswith('\n') else '\n')
        return
    directory = result_dir(args.stamp)
    if args.command == 'analyze':
        analyze(directory, dry)
    elif args.command == 'run':
        if not args.source or not args.source.startswith('/') or args.cooldown < 0:
            parser.error('절대경로 --source 및 0 이상 --cooldown 필요')
        selected = tuple(map(int, args.cell.split(','))) if args.cell else None
        run(remote, directory, args.source, selected, args.resume, args.cooldown)
    elif args.command == 'load':
        workload = Load(remote, directory, args.source, args.cell)
        if args.action == 'create':
            workload.create(int(args.cell[1]))
        else:
            # dry-run도 manifest 없이 정리할 명령을 보여준다.
            if dry and not workload.state['branches']:
                workload.state['branches'] = [dict(branch='ci-load-' + str(k), sha='<SHA>', cleaned=False)
                                              for k in range(1, int(args.cell[1]) + 1)]
            workload.cleanup()
    elif args.command == 'record':
        if not 1 <= args.seconds <= 7200:
            parser.error('--seconds 는 1~7200')
        recorder = Recorder(remote, directory / args.cell / 'samples.csv')
        try:
            recorder.start()
            if not dry:
                until = time.monotonic() + args.seconds
                while time.monotonic() < until:
                    if recorder.error:
                        raise RuntimeError(recorder.error)
                    if recorder.reason:
                        raise RuntimeError(recorder.reason)
                    time.sleep(min(1, max(0, until - time.monotonic())))
        finally:
            if dry or recorder.thread:
                recorder.stop()


def interrupted(signum, frame):
    raise KeyboardInterrupt('신호 ' + str(signum))


if __name__ == '__main__':
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        print(type(error).__name__ + ': ' + str(error), file=sys.stderr)
        sys.exit(1)
