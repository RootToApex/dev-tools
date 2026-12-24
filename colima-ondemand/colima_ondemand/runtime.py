import fcntl
import json
import os
import signal
import subprocess
import time
from pathlib import Path

from .api import Unknown
from .config import Settings


DATA = Path.home() / "Library/Application Support/colima-ondemand"
LOGS = Path.home() / "Library/Logs/colima-ondemand"


def attach_budget(api, path, clock=time):
    wall, mono = clock.time(), clock.monotonic()
    try:
        if path.exists():
            old = json.loads(path.read_text(encoding="utf-8"))
            if old["saved_at"] > wall:
                raise ValueError
            stamps = old["requests"]
            if not isinstance(stamps, list) or any(not isinstance(stamp, (int, float)) for stamp in stamps):
                raise ValueError
            api.requests.extend(mono + stamp - wall for stamp in stamps if stamp > wall - 3600)
            api.blocked_until = mono + max(0, old["blocked_until"] - wall)
    except (OSError, ValueError, TypeError, KeyError):
        # An unreadable ledger cannot grant a fresh hourly allowance.
        api.requests.extend([mono] * 3500)
        api.blocked_until = mono + 3600

    def checkpoint():
        offset = clock.time() - clock.monotonic()
        atomic_json(path, {"saved_at": clock.time(),
                           "requests": [stamp + offset for stamp in api.requests],
                           "blocked_until": api.blocked_until + offset})
    api.checkpoint = checkpoint


def atomic_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with open(temporary, "w", encoding="utf-8") as stream:
        os.chmod(temporary, 0o600)
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)

class Process:
    def __init__(self, lock_fd, popen=None, kill_group=None):
        self.lock_fd = lock_fd
        self.popen = popen or subprocess.Popen
        self.kill_group = kill_group or os.killpg

    def run(self, args, allow_inactive=False, timeout=180, include_status=False):
        try:
            child = self.popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, start_new_session=True,
                               pass_fds=(self.lock_fd,))
            try:
                output, _ = child.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.kill_group(child.pid, signal.SIGKILL)
                child.communicate()
                raise Unknown("command_timeout") from None
            if child.returncode and not include_status and not (allow_inactive and child.returncode == 3):
                raise Unknown("command_failed")
            return (child.returncode, output) if include_status else output
        except Unknown:
            raise
        except Exception:
            raise Unknown("command_failed") from None

    def github_api(self, path, binary=Settings().gh_path):
        try:
            code, output = self.run([binary, "api", "--hostname", "github.com", "--method", "GET", "--include",
                                     "-H", "Accept: application/vnd.github+json",
                                     "-H", "X-GitHub-Api-Version: 2022-11-28", path],
                                    timeout=10, include_status=True)
            head, body = output.replace("\r\n", "\n").split("\n\n", 1)
            lines = head.splitlines()
            if not lines[0].startswith("HTTP/"):
                raise ValueError
            status = int(lines[0].split()[1])
            if code and status < 400:
                raise ValueError
            headers = dict((key.lower(), value.strip()) for key, value in
                           (line.split(":", 1) for line in lines[1:]))
            return status, headers, json.loads(body) if status == 200 else None
        except Exception:
            # Neither gh stderr nor its response body belongs in events/state.
            raise Unknown("gh_failed") from None

class Colima:
    def __init__(self, execute, settings=None):
        self.execute = execute
        self.settings = settings or Settings()
        self.units = self.settings.units
        self.binary = "/opt/homebrew/bin/colima"

    def guest(self, command):
        # The only route into the guest; tests inject execute or the whole adapter.
        return self.execute([self.binary, "ssh", "--"] + command)

    def inspect(self):
        script = ('pids=$(pgrep -x Runner.Worker); rc=$?; '
                  '[ "$rc" -le 1 ] || exit "$rc"; '
                  'if [ -z "$pids" ]; then printf "0\\n"; '
                  'else printf "%s\\n" "$pids" | wc -l; fi')
        try:
            worker = int(self.guest(["sh", "-c", script]).strip())
            services = self.guest(["systemctl", "show", "--property=ActiveState", "--value", *self.units])
            states = [line.strip() for line in services.splitlines() if line.strip()]
            if worker < 0 or len(states) != self.settings.runner_count:
                raise ValueError
            return worker, states
        except Exception:
            raise Unknown("guest_inspection_failed") from None

    def service(self, action):
        if action not in ("stop", "start"):
            raise ValueError("invalid_service_action")
        self.guest(["sudo", "-n", "systemctl", action, *self.units])

    def running(self):
        try:
            output = self.execute([self.binary, "list", "--json"])
            try:
                profiles = json.loads(output)
            except json.JSONDecodeError:
                profiles = [json.loads(line) for line in output.splitlines() if line.strip()]
            if isinstance(profiles, dict):
                profiles = [profiles]
            profile = next(p for p in profiles if p.get("name", p.get("profile")) == "default")
            status = profile["status"].lower()
            if status not in ("running", "stopped"):
                raise ValueError
            return status == "running"
        except Exception:
            raise Unknown("vm_status_unknown") from None

    def start(self):
        self.execute([self.binary, "start"])

    def stop(self):
        self.execute([self.binary, "stop"])

class FileLock:
    def __init__(self, path=DATA / "controller.lock"):
        self.path = path
        self.fd = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            self.fd = None
            raise Unknown("controller_already_running") from None
        return self

    def __exit__(self, *args):
        # Close only: explicit LOCK_UN would also unlock a surviving child's fd.
        os.close(self.fd)
        self.fd = None
