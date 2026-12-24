#!/opt/homebrew/bin/python3
"""Run only after the separately approved installation; no import-time I/O."""
import json
import os
import secrets
import select
import socket
import time
from pathlib import Path

from colima_ondemand.api import GitHub, Unknown
from colima_ondemand.core import Controller
from colima_ondemand.config import Settings
from colima_ondemand.events import Events
from colima_ondemand.runtime import DATA, LOGS, Colima, FileLock, Process, atomic_json, attach_budget


def restore(controller, path):
    if not path.exists():
        return
    # A restarted owner cannot certify the previous command/idle interval.
    controller.pin(manual=True)
    controller.restore_needed = True
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        controller.seen = {tuple(key) for key in old.get("seen", [])}
        controller.job_days = {tuple(key): day for key, day in old.get("job_days", [])}
        controller.manual_pinned = old.get("manual_pinned", True) is not False
        controller.start_exhausted = bool(old.get("start_exhausted", False))
    except (OSError, ValueError, TypeError):
        pass


def main():
    os.umask(0o077)
    settings = Settings.load(Path(os.environ.get("COLIMA_ONDEMAND_CONFIG", str(DATA / "config.json"))))
    with FileLock() as lock:
        process = Process(lock.fd)
        api = GitHub(lambda path: process.github_api(path, settings.gh_path))
        attach_budget(api, DATA / "api-budget.json")
        controller = Controller(api, Colima(process.run, settings), time, lambda event: None)
        state_path = DATA / "state.json"
        restore(controller, state_path)
        log = Events(LOGS)

        def save():
            atomic_json(state_path, dict(controller.command("status"), seen=list(controller.seen),
                                        job_days=list(controller.job_days.items())))

        def emit(event):
            save()
            log(event)

        controller.emit = emit
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            temporary = DATA / (".ctl-" + secrets.token_hex(4))
            server.bind(str(temporary))
            os.chmod(temporary, 0o600)
            server.listen(8)
            os.replace(temporary, DATA / "control.sock")
            due = time.monotonic()
            while True:
                ready, _, _ = select.select([server], [], [], max(0, due - time.monotonic()))
                if ready:
                    connection, _ = server.accept()
                    with connection:
                        connection.settimeout(5)
                        try:
                            command = connection.recv(128).decode("ascii").strip()
                            result = controller.command(command)
                            save()  # ACK only after durable latch and VM/service recovery.
                            connection.sendall(json.dumps(result).encode("utf-8") + b"\n")
                        except Exception:
                            controller.recover("control_failure")
                            try:
                                save()
                                connection.sendall(b'{"error":"control_failed"}\n')
                            except Exception:
                                pass
                if time.monotonic() >= due:
                    began = time.monotonic()
                    controller.tick()
                    try:
                        save()
                    except Exception:
                        controller.recover("state_write_failed")
                    # One owner, one loop. Missed ticks are skipped, never queued.
                    due = max(began + 30, time.monotonic())


if __name__ == "__main__":
    try:
        main()
    except (Unknown, OSError):
        raise SystemExit("controller_unavailable") from None
