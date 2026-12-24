import argparse
import json
import socket

from .events import report
from .runtime import DATA, LOGS


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("status", "pin-on", "unpin", "quiesce", "report"))
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args(argv)
    if args.command == "report":
        print(json.dumps(report(LOGS, args.days), ensure_ascii=False, indent=2))
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            # Three 180s starts + retry delays and an in-flight drain may precede ACK.
            client.settimeout(1800)
            client.connect(str(DATA / "control.sock"))
            client.sendall(args.command.encode("ascii") + b"\n")
            chunks = bytearray()
            while not chunks.endswith(b"\n") and len(chunks) < 65536:
                part = client.recv(4096)
                if not part:
                    break
                chunks.extend(part)
            result = json.loads(chunks)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if "error" in result:
                raise SystemExit(1)
    except (OSError, ValueError):
        raise SystemExit("controller_unavailable: ACK 없음; 복귀 절차를 진행하지 마세요") from None
