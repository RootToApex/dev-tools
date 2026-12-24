import contextlib
import io
import json
import shlex
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from skill_loop import cli, evaluate as ev, integration as it, llm


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / ".harness-tmp"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bundle = self.root / "bundle with spaces"
        for name in ("target", "other"):
            d = self.bundle / "skills" / name
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text("---\nname: " + name + "\n---\nbody")
            (d / "reference.txt").write_text("reference")
        (self.bundle / "CLAUDE.md").write_text("bundle rules")
        hook = self.bundle / "hooks/skill-gate"
        hook.mkdir(parents=True)
        for name in ("prompt_hint", "pretool_gate", "observe_skill", "stop_check", "report"):
            (hook / (name + ".py")).write_text("# fake")
        self.task = {"id": "t", "split": "val", "prompt": "prompt", "fixture": {"a.txt": "fixture"},
                     "checks": [{"type": "skill_invoked"}]}
        for patcher in (patch.object(it, "TEMP_ROOT", str(self.root)),
                        patch.object(ev, "_git", return_value=SimpleNamespace(returncode=0, stderr=""))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_layout_hooks_and_baseline(self):
        wd = it.setup_workdir(self.task, self.bundle, True)
        self.addCleanup(shutil.rmtree, wd)
        self.assertEqual((wd / "CLAUDE.md").read_text(), "bundle rules")
        self.assertEqual((wd / "a.txt").read_text(), "fixture")
        self.assertEqual((wd / ".claude/skills/target/reference.txt").read_text(), "reference")
        self.assertTrue((wd / ".claude/skills/other/SKILL.md").exists())
        self.assertFalse((wd / ".claude/skills/target-cand").exists())
        settings = json.loads((wd / ".claude/settings.json").read_text())["hooks"]
        expected = {"UserPromptSubmit": "prompt_hint", "PreToolUse": "pretool_gate",
                    "PostToolUse": "observe_skill", "Stop": "stop_check"}
        self.assertEqual(set(settings), set(expected))
        for event, script in expected.items():
            entry = settings[event][0]
            self.assertEqual(shlex.split(entry["hooks"][0]["command"]),
                             ["/usr/bin/python3", str(wd / ".claude/hooks/skill-gate" / (script + ".py"))])
        self.assertNotIn("matcher", settings["PreToolUse"][0])
        self.assertEqual(settings["PostToolUse"][0]["matcher"], "Skill")
        self.assertEqual([c.args[1:] for c in ev._git.call_args_list],
                         [("init", "-q"), ("add", "-A"), ("commit", "-q", "--allow-empty", "-m", "base")])

    def test_missing_tasks_stop_before_any_skill_runs(self):
        data = self.root / "data" / "skills"
        (data / "target").mkdir(parents=True)
        (data / "target" / "tasks.json").write_text(json.dumps({"tasks": [self.task]}))
        with patch.object(it, "skill_dir", lambda name: data / name), \
                patch.object(it, "RUNS", self.root / "runs"), \
                patch.object(it, "run_task") as run:
            with self.assertRaises(SystemExit) as cm:
                it.integration(str(self.bundle), "x", "target,nope-x")
        run.assert_not_called()  # 앞 스킬에 비용을 쓰기 전에 멈춘다
        self.assertIn("nope-x", cm.exception.code)
        self.assertIn("gen-tasks --skill nope-x", cm.exception.code)
        self.assertFalse((self.root / "runs").exists())

    def test_fixture_collision_is_error_without_claude(self):
        task = dict(self.task, fixture={"./CLAUDE.md": "fixture rules"})
        with patch.object(ev.subprocess, "run") as run:
            rec = it.run_task(task, "target", self.bundle)
        run.assert_not_called()
        self.assertEqual(rec["status"], "error")
        self.assertIn("충돌", rec["error"])
        self.assertEqual(task["fixture"]["./CLAUDE.md"], "fixture rules")
        self.assertEqual(list(self.root.glob("skill-loop-*")), [])

    def test_command_state_cleanup_and_judging(self):
        states = []
        def fake(cmd, **kw):
            if cmd[0] == "claude":
                state = kw["env"]["SKILL_GATE_STATE_DIR"]
                states.append(state)
                self.assertTrue(Path(state).is_dir())
                self.assertEqual(Path(state).stat().st_mode & 0o777, 0o700)
                (Path(state) / "events.jsonl").write_text("one\ntwo\n")
                self.assertIn("--setting-sources", cmd)
                self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "project,local")
                self.assertNotIn("--settings", cmd)
                self.assertEqual(cmd[cmd.index("--allowedTools") + 1], ev.ALLOWED_TOOLS)
                self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "acceptEdits")
                self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
                events = [{"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "name": "Skill", "input": {"skill": "target"}}]}},
                    {"type": "result", "result": "done", "total_cost_usd": .2}]
                return SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, events)), stderr="")
            self.assertEqual(kw["env"]["SKILL_GATE_STATE_DIR"], states[-1])
            if "--help" in cmd:
                return SimpleNamespace(returncode=0, stdout="usage --state-dir STATE", stderr="")
            self.assertEqual(cmd[-2:], ["--state-dir", states[-1]])
            return SimpleNamespace(returncode=0, stdout="report output", stderr="")
        task = dict(self.task, checks=self.task["checks"] + [{"type": "llm_judge", "criterion": "criterion"}])
        with patch.object(ev, "git_changed", return_value=set()), \
                patch.object(it.subprocess, "run", side_effect=fake), \
                patch.object(ev, "call_claude", return_value="PASS\nok") as judge:
            first = it.run_task(task, "target", self.bundle, True)
            second = it.run_task(task, "target", self.bundle, True)
        self.assertTrue(first["passed"])
        self.assertTrue(first["skill_invoked"])
        self.assertEqual(first["hook_state"]["files"], [{"path": "events.jsonl", "lines": 2}])
        self.assertEqual(second["hook_state"]["report_stdout"], "report output")
        self.assertNotEqual(*states)
        self.assertEqual([c.kwargs["env"]["SKILL_GATE_STATE_DIR"] for c in judge.call_args_list], states)
        self.assertTrue(all(c.kwargs["setting_sources"] == "project,local" for c in judge.call_args_list))
        self.assertTrue(all(not Path(s).exists() for s in states))

    def test_fingerprint_changes(self):
        home = self.root / "fake-global"
        (home / "skills/a").mkdir(parents=True)
        f = home / "skills/a/SKILL.md"
        f.write_text("a")
        (home / "ignored-secret").write_text("not inspected")
        before = it.global_fingerprint(home)
        self.assertTrue(it.compare_fingerprints(before, it.global_fingerprint(home))["global_untouched"])
        f.write_text("longer")
        after = it.global_fingerprint(home)
        delta = it.compare_fingerprints(before, after)
        self.assertFalse(delta["global_untouched"])
        self.assertEqual(delta["global_differences"][0]["path"], "skills/a/SKILL.md")
        self.assertFalse(any("secret" in r[0] for r in after))
        f.unlink()
        self.assertFalse(it.compare_fingerprints(after, it.global_fingerprint(home))["global_untouched"])

    def test_dry_run_and_summary(self):
        sd = self.root / "tasks"
        sd.mkdir()
        (sd / "tasks.json").write_text(json.dumps({"tasks": [self.task]}))
        with patch.object(it, "global_fingerprint", return_value=[]), \
                patch.object(it, "skill_dir", return_value=sd), patch.object(it, "RUNS", self.root / "runs"), \
                patch.object(it.subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()) as output:
            summary = it.integration(str(self.bundle), "dry", "target", hooks=True, dry_run=True)
        run.assert_not_called()
        command = json.loads(output.getvalue())["command"]
        self.assertIn("--setting-sources", command)
        self.assertTrue(summary["global_untouched"])
        self.assertFalse((self.root / "runs").exists())
        self.assertEqual(list(self.root.glob("skill-loop-*")), [])
        with patch.object(it, "global_fingerprint", side_effect=[[], [("settings.json", 1, 2)]]), \
                patch.object(it, "skill_dir", return_value=sd), patch.object(it, "RUNS", self.root / "runs"), \
                patch.object(it, "run_task", return_value={"status": "inconclusive", "passed": False,
                    "skill_invoked": True, "cost_usd": .5, "hook_state": {"files": [{"path": "log", "lines": 2}]}}):
            summary = it.integration(str(self.bundle), "real", "target", repeat=2, hooks=True)
        stats = summary["skills"]["target"]
        self.assertEqual((stats["inconclusive"], stats["cost_usd"], stats["skill_invoked"]), (2, 1., 2))
        self.assertEqual(stats["hook_state"]["lines"], 4)
        self.assertFalse(summary["global_untouched"])
        dest = next((self.root / "runs").iterdir())
        self.assertEqual(len(json.loads((dest / "target-records.json").read_text())), 2)
        self.assertEqual(json.loads((dest / "summary.json").read_text()), summary)

    def test_cli_defaults_and_options(self):
        with patch.object(it, "integration") as run:
            cli.main(["integration", "--set-dir", str(self.bundle), "--label", "old", "--skills", "target"])
        run.assert_called_once_with(str(self.bundle), "old", "target", 1, False, "opus", False)
        with patch.object(it, "integration") as run:
            cli.main(["integration", "--set-dir", str(self.bundle), "--label", "new", "--skills", "target",
                      "--repeat", "2", "--hooks", "--model", "sonnet", "--dry-run"])
        run.assert_called_once_with(str(self.bundle), "new", "target", 2, True, "sonnet", True)

    def test_judge_isolation_and_default_unchanged(self):
        with patch.object(ev, "call_claude", return_value="PASS\nok") as call:
            self.assertTrue(ev.llm_judge("criterion", "answer", setting_sources=it.SETTING_SOURCES)[0])
        self.assertEqual(call.call_args.kwargs["setting_sources"], "project,local")
        with patch.object(llm.tempfile, "TemporaryDirectory", return_value=contextlib.nullcontext(str(self.root))), \
                patch.object(llm.subprocess, "run", return_value=SimpleNamespace(
                    returncode=0, stdout='{"result":"PASS"}', stderr="")) as run:
            llm.call_claude("p", setting_sources=it.SETTING_SOURCES)
            self.assertIn("--setting-sources", run.call_args.args[0])
            llm.call_claude("p")
            self.assertNotIn("--setting-sources", run.call_args.args[0])

    def test_report_failure_preserved(self):
        with patch.object(it.subprocess, "run", side_effect=OSError("fake report failure")):
            result = it.collect_hook_state(self.root, self.bundle / "report.py", {})
        self.assertIn("fake report failure", result["report_error"])
