import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from colima_ondemand.core import Controller
from colima_ondemand.api import GitHub, Unknown, ROOT
from colima_ondemand.config import Settings


class Clock:
    def __init__(self):
        self.now = 0
        self.epoch = 1792681200

    def monotonic(self):
        return self.now

    def time(self):
        return self.epoch + self.now

    def sleep(self, seconds):
        self.now += seconds


def snapshot(q=0, i=0, jobs=None):
    return {"q": q, "i": i, "jobs": jobs or [], "rate_remaining": 4000}


class API:
    def __init__(self):
        self.value = snapshot()
        self.values = []

    def snapshot(self):
        value = self.values.pop(0) if self.values else self.value
        if isinstance(value, Exception):
            raise value
        return value


class VM:
    def __init__(self):
        self.settings = Settings()
        self.on = True
        self.worker = 0
        self.services = True
        self.calls = []
        self.start_failures = 0
        self.stop_error = False
        self.hook = lambda: None

    def running(self):
        return self.on

    def inspect(self):
        self.calls.append("inspect")
        return self.worker, ["active" if self.services else "inactive"] * self.settings.runner_count

    def service(self, action):
        self.calls.append("services_" + action)
        self.services = action == "start"

    def start(self):
        self.calls.append("start")
        if self.start_failures:
            self.start_failures -= 1
            raise Unknown("start_failed")
        self.on = True

    def stop(self):
        self.calls.append("stop")
        if self.stop_error:
            raise Unknown("stop_timeout")
        self.on = False
        self.hook()


class Scenarios(unittest.TestCase):
    def setUp(self):
        self.guards = [patch.object(subprocess, "Popen", side_effect=AssertionError("real process")),
                       patch.object(socket, "create_connection", side_effect=AssertionError("network")),
                       patch.object(socket.socket, "connect", side_effect=AssertionError("network"))]
        for guard in self.guards:
            guard.start()
            self.addCleanup(guard.stop)
        self.clock, self.api, self.vm = Clock(), API(), VM()
        self.events = []
        self.c = Controller(self.api, self.vm, self.clock, self.events.append)

    def idle(self):
        self.c.tick()
        self.advance(300)
        self.c.tick()

    def advance(self, seconds):
        while seconds > 30:
            self.clock.sleep(30)
            self.c.tick()
            seconds -= 30
        self.clock.sleep(seconds)

    def test_s01_queued_and_followup_start_once(self):
        self.vm.on = False
        self.api.value = snapshot(2)
        self.c.tick()
        self.c.tick()
        self.assertEqual(self.vm.calls.count("start"), 1)
        self.assertEqual(self.c.state, "ACTIVE")

    def test_s02_no_target_demand_stays_off(self):
        self.vm.on = False
        self.c.tick()
        self.assertNotIn("start", self.vm.calls)

    def test_s03_incomplete_resets_idle_and_pins(self):
        self.c.tick()
        self.clock.sleep(300)
        self.api.value = Unknown("incomplete")
        self.c.tick()
        self.assertEqual(self.c.state, "PIN_ON")
        self.assertNotIn("stop", self.vm.calls)

    def test_s04_worker_or_progress_prevents_service_stop(self):
        for worker, progress in [(1, 0), (0, 1)]:
            self.vm.worker = worker
            self.api.value = snapshot(i=progress)
            self.idle()
        self.assertNotIn("services_stop", self.vm.calls)

    def test_s05_boundary_and_order(self):
        self.c.tick()
        self.advance(299)
        self.c.tick()
        self.assertNotIn("stop", self.vm.calls)
        self.clock.sleep(1)
        self.c.tick()
        self.assertEqual(self.vm.calls[-5:], ["inspect", "services_stop", "inspect", "inspect", "stop"])
        self.assertEqual(self.c.state, "OFF")

    def test_s06a_new_queue_before_stop_restores_services(self):
        self.c.tick()
        self.advance(300)
        self.api.values = [snapshot(), snapshot(1)]
        self.c.tick()
        self.assertNotIn("stop", self.vm.calls)
        self.assertTrue(self.vm.services)

    def test_s06b_queue_during_stop_restarts_after_completion(self):
        self.vm.hook = lambda: setattr(self.api, "value", snapshot(1))
        self.idle()
        self.assertLess(self.vm.calls.index("stop"), self.vm.calls.index("start"))
        self.assertTrue(self.vm.on)

    def test_s07_start_retries_are_bounded(self):
        self.vm.on = False
        self.vm.start_failures = 10
        self.api.value = snapshot(1)
        self.c.tick()
        self.assertEqual(self.vm.calls.count("start"), 3)
        self.assertEqual(self.clock.now, 150)
        self.assertEqual(self.c.state, "PIN_ON")

    def test_s08_overlapping_tick_is_rejected(self):
        self.c.cycle_lock.acquire()
        try:
            self.assertFalse(self.c.tick())
            self.assertEqual(self.vm.calls, [])
        finally:
            self.c.cycle_lock.release()

    def test_s09_api_unknown_off_stays_off_and_stop_not_retried(self):
        self.vm.on = False
        self.api.value = Unknown("gh_failed")
        self.c.tick()
        self.assertFalse(self.vm.on)
        self.assertEqual(self.c.state, "PIN_ON")
        self.c.command("unpin")
        self.api.value = snapshot()
        self.c.tick()
        self.c.tick()
        self.vm.stop_error = True
        self.idle()
        self.assertEqual(self.vm.calls.count("stop"), 1)
        self.assertEqual(self.c.state, "PIN_ON")

    def test_s10_clock_discontinuity_resets_idle(self):
        self.c.tick()
        self.clock.epoch += 3600
        self.clock.sleep(300)
        self.c.tick()
        self.assertNotIn("stop", self.vm.calls)

    def test_s11_quiesce_and_two_success_unpin(self):
        self.c.command("quiesce")
        self.idle()
        self.assertNotIn("stop", self.vm.calls)
        self.c.command("unpin")
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.api.value = Unknown("api_error")
        self.c.tick()
        self.api.value = snapshot()
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.c.tick()
        self.assertFalse(self.c.pinned)

    def test_transient_error_releases_after_two_successes_then_new_idle(self):
        self.c.tick()
        self.advance(300)
        self.api.value = Unknown("missing_page")
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertIsNone(self.c.idle_since)
        self.assertNotIn("stop", self.vm.calls)
        self.api.value = snapshot()
        self.clock.sleep(30)
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.clock.sleep(30)
        self.c.tick()
        self.assertFalse(self.c.pinned)
        self.assertEqual(self.c.idle_since, self.clock.now)
        self.advance(299)
        self.c.tick()
        self.assertNotIn("stop", self.vm.calls)
        self.clock.sleep(1)
        self.c.tick()
        self.assertEqual(self.vm.calls.count("stop"), 1)

    def test_manual_pin_does_not_release_after_error_and_successes(self):
        self.c.command("pin-on")
        self.api.value = Unknown("missing_page")
        self.c.tick()
        self.api.value = snapshot()
        self.advance(300)
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertNotIn("stop", self.vm.calls)
        self.c.command("unpin")
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.c.tick()
        self.assertFalse(self.c.pinned)

    def test_recurring_errors_keep_pin_and_reset_success_streak(self):
        for _ in range(3):
            self.api.value = Unknown("missing_page")
            self.c.tick()
            self.assertTrue(self.c.pinned)
            self.assertEqual(self.c.good, 0)
            self.api.value = snapshot()
            self.c.tick()
            self.assertTrue(self.c.pinned)
            self.assertEqual(self.c.good, 1)
            self.assertIsNone(self.c.idle_since)
        self.api.value = Unknown("missing_page")
        self.advance(300)
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertNotIn("stop", self.vm.calls)

    def test_final_running_failure_does_not_count_as_success(self):
        self.api.value = Unknown("missing_page")
        self.c.tick()
        self.api.value = snapshot()
        self.c.tick()
        original = self.vm.running
        calls = []
        def fail_final_running():
            calls.append(None)
            if len(calls) == 2:
                raise Unknown("vm_status_unknown")
            return original()
        self.vm.running = fail_final_running
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertEqual(self.c.good, 0)
        self.vm.running = original
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.c.tick()
        self.assertFalse(self.c.pinned)

    def test_start_exhaustion_does_not_automatically_release(self):
        self.vm.on = False
        self.vm.start_failures = 3
        self.api.value = snapshot(1)
        self.c.tick()
        for _ in range(3):
            self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertTrue(self.c.start_exhausted)
        self.assertEqual(self.vm.calls.count("start"), 3)
        self.c.command("unpin")
        self.c.tick()
        self.assertTrue(self.c.start_exhausted)
        self.c.tick()
        self.assertFalse(self.c.start_exhausted)
        self.c.tick()
        self.assertTrue(self.vm.on)

    def test_manual_pin_overrides_pending_automatic_release(self):
        self.api.value = Unknown("missing_page")
        self.c.tick()
        self.api.value = snapshot()
        self.c.tick()
        self.c.command("pin-on")
        for _ in range(3):
            self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertTrue(self.c.command("status")["manual_pinned"])

    def test_snapshot_log_failure_resets_success_streak(self):
        self.api.value = Unknown("missing_page")
        self.c.tick()
        self.api.value = snapshot()
        self.c.tick()
        def fail_snapshot(event):
            if event["event"] == "snapshot":
                raise OSError("log_failed")
            self.events.append(event)
        self.c.emit = fail_snapshot
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertEqual(self.c.good, 0)
        self.c.emit = self.events.append
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.c.tick()
        self.assertFalse(self.c.pinned)

    def test_start_retry_success_is_not_a_complete_success_cycle(self):
        self.vm.on = False
        self.vm.start_failures = 1
        self.api.value = snapshot(1)
        self.c.tick()
        self.assertTrue(self.vm.on)
        self.assertTrue(self.c.pinned)
        self.assertEqual(self.c.good, 0)
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.c.tick()
        self.assertFalse(self.c.pinned)

    def test_unpinned_log_failure_preserves_manual_pin(self):
        self.c.command("pin-on")
        self.c.command("unpin")
        self.c.tick()
        def fail_unpinned(event):
            if event["event"] == "unpinned":
                raise OSError("log_failed")
            self.events.append(event)
        self.c.emit = fail_unpinned
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertTrue(self.c.manual_pinned)
        self.assertEqual(self.c.good, 0)

    def test_worker_after_service_stop_restores_services(self):
        original = self.vm.service
        def change(action):
            original(action)
            if action == "stop":
                self.vm.worker = 1
        self.vm.service = change
        self.idle()
        self.assertNotIn("stop", self.vm.calls)
        self.assertTrue(self.vm.services)

    def test_first_job_over_90_seconds_warns(self):
        self.vm.on = False
        job = {"id": 1, "run_id": 1, "run_attempt": 1, "status": "queued"}
        self.api.value = snapshot(1, jobs=[job])
        self.c.tick()
        self.clock.sleep(91)
        self.c.tick()
        self.assertTrue(any(e["event"] == "first_job_warning" for e in self.events))
        self.api.value = snapshot(i=1, jobs=[dict(job, status="in_progress")])
        self.c.tick()
        event = next(e for e in self.events if e["event"] == "first_job")
        self.assertEqual(event["delay_seconds"], 91)
        self.assertTrue(event["cold"])

    def test_log_failure_pins_without_stop(self):
        def fail(event):
            raise OSError("log_failed")
        self.c.emit = fail
        self.idle()
        self.assertEqual(self.c.state, "PIN_ON")
        self.assertNotIn("stop", self.vm.calls)


class APITests(unittest.TestCase):
    def test_snapshot_uses_configured_repository(self):
        self.assertEqual(ROOT, "/repos/RootToApex/sample-app-2/actions")
        self.responses = self.empty_runs()
        self.api.snapshot()
        self.assertTrue(all(path.startswith("/repos/RootToApex/sample-app-2/actions/")
                            for path in self.calls))

    def setUp(self):
        for target in ("subprocess.Popen", "socket.create_connection", "socket.socket.connect"):
            guard = patch(target, side_effect=AssertionError("external call forbidden"))
            guard.start()
            self.addCleanup(guard.stop)
        self.clock = Clock()
        self.calls = []
        self.responses = []
        self.api = GitHub(self.transport, self.clock)

    def transport(self, path):
        self.calls.append(path)
        return self.responses.pop(0)

    def empty_runs(self):
        return [(200, {}, {"total_count": 0, "workflow_runs": []})] * 5

    def test_labels_all_statuses_latest_attempt_and_dedup(self):
        run = {"id": 7, "run_attempt": 2, "status": "in_progress"}
        self.responses = [(200, {}, {"total_count": 1, "workflow_runs": [run]})] * 5
        labels = ["self-hosted", "Linux"]
        jobs = [{"id": 1, "status": "queued", "labels": labels},
                {"id": 2, "status": "in_progress", "labels": labels},
                {"id": 3, "status": "queued", "labels": ["macOS"]}]
        self.responses += [(200, {}, {"total_count": 3, "jobs": jobs}), (200, {}, run)]
        result = self.api.snapshot()
        self.assertEqual((result["q"], result["i"]), (1, 1))
        self.assertIn("/attempts/2/jobs", self.calls[-2])
        self.assertEqual(len(self.calls), 7)

    def test_pagination_and_duplicate_pages_unknown(self):
        run = {"id": 1, "run_attempt": 1, "status": "queued"}
        self.responses = [(200, {"Link": '<https://api.github.com/repos/RootToApex/sample-app-2/actions/runs?status=queued&per_page=100&page=2>; rel="next"'},
                           {"total_count": 2, "workflow_runs": [run]}),
                          (200, {}, {"total_count": 2, "workflow_runs": [run]})]
        with self.assertRaises(Unknown):
            self.api.snapshot()

    def test_saturation_and_missing_pages_unknown(self):
        for count in (1, 1000):
            self.responses = [(200, {}, {"total_count": count, "workflow_runs": []})]
            with self.assertRaises(Unknown):
                self.api.snapshot()

    def test_missing_page_requires_count_mismatch_without_next_link(self):
        self.responses = [(200, {}, {"total_count": 1, "workflow_runs": []})]
        with self.assertRaisesRegex(Unknown, "^missing_page$"):
            self.api.snapshot()
        self.assertEqual(self.calls, [ROOT + "/runs?status=queued&per_page=100"])

    def test_changed_page_counts_are_page_changed(self):
        link = '<https://api.github.com' + ROOT + '/runs?status=queued&per_page=100&page=2>; rel="next"'
        run = {"id": 1, "run_attempt": 1, "status": "queued"}
        self.responses = [(200, {"Link": link}, {"total_count": 2, "workflow_runs": [run]}),
                          (200, {}, {"total_count": 1, "workflow_runs": []})]
        with self.assertRaisesRegex(Unknown, "^page_changed$"):
            self.api.snapshot()

    def test_attempt_change_unknown(self):
        self.responses = [(200, {}, {"total_count": 1, "workflow_runs": [
            {"id": 1, "run_attempt": n, "status": "queued"}]}) for n in (1, 2, 2, 2, 2)]
        with self.assertRaises(Unknown):
            self.api.snapshot()

    def test_http_errors_retry_after_and_hour_budget(self):
        for status in (401, 403, 429, 500):
            self.api = GitHub(self.transport, self.clock)
            self.responses = [(status, {"Retry-After": "120"}, {})]
            with self.assertRaises(Unknown):
                self.api.snapshot()
            if status in (403, 429):
                count = len(self.calls)
                with self.assertRaises(Unknown):
                    self.api.snapshot()
                self.assertEqual(len(self.calls), count)
        self.api = GitHub(self.transport, self.clock)
        self.api.requests.extend([self.clock.now] * 3500)
        with self.assertRaises(Unknown):
            self.api.snapshot()

    def test_rate_reset_header_defers_until_reset(self):
        self.responses = [(429, {"X-RateLimit-Reset": str(self.clock.time() + 600)}, {})]
        with self.assertRaises(Unknown):
            self.api.snapshot()
        self.clock.sleep(599)
        before = len(self.calls)
        with self.assertRaises(Unknown):
            self.api.snapshot()
        self.assertEqual(len(self.calls), before)
        self.clock.sleep(1)
        self.responses = self.empty_runs()
        self.assertEqual(self.api.snapshot()["q"], 0)

    def test_latest_attempt_changes_during_jobs_query(self):
        run = {"id": 1, "run_attempt": 1, "status": "queued"}
        self.responses = [(200, {}, {"total_count": 1, "workflow_runs": [run]})] + self.empty_runs()[:4]
        self.responses += [(200, {}, {"total_count": 0, "jobs": []}),
                           (200, {}, dict(run, run_attempt=2))]
        with self.assertRaisesRegex(Unknown, "attempt_changed"):
            self.api.snapshot()

    def test_gh_failure_is_unknown(self):
        def fail(path):
            raise Unknown("gh_failed")
        self.api = GitHub(fail, self.clock)
        with self.assertRaisesRegex(Unknown, "gh_failed"):
            self.api.snapshot()

    def test_full_jobs_pagination(self):
        run = {"id": 9, "run_attempt": 3, "status": "queued"}
        self.responses = [(200, {}, {"total_count": 1, "workflow_runs": [run]})] + self.empty_runs()[:4]
        job = {"id": 1, "status": "queued", "labels": ["self-hosted", "Linux"]}
        link = '<https://api.github.com/repos/RootToApex/sample-app-2/actions/runs/9/attempts/3/jobs?per_page=100&page=2>; rel="next"'
        self.responses += [(200, {"Link": link}, {"total_count": 2, "jobs": [job]}),
                           (200, {}, {"total_count": 2, "jobs": [dict(job, id=2)]}),
                           (200, {}, run)]
        self.assertEqual(self.api.snapshot()["q"], 2)


class AdditionalScenarios(unittest.TestCase):
    setUp = Scenarios.setUp

    def test_gh_failure_while_off_never_starts_even_when_pinned(self):
        self.vm.on = False
        self.api.value = Unknown("gh_failed")
        self.c.pin()
        self.c.tick()
        self.c.tick()
        self.assertNotIn("start", self.vm.calls)
        self.assertFalse(self.vm.on)
        self.assertTrue(any(e.get("error") == "gh_failed" for e in self.events))

    def test_runner_counts_four_and_six_start_drain_and_quiesce(self):
        for count in (4, 6):
            with self.subTest(count=count):
                vm, clock, api = VM(), Clock(), API()
                vm.settings = Settings(runner_count=count)
                vm.on = False
                controller = Controller(api, vm, clock, self.events.append)
                api.value = snapshot(1)
                controller.tick()
                self.assertEqual(controller.state, "ACTIVE")
                api.value = snapshot()
                for _ in range(12):
                    clock.sleep(30)
                    controller.tick()
                self.assertFalse(vm.on)
                controller.command("quiesce")
                self.assertTrue(vm.on)
                self.assertTrue(vm.services)

    def test_log_failure_while_off_still_attempts_start(self):
        self.vm.on = False
        def fail(event):
            raise OSError("disk full")
        self.c.emit = fail
        self.c.tick()
        self.assertTrue(self.vm.on)
        self.assertTrue(self.c.pinned)

    def test_vm_status_unknown_still_attempts_start(self):
        self.vm.running = lambda: (_ for _ in ()).throw(Unknown("vm_status_unknown"))
        self.c.tick()
        self.assertIn("start", self.vm.calls)
        self.assertTrue(self.c.pinned)

    def test_slow_guest_poll_is_unknown(self):
        original = self.vm.inspect
        def slow():
            self.clock.sleep(31)
            return original()
        self.vm.inspect = slow
        self.c.tick()
        self.assertTrue(self.c.pinned)
        self.assertNotIn("stop", self.vm.calls)

    def test_exhausted_start_does_not_retry_next_tick(self):
        self.vm.on = False
        self.vm.start_failures = 100
        self.api.value = snapshot(1)
        self.c.tick()
        self.c.tick()
        self.assertEqual(self.vm.calls.count("start"), 3)

    def test_idle_starts_at_completed_observation(self):
        original = self.vm.inspect
        def delayed():
            self.clock.sleep(20)
            return original()
        self.vm.inspect = delayed
        self.c.tick()
        self.assertEqual(self.c.idle_since, 20)

    def test_quiesce_off_ack_requires_vm_and_services_on(self):
        self.vm.on = False
        self.vm.services = False
        status = self.c.command("quiesce")
        self.assertTrue(status["pinned"])
        self.assertTrue(self.vm.on)
        self.assertTrue(self.vm.services)

    def test_error_after_service_stop_restores_and_pins(self):
        self.c.tick()
        for _ in range(9):
            self.clock.sleep(30)
            self.c.tick()
        self.clock.sleep(30)
        self.api.values = [snapshot(), Unknown("http_500")]
        self.c.tick()
        self.assertTrue(self.vm.services)
        self.assertTrue(self.c.pinned)
        self.assertNotIn("stop", self.vm.calls)

    def test_warm_jobs_do_not_pollute_cold_first_job_delay(self):
        job = {"id": 1, "run_id": 1, "run_attempt": 1, "status": "queued"}
        self.api.value = snapshot(1, jobs=[job])
        self.c.tick()
        self.clock.sleep(91)
        self.api.value = snapshot(i=1, jobs=[dict(job, status="in_progress")])
        self.c.tick()
        self.assertFalse(any(e["event"] == "first_job" for e in self.events))

    def test_cancelled_cold_job_does_not_hide_next_first_job(self):
        self.vm.on = False
        job = {"id": 1, "run_id": 1, "run_attempt": 1, "status": "queued"}
        self.api.value = snapshot(1, jobs=[job])
        self.c.tick()
        other = dict(job, id=2)
        self.api.value = snapshot(1, jobs=[other])
        self.c.tick()
        self.api.value = snapshot(i=1, jobs=[dict(other, status="in_progress")])
        self.c.tick()
        self.assertTrue(any(e["event"] == "first_job" and e["cold"] for e in self.events))
