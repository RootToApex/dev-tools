import json
import os
import random
import runpy
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from colima_ondemand.api import Unknown
from colima_ondemand.runtime import Process, Colima, FileLock, attach_budget
from colima_ondemand.config import Settings
from colima_ondemand.api import GitHub
from colima_ondemand.events import Events, collect, day, finish, report
from colima_ondemand.cli import main as cli_main
from tests.test_controller import API, VM, Clock
from colima_ondemand.core import Controller


class RuntimeTests(unittest.TestCase):
    def test_service_names_follow_each_runner_registration(self):
        expected = tuple('actions.runner.RootToApex-' + repo + '.node-' + str(n) + '.service'
                         for n, repo in enumerate(
                             ['sample-app-1'] * 3 + ['sample-app-2'] * 4, 1))
        self.assertEqual(Settings(runner_count=7).units, expected)

    def setUp(self):
        for target in ("subprocess.Popen", "socket.create_connection", "socket.socket.connect"):
            guard = patch(target, side_effect=AssertionError("external call forbidden"))
            guard.start()
            self.addCleanup(guard.stop)
        self.tmp = tempfile.TemporaryDirectory(dir="tests")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)

    def test_s08_flock_single_owner_and_stable_inode(self):
        path = self.path / "controller.lock"
        with FileLock(path) as first:
            inode = path.stat().st_ino
            with self.assertRaises(Unknown):
                with FileLock(path):
                    pass
            self.assertGreaterEqual(first.fd, 0)
        with FileLock(path):
            self.assertEqual(inode, path.stat().st_ino)

    def test_surviving_child_descriptor_keeps_lock_after_owner_close(self):
        path = self.path / "controller.lock"
        with FileLock(path) as owner:
            child_fd = os.dup(owner.fd)
        try:
            with self.assertRaises(Unknown):
                with FileLock(path):
                    pass
        finally:
            os.close(child_fd)
        with FileLock(path):
            pass

    def test_restart_resets_idle_and_pins_before_service_recovery(self):
        path = self.path / "state.json"
        path.write_text('{"state":"DRAINING","seen":[[1,1,1]]}')
        vm, clock = VM(), Clock()
        vm.services = False
        controller = Controller(API(), vm, clock, lambda event: None)
        runpy.run_path("controller.py")["restore"](controller, path)
        self.assertTrue(controller.pinned)
        self.assertIsNone(controller.idle_since)
        controller.tick()
        self.assertTrue(vm.services)
        self.assertNotIn("stop", vm.calls)

    def test_restart_preserves_pin_kind_and_start_exhaustion(self):
        restore = runpy.run_path("controller.py")["restore"]
        for manual, exhausted in ((False, False), (True, False), (False, True)):
            with self.subTest(manual=manual, exhausted=exhausted):
                clock, vm, api = Clock(), VM(), API()
                first = Controller(api, vm, clock, lambda event: None)
                if manual:
                    first.command("pin-on")
                else:
                    first.pin()
                first.start_exhausted = exhausted
                path = self.path / "state.json"
                path.write_text(json.dumps(first.command("status")))
                second = Controller(api, vm, clock, lambda event: None)
                restore(second, path)
                self.assertEqual(second.manual_pinned, manual)
                self.assertEqual(second.start_exhausted, exhausted)
                second.tick()  # Restore services before counting successful cycles.
                second.tick()
                self.assertTrue(second.pinned)
                second.tick()
                self.assertEqual(second.pinned, manual or exhausted)
                self.assertNotIn("stop", vm.calls)

    def test_legacy_restart_pin_requires_explicit_unpin(self):
        path = self.path / "state.json"
        path.write_text('{"state":"PIN_ON","pinned":true}')
        controller = Controller(API(), VM(), Clock(), lambda event: None)
        runpy.run_path("controller.py")["restore"](controller, path)
        for _ in range(4):
            controller.tick()
        self.assertTrue(controller.pinned)
        self.assertTrue(controller.manual_pinned)

    def test_rate_budget_and_backoff_survive_restart(self):
        clock = Clock()
        path = self.path / "api-budget.json"
        first = GitHub(lambda path: (429, {"Retry-After": "600"}, {}), clock)
        attach_budget(first, path, clock)
        with self.assertRaises(Unknown):
            first.snapshot()
        transport = Mock()
        second = GitHub(transport, clock)
        attach_budget(second, path, clock)
        with self.assertRaises(Unknown):
            second.snapshot()
        transport.assert_not_called()
        self.assertEqual(len(second.requests), 1)

    def test_process_timeout_180_and_child_inherits_lock(self):
        child = Mock()
        child.communicate.side_effect = [subprocess.TimeoutExpired("redacted", 180), ("", "")]
        factory = Mock(return_value=child)
        killer = Mock()
        process = Process(42, popen=factory, kill_group=killer)
        with self.assertRaisesRegex(Unknown, "command_timeout"):
            process.run(["colima", "stop"])
        self.assertEqual(factory.call_args.kwargs["pass_fds"], (42,))
        self.assertTrue(factory.call_args.kwargs["start_new_session"])
        self.assertEqual(child.communicate.call_args_list[0].kwargs["timeout"], 180)
        killer.assert_called_once()

    def test_guest_adapter_exact_units_and_worker(self):
        execute = Mock(side_effect=["0\n", "inactive\ninactive\ninactive\n", "", ""])
        vm = Colima(execute)
        self.assertEqual(vm.inspect(), (0, ["inactive"] * 3))
        vm.service("stop")
        vm.service("start")
        for call in execute.call_args_list:
            self.assertEqual(call.args[0][:3], ["/opt/homebrew/bin/colima", "ssh", "--"])
        self.assertEqual(execute.call_args_list[-2].args[0][-3:], list(Settings().units))
        self.assertIn("stop", execute.call_args_list[-2].args[0])

    def test_gh_included_response_uses_existing_login(self):
        child = Mock(returncode=0)
        child.communicate.return_value = ('HTTP/2.0 200 OK\r\nX-RateLimit-Remaining: 4000\r\n\r\n{"total_count":0,"workflow_runs":[]}', None)
        factory = Mock(return_value=child)
        process = Process(42, popen=factory)
        status, headers, data = process.github_api("/repos/RootToApex/sample-app-2/actions/runs")
        self.assertEqual(status, 200)
        self.assertEqual(headers["x-ratelimit-remaining"], "4000")
        self.assertEqual(data["total_count"], 0)
        args = factory.call_args.args[0]
        self.assertEqual(args[:2], ["/opt/homebrew/bin/gh", "api"])
        self.assertIn("--include", args)
        self.assertIn("github.com", args)

    def test_gh_missing_login_and_timeout_are_redacted(self):
        for result in ("not logged in", "", "HTTP/2.0 200 OK\n\ninvalid"):
            with self.subTest(result=result):
                child = Mock(returncode=1)
                child.communicate.return_value = (result, None)
                process = Process(42, popen=Mock(return_value=child))
                with self.assertRaisesRegex(Unknown, "gh_failed"):
                    process.github_api("/repos/RootToApex/sample-app-2/actions/runs")
        process = Process(42, popen=Mock(side_effect=FileNotFoundError("private detail")))
        with self.assertRaisesRegex(Unknown, "gh_failed"):
            process.github_api("/repos/RootToApex/sample-app-2/actions/runs")
        child = Mock()
        child.communicate.side_effect = [subprocess.TimeoutExpired("redacted", 10), ("", None)]
        killer = Mock()
        process = Process(42, popen=Mock(return_value=child), kill_group=killer)
        with self.assertRaisesRegex(Unknown, "gh_failed"):
            process.github_api("/repos/RootToApex/sample-app-2/actions/runs")
        self.assertEqual(child.communicate.call_args_list[0].kwargs["timeout"], 10)
        killer.assert_called_once()

    def test_gh_failure_keeps_off_or_running_vm_safe(self):
        for running in (False, True):
            for status in (None, 401, 403, 429, 500):
                with self.subTest(running=running, status=status):
                    output = "not logged in" if status is None else (
                        "HTTP/2.0 " + str(status) + " Failure\nRetry-After: 120\n\n{}")
                    child = Mock(returncode=1)
                    child.communicate.return_value = (output, None)
                    factory = Mock(return_value=child)
                    process = Process(42, popen=factory)
                    clock, vm = Clock(), VM()
                    vm.on = running
                    vm.services = False
                    events = []
                    api = GitHub(process.github_api, clock)
                    controller = Controller(api, vm, clock, events.append)
                    for _ in range(12):
                        controller.tick()
                        clock.sleep(30)
                    self.assertEqual(vm.on, running)
                    self.assertNotIn("start", vm.calls)
                    self.assertNotIn("stop", vm.calls)
                    self.assertTrue(controller.pinned)
                    if running:
                        self.assertTrue(vm.services)
                    expected = "gh_failed" if status is None else "http_" + str(status)
                    self.assertTrue(any(e.get("error") == expected for e in events))
                    self.assertNotIn("not logged in", json.dumps(events))
                    if status in (403, 429):
                        self.assertLess(factory.call_count, 12)

    def test_final_gh_failure_restores_drained_services_without_stopping(self):
        vm, clock, api = VM(), Clock(), API()
        controller = Controller(api, vm, clock, lambda event: None)
        controller.tick()
        for _ in range(9):
            clock.sleep(30)
            controller.tick()
        clock.sleep(30)
        api.values = [api.value, Unknown("gh_failed")]
        controller.tick()
        self.assertIn("services_stop", vm.calls)
        self.assertTrue(vm.services)
        self.assertNotIn("stop", vm.calls)
        self.assertTrue(controller.pinned)

    def test_config_defaults_and_invalid_values(self):
        path = self.path / "config.json"
        settings = Settings.load(path)
        self.assertEqual((settings.runner_count, settings.runner_prefix, settings.gh_path),
                         (3, "node-", "/opt/homebrew/bin/gh"))
        for value in ({"runner_count": 0}, {"runner_count": -1}, {"runner_count": True},
                      {"runner_count": "4"}, {"runner_prefix": ""},
                      {"runner_prefix": "node-;"}, {"gh_path": "gh"}):
            with self.subTest(value=value):
                path.write_text(json.dumps(value))
                with self.assertRaisesRegex(Unknown, "invalid_config"):
                    Settings.load(path)

    def test_configured_units_and_missing_service_for_four_and_six(self):
        for count in (4, 6):
            with self.subTest(count=count):
                path = self.path / "config.json"
                path.write_text(json.dumps({"runner_count": count, "runner_prefix": "ci-", "gh_path": "/fake/gh"}))
                settings = Settings.load(path)
                execute = Mock(side_effect=["0\n", "active\n" * count, "", "0\n", "active\n" * (count - 1)])
                vm = Colima(execute, settings)
                self.assertEqual(vm.inspect(), (0, ["active"] * count))
                vm.service("start")
                args = execute.call_args.args[0]
                self.assertEqual(args[-count:], list(settings.units))
                self.assertTrue(settings.units[-1].endswith("ci-" + str(count) + ".service"))
                with self.assertRaisesRegex(Unknown, "guest_inspection_failed"):
                    vm.inspect()

    def test_s10_midnight_summary_and_fourteen_day_report(self):
        clock = Clock()
        # 2026-10-23 23:59:50 Asia/Seoul
        clock.epoch = 1792767590
        log = Events(self.path, clock)
        log({"event": "snapshot", "known": True, "running": True})
        clock.sleep(20)
        log({"event": "snapshot", "known": True, "running": False})
        log({"event": "start_completed", "boot_seconds": 17})
        log({"event": "target_job"})
        log({"event": "target_job"})
        log({"event": "first_job", "cold": True, "delay_seconds": 91})
        result = report(self.path, 14, clock.time())
        self.assertEqual(result["starts"], 1)
        self.assertEqual(result["cold_first_job_ratio"], 0.5)
        self.assertEqual(result["first_job_p90"], 91)
        self.assertEqual(result["over_90"], 1)
        summaries = sorted(self.path.glob("summary-*.json"))
        self.assertEqual(len(summaries), 2)
        self.assertEqual(json.loads(summaries[0].read_text())["on_seconds"], 10)

    def test_event_whitelist_does_not_log_secret_fields(self):
        clock = Clock()
        log = Events(self.path, clock)
        log({"event": "snapshot", "known": True, "running": True,
             "Authorization": "fixture-private", "token": "fixture-private",
             "body": "fixture-private", "argv": ["fixture-private"]})
        text = next(self.path.glob("events-*.jsonl")).read_text()
        self.assertNotIn("fixture-private", text)

    def test_missing_log_interval_is_unknown(self):
        clock = Clock()
        log = Events(self.path, clock)
        log({"event": "snapshot", "known": True, "running": True})
        clock.sleep(3600)
        log({"event": "snapshot", "known": True, "running": True})
        self.assertEqual(report(self.path, 14, clock.time())["unknown_seconds"], 3600)

    def test_cold_ratio_attributes_both_counts_to_first_seen_day(self):
        clock = Clock()
        clock.epoch = 1792767590
        log = Events(self.path, clock)
        log({"event": "target_job", "target_day": "2026-10-23"})
        clock.sleep(20)
        log({"event": "first_job", "cold": True, "delay_seconds": 20, "target_day": "2026-10-23"})
        daily = report(self.path, 14, clock.time())["daily"]
        self.assertEqual(daily["2026-10-23"]["cold_first_job_ratio"], 1)

    def assert_summaries_match_full_recount(self):
        """Every summary equals a recount of the whole log; malformed lines are counted per file."""
        days, _ = collect(self.path)
        expected = {}
        for date, value in days.items():
            path = self.path / ("events-" + date + ".jsonl")
            lines = path.read_text().splitlines() if path.exists() else []
            expected[date] = dict(finish(value), malformed_events=lines.count("broken"))
        actual = {path.stem[len("summary-"):]: json.loads(path.read_text())
                  for path in self.path.glob("summary-*.json")}
        self.assertEqual(actual, expected)

    def test_event_write_does_not_open_unaffected_days(self):
        clock = Clock()
        log = Events(self.path, clock)
        for _ in range(10):
            log({"event": "snapshot", "known": True, "running": True})
            clock.sleep(86400)
        opened, original = [], Path.open

        def spy(path, *args, **kwargs):
            opened.append(path.name)
            return original(path, *args, **kwargs)

        for value in ({"event": "cycle"}, {"event": "snapshot", "known": True, "running": True}):
            opened.clear()
            with patch.object(Path, "open", spy):
                log(value)
            # Today, the day holding the previous state, and the day that state continues from.
            newest = sorted(path.name for path in self.path.glob("events-*.jsonl"))[-3:]
            self.assertEqual(sorted(opened), newest)
        self.assert_summaries_match_full_recount()

    def test_summaries_match_full_recount_in_boundary_cases(self):
        on = {"event": "snapshot", "known": True, "running": True}
        first = {"event": "first_job", "cold": True, "delay_seconds": 95}
        near_midnight = 1792767590  # 2026-10-23 23:59:50 Asia/Seoul
        cases = {
            "midnight": [(0, on), (5, {"event": "cycle"}), (20, on), (50, on)],
            "quiet_day_between": [(0, on), (30, {"event": "cycle"}), (86400, {"event": "cycle"}), (86430, on)],
            "resumed_after_days": [(0, on), (6 * 86400, {"event": "cycle"}), (6 * 86400 + 1, on)],
            "job_waited_for_days": [(0, {"event": "target_job", "target_day": "2026-10-23"})]
                + [(n * 86400, on) for n in range(1, 7)]
                + [(6 * 86400 + 9, dict(first, target_day="2026-10-23")), (6 * 86400 + 30, on)],
            "clock_back_over_midnight": [(0, on), (20, on), (2, on), (4, dict(first, target_day="2026-10-24")),
                                         (30, on), (86400, on), (2 * 86400, on)],
            "clock_back_days": [(n * 86400, on) for n in range(5)] + [(86400 + 30, on), (86400 + 60, on)],
        }
        for name, steps in cases.items():
            with self.subTest(name=name):
                for path in self.path.glob("*-*.json*"):
                    path.unlink()
                clock = Clock()
                log = Events(self.path, clock)
                for offset, value in steps:
                    clock.epoch = near_midnight + offset
                    log(value)
                    self.assert_summaries_match_full_recount()

    def test_summaries_match_full_recount_in_random_sequences(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                for path in self.path.glob("*-*.json*"):
                    path.unlink()
                rng = random.Random(seed)
                clock = Clock()
                log = Events(self.path, clock)
                for _ in range(40):
                    clock.epoch += rng.choice((1, 30, 30, 30, 20000, 86400, 86400, 4 * 86400, -30, -20000, -3 * 86400))
                    age = rng.choice((0, 0, 1, 1, 9, -1))
                    target = day(clock.time() - age * 86400)
                    log(rng.choice((
                        {"event": "cycle"},
                        {"event": "snapshot", "known": True, "running": True},
                        {"event": "snapshot", "known": True, "running": False},
                        {"event": "error", "error": "gh_failed"},
                        {"event": "start_completed", "boot_seconds": 17},
                        {"event": "target_job", "target_day": target},
                        {"event": "first_job", "cold": True, "delay_seconds": rng.randrange(200), "target_day": target})))
                    self.assert_summaries_match_full_recount()
                    if rng.random() < 0.1:
                        with (self.path / ("events-" + day(clock.time()) + ".jsonl")).open("a") as stream:
                            stream.write("broken\n")
                        log({"event": "cycle"})
                        self.assert_summaries_match_full_recount()

    def test_malformed_lines_are_per_day_in_summary_and_total_in_report(self):
        clock = Clock()
        log = Events(self.path, clock)
        for broken in (2, 0, 1):
            log({"event": "snapshot", "known": True, "running": True})
            with (self.path / ("events-" + day(clock.time()) + ".jsonl")).open("a") as stream:
                stream.write("broken\n" * broken)
            log({"event": "cycle"})
            clock.sleep(86400)
        counts = [json.loads(path.read_text())["malformed_events"]
                  for path in sorted(self.path.glob("summary-*.json"))]
        self.assertEqual(counts, [2, 0, 1])
        self.assertEqual(report(self.path, 14, clock.time())["malformed_events"], 3)

    def test_cli_quiesce_waits_for_ack_and_rejects_error(self):
        client = Mock()
        client.recv.return_value = b'{"error":"control_failed"}\n'
        context = Mock()
        context.__enter__ = Mock(return_value=client)
        context.__exit__ = Mock(return_value=False)
        with patch("colima_ondemand.cli.socket.socket", return_value=context), patch("builtins.print"):
            with self.assertRaises(SystemExit):
                cli_main(["quiesce"])
        client.sendall.assert_called_once_with(b"quiesce\n")
        client.recv.assert_called_once()
