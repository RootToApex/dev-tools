import datetime
import threading
from zoneinfo import ZoneInfo

from .api import APIUnavailable, Unknown


class Controller:
    def __init__(self, api, vm, clock, emit):
        self.api, self.vm, self.clock, self.emit = api, vm, clock, emit
        self.runner_count = vm.settings.runner_count
        self.state = "OFF"
        self.pinned = False
        self.manual_pinned = False
        self.unpin_pending = False
        self.good = 0
        self.cycle_failed = False
        self.idle_since = None
        self.last_tick = None
        self.last_wall = None
        self.cycle_lock = threading.Lock()
        self.last = {"q": None, "i": None, "worker": None, "rate_remaining": None}
        self.seen, self.waiting = set(), {}
        self.job_days = {}
        self.cold_key = None
        self.await_cold = False
        self.restore_needed = False
        self.start_exhausted = False

    def event(self, name, **fields):
        self.emit(dict(self.last, event=name, state=self.state, **fields))

    def pin(self, manual=False):
        self.pinned = True
        self.manual_pinned = self.manual_pinned or manual
        self.state = "PIN_ON"
        self.idle_since = None
        self.good = 0
        self.cycle_failed = True

    def best_effort_event(self, name, **fields):
        try:
            self.event(name, **fields)
        except Exception:
            self.pin()

    def observe(self):
        try:
            value = self.api.snapshot()
        except Unknown as error:
            raise APIUnavailable(str(error)) from None
        self.last.update(q=value["q"], i=value["i"], rate_remaining=value["rate_remaining"])
        now = self.clock.monotonic()
        today = datetime.datetime.fromtimestamp(self.clock.time(), ZoneInfo("Asia/Seoul")).date().isoformat()
        present = {(job["run_id"], job["run_attempt"], job["id"]) for job in value["jobs"]
                   if job["status"] in ("queued", "in_progress")}
        for key in list(self.waiting):
            if key not in present:
                del self.waiting[key]
                if key == self.cold_key:
                    self.cold_key = None
                    self.await_cold = True
        for job in value["jobs"]:
            key = (job["run_id"], job["run_attempt"], job["id"])
            if key not in self.seen:
                self.seen.add(key)
                self.job_days[key] = today
                self.event("target_job", target_day=today)
            if job["status"] == "queued" and key not in self.waiting:
                age = 0
                if job.get("created_at"):
                    try:
                        created = datetime.datetime.fromisoformat(job["created_at"].replace("Z", "+00:00")).timestamp()
                        age = max(0, self.clock.time() - created)
                    except (ValueError, TypeError):
                        pass
                self.waiting[key] = [now - age, False, self.job_days.get(key, today)]
            if job["status"] == "queued" and self.await_cold and self.cold_key is None:
                self.cold_key = key
                self.await_cold = False
            if key in self.waiting:
                began, warned, target_day = self.waiting[key]
                delay = max(0, now - began)
                if key == self.cold_key and delay > 90 and not warned:
                    self.event("first_job_warning", delay_seconds=delay)
                    self.waiting[key][1] = True
                if job["status"] == "in_progress":
                    cold = key == self.cold_key
                    self.event("first_job" if cold else "job_started", delay_seconds=delay, cold=cold, target_day=target_day)
                    del self.waiting[key]
                    if cold:
                        self.cold_key = None
        return value

    def start(self, reason):
        if self.start_exhausted:
            self.pin()
            return
        self.idle_since = None
        self.state = "STARTING"
        began = self.clock.monotonic()
        self.best_effort_event("start_requested", reason=reason)
        for attempt, delay in enumerate((0, 30, 120)):
            if delay:
                self.clock.sleep(delay)
            try:
                self.vm.start()
                if not self.vm.running():
                    raise Unknown("start_not_running")
                self.vm.service("start")
                _, services = self.vm.inspect()
                if services != ["active"] * self.runner_count:
                    raise Unknown("services_not_active")
                self.state = "PIN_ON" if self.pinned else "ACTIVE"
                self.await_cold = True
                queued = [key for key in self.waiting]
                if queued:
                    self.cold_key = queued[0]
                    self.await_cold = False
                self.best_effort_event("start_completed", reason=reason, boot_seconds=self.clock.monotonic() - began)
                return
            except Exception:
                self.pin()
                self.best_effort_event("error", error="start_failed", attempt=attempt + 1)
        self.pin()
        self.start_exhausted = True

    def recover(self, reason, allow_start=True):
        self.pin()
        try:
            try:
                running = self.vm.running()
            except Exception:
                running = False
            if not running:
                if allow_start:
                    self.start(reason)
            else:
                self.vm.service("start")
            self.restore_needed = False
        except Exception:
            self.restore_needed = True

    def drain(self):
        self.state = "DRAINING"
        self.event("drain_requested", reason="idle_300_seconds")
        self.restore_needed = True
        self.vm.service("stop")
        worker, services = self.vm.inspect()
        self.last["worker"] = worker
        if worker or services != ["inactive"] * self.runner_count:
            self.vm.service("start")
            self.restore_needed = False
            self.state = "ACTIVE"
            self.idle_since = None
            self.event("drain_cancelled", reason="worker_or_service")
            return
        final = self.observe()
        final_time = self.clock.monotonic()
        if final["q"] or final["i"]:
            self.vm.service("start")
            self.restore_needed = False
            self.state = "ACTIVE"
            self.idle_since = None
            self.event("drain_cancelled", reason="new_demand")
            return
        # Recheck Worker after the potentially slow final API traversal.
        worker, services = self.vm.inspect()
        self.last["worker"] = worker
        if worker or services != ["inactive"] * self.runner_count:
            raise Unknown("drain_changed")
        self.state = "STOPPING"
        self.event("stop_requested", reason="idle_300_seconds")
        if self.clock.monotonic() - final_time > 5:
            raise Unknown("final_check_expired")
        self.vm.stop()  # Exactly one attempt; never force.
        if self.vm.running():
            raise Unknown("stop_not_off")
        self.restore_needed = False
        self.state = "OFF"
        self.idle_since = None
        self.event("stop_completed", reason="idle_300_seconds")
        after = self.observe()
        if after["q"] or after["i"]:
            self.start("demand_after_stop")

    def tick(self):
        if not self.cycle_lock.acquire(blocking=False):
            return False
        try:
            self.cycle_failed = False
            now, wall = self.clock.monotonic(), self.clock.time()
            if self.last_tick is not None:
                elapsed = now - self.last_tick
                if elapsed < 0 or elapsed > 60 or abs(wall - self.last_wall - elapsed) > 5:
                    self.idle_since = None
            self.last_tick, self.last_wall = now, wall
            try:
                self.event("cycle")  # Log health must pass before any stop.
                running = self.vm.running()
                value = self.observe()
                worker, services = self.vm.inspect() if running else (0, [])
                self.last["worker"] = worker
                if self.clock.monotonic() - now > 30:
                    raise Unknown("poll_overrun")
                if running and (services != ["active"] * self.runner_count or self.restore_needed):
                    raise Unknown("services_not_active")
                if self.pinned:
                    self.state = "PIN_ON"
                    self.idle_since = None
                    if not running and not self.start_exhausted:
                        self.start("pin_on")
                elif not running:
                    self.state = "OFF"
                    self.idle_since = None
                    if value["q"] or value["i"]:
                        self.start("demand")
                else:
                    self.state = "ACTIVE"
                    if value["q"] or value["i"] or worker:
                        self.idle_since = None
                    elif self.idle_since is None:
                        self.idle_since = self.clock.monotonic()
                    elif self.clock.monotonic() - self.idle_since >= 300:
                        self.drain()
                running = self.vm.running()
                self.event("snapshot", known=True, running=running)
                if (not self.cycle_failed and (self.unpin_pending or
                        (self.pinned and not self.manual_pinned and not self.start_exhausted))):
                    self.good += 1
                    if self.good >= 2:
                        self.event("unpinned")
                        self.pinned = False
                        self.manual_pinned = False
                        self.start_exhausted = False
                        self.unpin_pending = False
                        self.state = "ACTIVE" if running else "OFF"
                        self.idle_since = (self.clock.monotonic()
                                           if running and not (value["q"] or value["i"] or worker) else None)
            except Exception as error:
                self.pin()
                self.last.update(q=None, i=None, worker=None)
                try:
                    self.event("error", error=str(error) if isinstance(error, Unknown) else "internal_failure")
                except Exception:
                    pass
                self.recover("unknown", allow_start=not isinstance(error, APIUnavailable))
            return True
        finally:
            self.cycle_lock.release()

    def command(self, command):
        if command == "status":
            return dict(self.last, state=self.state, pinned=self.pinned, manual_pinned=self.manual_pinned,
                        unpin_pending=self.unpin_pending, start_exhausted=self.start_exhausted)
        if command == "unpin":
            self.unpin_pending = True
            self.good = 0
        elif command in ("pin-on", "quiesce"):
            self.unpin_pending = False
            self.start_exhausted = False
            self.pin(manual=True)
            self.recover(command)
            if not self.vm.running():
                raise Unknown("quiesce_not_running")
            worker, services = self.vm.inspect()
            if services != ["active"] * self.runner_count:
                raise Unknown("quiesce_services_not_active")
        else:
            raise ValueError("unknown_command")
        return self.command("status")
