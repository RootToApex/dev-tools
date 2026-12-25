import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from skill_loop import cli, evaluate as ev, existing, gen, improve as im, integration as it, llm, merge, util

tempfile.tempdir = str(Path(__file__).resolve().parents[2] / ".harness-tmp")
Path(tempfile.tempdir).mkdir(exist_ok=True)
MD = "---\nname: sl-x\ndescription: d\n---\n본문"


class ImproveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sd = Path(self.tmp.name) / "sl-x"
        (self.sd / "v0").mkdir(parents=True)
        (self.sd / "v0/SKILL.md").write_text(MD)
        self.tasks = [{"id": "t", "split": "train", "prompt": "TRAIN", "checks": []},
                      {"id": "SECRET_ID", "split": "val", "prompt": "VAL_SECRET", "checks": []}]
        (self.sd / "tasks.json").write_text(json.dumps({"theme": "topic", "tasks": self.tasks}))
        self.patcher = patch.object(im, "skill_dir", return_value=self.sd)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.calls, self.prompts = [], []

    def run_loop(self, scores=None, outputs=None, **kwargs):
        scores = scores or {"base": (.1, .1), "v0": (.2, .2), "v1": (.8, .7)}
        outputs = iter(outputs) if outputs is not None else None

        def evaluator(name, ver, split, no_skill=False):
            self.calls.append((ver, split, no_skill, len(self.prompts)))
            tr, va = scores["base" if no_skill else ver]
            records = [{"id": "SECRET_ID", "split": "val", "passed": False, "status": "ok",
                        "evidence": "VAL_EVIDENCE_SECRET"}]
            return {"score_train": tr, "score_val": va, "tasks": records, "path": ver + split}

        def model(prompt, model):
            self.prompts.append(prompt)
            if outputs is not None:
                return next(outputs)
            return json.dumps({"skill_md": MD + "\n수정%d" % len(self.prompts), "summary": "수정 이유", "causes": []})

        return im.improve("sl-x", llm=model, evaluator=evaluator, global_md="", **kwargs)

    def test_train_only_then_one_final_val_and_no_prompt_leak(self):
        h = self.run_loop(max_iters=2, scores={"base": (.1, .1), "v0": (.2, 1), "v1": (.8, .7), "v2": (.6, 1)})
        self.assertEqual(h["best"], "v1")
        self.assertEqual([(v, s, b) for v, s, b, _ in self.calls],
                         [("v0", "all", True), ("v0", "train", False), ("v1", "train", False),
                          ("v2", "train", False), ("v1", "val", False)])
        self.assertEqual(self.calls[-1][3], 2)
        for p in self.prompts:
            for secret in ("SECRET_ID", "VAL_SECRET", "VAL_EVIDENCE_SECRET", "[검증(val)"):
                self.assertNotIn(secret, p)
        self.assertIn("반복 중 train 만 사용, val 은 최종 1회", (self.sd / "report.md").read_text())
        self.assertIn("반복 중 train 만 사용, val 은 최종 1회", h["validation_policy"])

    def test_final_tuple_and_none_keep_adopt_guard(self):
        h = self.run_loop(max_iters=1, scores={"base": (.9, .8), "v0": (.2, 1), "v1": (.8, .8)})
        self.assertEqual(h["best"], "none")
        from skill_loop import adopt
        with patch.object(adopt, "skill_dir", return_value=self.sd):
            with self.assertRaisesRegex(SystemExit, "best=none"):
                adopt.adopt("sl-x")
        h = self.run_loop(max_iters=0, scores={"base": (.1, .8), "v0": (.2, .8)})
        self.assertEqual(h["best"], "v0")

    def test_train_rejections_reach_next_prompt_without_val_scores(self):
        for first, second in ((.4, .3), (.5, .5), (.6, .8), (.8, .8), (.8, .6)):
            with self.subTest(first=first, second=second):
                self.calls.clear(); self.prompts.clear()
                (self.sd / "history.json").unlink(missing_ok=True)
                h = self.run_loop(max_iters=2, candidates=2, scores={
                    "base": (.1, .97), "v0": (.5, .97), "v1": (first, .97),
                    "v1-c2": (second, .97), "v2": (1, .97), "v2-c2": (.1, .97)})
                promoted = ("v1" if first >= second else "v1-c2") if max(first, second) > .5 else "v0"
                expected = ["%s: train %.2f 로 미개선 (수정 이유)" % (ver, score)
                            for ver, score in (("v1", first), ("v1-c2", second)) if ver != promoted]
                self.assertEqual(h["rejected"], expected + ["v2-c2: train 0.10 로 미개선 (수정 이유)"])
                saved = json.loads((self.sd / "history.json").read_text())
                self.assertEqual(saved["rejected"], h["rejected"])
                for reason in expected:
                    self.assertIn(reason, self.prompts[2])
                self.assertEqual(self.prompts[2], self.prompts[3])
                self.assertNotIn("0.97", self.prompts[2])
                self.assertNotIn("val", "\n".join(h["rejected"]))
                if promoted != "v0":
                    self.assertNotIn(promoted + ": train", self.prompts[2])

    def test_previous_rejections_keep_non_val_only_in_prompt(self):
        previous = ["old-format: 거절: 형식 오류", "old-train: train 0.20 로 미개선 (이유)",
                    "old-val: val 0.91 로 미개선 (비공개)", "old-mixed: train 0.30 val 0.92"]
        (self.sd / "history.json").write_text(json.dumps({"rejected": previous}))
        h = self.run_loop(max_iters=1)
        for reason in previous[:2]:
            self.assertIn(reason, self.prompts[0])
        for reason in previous[2:]:
            self.assertNotIn(reason, self.prompts[0])
        self.assertEqual(h["rejected"], previous)

    def test_parse_and_edit_invalid_retry_once_then_reject(self):
        for response in ("not JSON", json.dumps({"skill_md": MD, "summary": "그대로"})):
            self.calls.clear(); self.prompts.clear()
            h = self.run_loop(max_iters=1, outputs=[response, response])
            self.assertEqual(len(self.prompts), 2)
            self.assertIn("거절", self.prompts[1])
            self.assertEqual(h["versions"][-1]["retry_count"], 1)
            self.assertFalse(h["versions"][-1]["accepted"])
            self.assertEqual(h["best"], "v0")
            self.assertEqual([s for _, s, _, _ in self.calls], ["all", "train", "val"])

    def test_retry_can_recover(self):
        good = json.dumps({"skill_md": MD + "\n수정", "summary": "이유"})
        h = self.run_loop(max_iters=1, outputs=["invalid", good])
        self.assertEqual(h["best"], "v1")
        self.assertEqual(h["versions"][-1]["retry_count"], 1)

    def test_candidates_train_winner_and_stable_tie(self):
        for second, expected in ((.9, "v1-c2"), (.8, "v1")):
            self.calls.clear(); self.prompts.clear()
            h = self.run_loop(max_iters=1, candidates=2,
                              scores={"base": (.1, .1), "v0": (.2, .2), "v1": (.8, .7), "v1-c2": (second, .7)})
            self.assertEqual(h["best"], expected)
            self.assertEqual(len(self.prompts), 2)
            self.assertEqual(self.calls[-1][:2], (expected, "val"))
            self.assertEqual(self.prompts[0], self.prompts[1])
            self.assertIn("먼저 생성", h["tie_policy"])

    def test_each_candidate_gets_own_retry(self):
        good = json.dumps({"skill_md": MD + "\n수정", "summary": "이유"})
        h = self.run_loop(max_iters=1, candidates=2, outputs=["invalid", "invalid", "invalid", good],
                          scores={"base": (.1, .1), "v0": (.2, .2), "v1-c2": (.8, .7)})
        self.assertEqual(h["best"], "v1-c2")
        self.assertEqual([v["retry_count"] for v in h["versions"][1:]], [1, 1])

    def test_lessons_off_prompt_unchanged_and_on_adopted_only(self):
        sibling = self.sd.parent / "other"
        sibling.mkdir()
        (sibling / "tasks.json").write_text(json.dumps({"related": ["topic"], "tasks": []}))
        versions = [{"version": "v%d" % i, "parent": "v0", "accepted": True, "note": "참고수정%d" % i,
                     "val": "VAL_SECRET", "causes": [{"why": "VAL_EVIDENCE_SECRET"}]} for i in range(5)]
        versions.append({"version": "v9", "accepted": False, "note": "거절원문"})
        (sibling / "history.json").write_text(json.dumps({"versions": versions, "best": "v4"}))
        self.run_loop(max_iters=1)
        first = self.prompts[-1]
        self.run_loop(max_iters=1, lessons=False)
        self.assertEqual(first, self.prompts[-1])
        self.run_loop(max_iters=1, lessons=True)
        prompt = self.prompts[-1]
        self.assertIn("다른 스킬의 참고 사례, 그대로 옮기지 말 것", prompt)
        self.assertIn("참고수정0", prompt)
        for text in ("거절원문", "VAL_SECRET", "VAL_EVIDENCE_SECRET", "참고수정3"):
            self.assertNotIn(text, prompt)
        self.assertLessEqual(len(im.collect_lessons(self.sd, {"theme": "topic"})), 1500)
        self.assertEqual(im.collect_lessons(self.sd, {}), "")

    def test_lessons_total_bound(self):
        sibling = self.sd.parent / "other"; sibling.mkdir()
        (sibling / "tasks.json").write_text('{"theme":"topic"}')
        (sibling / "history.json").write_text(json.dumps({"versions": [{"parent": "v0", "accepted": True, "note": "가" * 2000}]}))
        self.assertEqual(len(im.collect_lessons(self.sd, {"theme": "topic"})), 1500)

    def test_improve_ledger_and_report(self):
        h = self.run_loop(max_iters=1)
        self.assertEqual(h["call_summary"]["improve"]["calls"], 1)
        r = h["call_ledger"][-1]
        self.assertEqual((r["stage"], r["attempt"], r["success"]), ("improve", 1, True))
        self.assertGreaterEqual(r["elapsed_seconds"], 0)
        self.assertIn("추정 USD", (self.sd / "report.md").read_text())
        self.assertIn("실제 청구액", (self.sd / "report.md").read_text())


class EvidenceTest(unittest.TestCase):
    def test_train_evidence_before_cleanup_val_zero_and_bounds(self):
        events = [{"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "out.txt"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "echo 핵심"}}]}},
            {"type": "result", "result": "답변", "total_cost_usd": .12}]
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            (wd / "out.txt").write_text("ARTIFACT" * 1000)
            p = SimpleNamespace(stdout="\n".join(json.dumps(e) for e in events), returncode=0, stderr="")
            task = {"id": "t", "split": "train", "prompt": "p", "checks": [{"type": "file_contains", "path": "out.txt", "text": "missing"}]}
            with patch.object(ev, "setup_workdir", return_value=wd), patch.object(ev, "git_changed", return_value=set()), \
                    patch.object(ev.subprocess, "run", return_value=p), patch.object(ev.shutil, "rmtree") as cleanup:
                train = ev.run_task(task)
                val = ev.run_task(dict(task, split="val"))
            cleanup.assert_called()
            evidence = train["evidence"]
            self.assertLessEqual(len(evidence), 1500)
            self.assertLess(evidence.index("Read"), evidence.index("Bash"))
            self.assertIn("out.txt", evidence)
            self.assertIn("ARTIFACT", evidence)
            self.assertNotIn("evidence", val)
            val["evidence"] = "VAL_SECRET"
            summary = im.summarize_failures({"tasks": [train] * 20 + [val]})
            self.assertIn("ARTIFACT", summary)
            self.assertLessEqual(len(summary), 6000)
            self.assertNotIn("VAL_SECRET", summary)
            self.assertEqual(im.summarize_failures({"tasks": [val]}, "val"), "")

    def test_no_collect_for_val_even_on_error(self):
        with patch.object(ev, "setup_workdir", side_effect=RuntimeError("fake")):
            result = ev.run_task({"id": "v", "split": "val"})
        self.assertNotIn("evidence", result)


class LedgerTest(unittest.TestCase):
    def test_call_claude_string_cost_failure_and_cleanup(self):
        from skill_loop import ledger
        start = ledger.checkpoint()
        p = SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({"type": "result", "result": "문자열", "total_cost_usd": .25}))
        with patch.object(llm.subprocess, "run", return_value=p) as run:
            result = ledger.invoke("gen", 2, llm.call_claude, "p", "opus")
            cwd = Path(run.call_args.kwargs["cwd"])
        self.assertEqual(result, "문자열")
        self.assertFalse(cwd.exists())
        rows = ledger.since(start)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["stage"], rows[0]["attempt"], rows[0]["estimated_usd"]), ("gen", 2, .25))
        with patch.object(llm.subprocess, "run", side_effect=RuntimeError("fake")):
            with self.assertRaises(RuntimeError):
                ledger.invoke("gen-tasks", 1, llm.call_claude, "p")
        self.assertFalse(ledger.since(start)[-1]["success"])

    def test_evaluate_and_judge_ledger(self):
        from skill_loop import ledger
        start = ledger.checkpoint()
        with tempfile.TemporaryDirectory() as td:
            p = SimpleNamespace(returncode=0, stderr="", stdout='{"type":"result","result":"답변","total_cost_usd":0.3}')
            task = {"id": "t", "split": "train", "prompt": "p", "checks": [{"type": "llm_judge", "criterion": "c"}]}
            with patch.object(ev, "setup_workdir", return_value=Path(td)), patch.object(ev, "git_changed", return_value=set()), \
                    patch.object(ev.subprocess, "run", return_value=p), patch.object(ev, "call_claude", return_value="PASS\nok"):
                r = ev.run_task(task)
        self.assertTrue(r["passed"])
        rows = ledger.since(start)
        self.assertEqual({r["stage"] for r in rows}, {"evaluate", "llm_judge"})
        self.assertEqual(ledger.summarize(rows)["evaluate"]["estimated_usd"], .3)

    def test_failed_model_keeps_available_cost(self):
        from skill_loop import ledger
        start = ledger.checkpoint()
        p = SimpleNamespace(returncode=1, stderr="실패", stdout=json.dumps(
            {"type": "result", "is_error": True, "result": "실패", "total_cost_usd": .15}))
        with patch.object(llm.subprocess, "run", return_value=p):
            with self.assertRaises(RuntimeError):
                ledger.invoke("improve", 1, llm.call_claude, "p")
        row = ledger.since(start)[0]
        self.assertFalse(row["success"])
        self.assertEqual(row["estimated_usd"], .15)

    def test_gen_and_gen_tasks_calls_recorded(self):
        from skill_loop import ledger
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tasks = [{"id": "t%d" % i, "split": "train" if i < 3 else "val", "prompt": "p",
                      "kind": ["trigger", "negative", "overlap", "trigger", "trigger"][i],
                      "checks": [{"type": "delegated"}, {"type": "no_main_edits"}]} for i in range(5)]
            (root / "themes.json").write_text(json.dumps({"themes": [{"id": "topic", "topic": "t", "demand": "d", "quotes": []}]}))
            md = MD.replace("sl-x", "sl-topic")
            fake = lambda *a: json.dumps({"skill_md": md, "tasks": tasks})
            with patch.object(gen, "DATA", root), patch.object(gen, "claude_home", return_value=root / "home"), \
                    patch.object(gen, "skill_dir", side_effect=lambda n: root / n):
                gen.gen("topic", llm=fake)
            sd = root / "sl-topic"
            replies = iter(['{"ids":["topic"]}', json.dumps({"tasks": tasks})])
            with patch.object(existing, "skill_dir", return_value=sd):
                existing.gen_tasks("sl-topic", llm=lambda *a: next(replies), themes=[{"id": "topic", "topic": "t", "demand": "d", "quotes": []}], claude_md="")
            h = json.loads((sd / "history.json").read_text())
            summary = ledger.summarize(h["call_ledger"])
            self.assertEqual(summary["gen"]["calls"], 1)
            self.assertEqual(summary["gen-tasks"]["calls"], 2)


class CliTest(unittest.TestCase):
    def test_candidates_lessons_all_paths_and_defaults(self):
        with patch.object(cli.imp, "improve") as run:
            cli.main(["improve", "--skill", "x"])
            self.assertEqual(run.call_args.kwargs, {"candidates": 1, "lessons": False})
            cli.main(["improve", "--skill", "x", "--candidates", "2", "--lessons"])
            self.assertEqual(run.call_args.kwargs, {"candidates": 2, "lessons": True})
        with patch.object(cli, "pipeline") as run:
            cli.main(["pipeline", "--themes", "a", "--candidates", "2", "--lessons"])
            self.assertEqual(run.call_args.kwargs, {"candidates": 2, "lessons": True})
        with patch.object(cli.ex, "pipeline_existing") as run:
            cli.main(["pipeline-existing", "--skills", "a", "--candidates", "2", "--lessons"])
            self.assertEqual(run.call_args.kwargs, {"candidates": 2, "lessons": True})

    def test_pipeline_forwarding(self):
        with patch.object(cli, "read_themes", return_value={"themes": []}), \
                patch.object(cli, "select_themes", return_value=[{"id": "t"}]), \
                patch.object(cli.gen_mod, "gen", return_value="x"), patch.object(cli.imp, "improve") as run:
            cli.pipeline(ids=["t"], candidates=2, lessons=True)
            run.assert_called_once_with("x", candidates=2, lessons=True)
        with patch.object(existing, "skill_dir", return_value=Path(tempfile.tempdir)), \
                patch.object(existing, "import_skill"), patch.object(existing, "gen_tasks"), \
                patch.object(existing.imp, "improve") as run:
            existing.pipeline_existing(["x"], candidates=2, lessons=True)
            run.assert_called_once_with("x", 3, candidates=2, lessons=True)


class MissingTasksTest(unittest.TestCase):
    """없는 스킬 이름으로 부르면 파이썬 오류 대신 한 줄 안내와 0이 아닌 종료 코드, 그리고 새 파일 없음."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for patcher in (patch.object(util, "DATA", self.root / "data"),
                        patch.object(util, "RUNS", self.root / "runs"),
                        patch.object(ev, "RUNS", self.root / "runs"),
                        patch.object(it, "RUNS", self.root / "runs"),
                        patch.object(cli, "DATA", self.root / "data")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def refusal(self, argv):
        with self.assertRaises(SystemExit) as cm:
            cli.main(argv)
        message = cm.exception.code
        self.assertIsInstance(message, str)  # 문구가 있는 SystemExit 은 종료 코드 1
        self.assertNotIn("\n", message)
        self.assertEqual(list(self.root.iterdir()), [])  # data/·runs/ 가 생기지 않음
        return message

    def assert_task_hint(self, message):
        for part in ("nope-x", "tasks.json", "gen --theme", "import --skill nope-x", "gen-tasks --skill nope-x"):
            self.assertIn(part, message)
        self.assertIn(str(self.root / "data" / "skills" / "nope-x" / "tasks.json"), message)

    def test_evaluate(self):
        self.assert_task_hint(self.refusal(["evaluate", "--skill", "nope-x"]))

    def test_improve(self):
        self.assert_task_hint(self.refusal(["improve", "--skill", "nope-x"]))

    def test_integration(self):
        self.assert_task_hint(self.refusal(
            ["integration", "--set-dir", str(self.root / "bundle"), "--label", "x", "--skills", "nope-x"]))

    def test_pipeline_themes_without_merged_file(self):
        message = self.refusal(["pipeline", "--themes", "a"])
        self.assertIn(str(self.root / "data" / "themes_merged.json"), message)
        self.assertIn("mine", message)


class MissingInputsTest(unittest.TestCase):
    """주제 목록·SKILL.md·없는 주제 id: 파이썬 오류나 조용한 성공 대신 한 줄 안내와 오류 코드, 모델 호출 0, 새 파일 0."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        patchers = [patch.object(mod, "DATA", self.data) for mod in (util, cli, gen, existing, merge)]
        patchers += [patch.object(util, "RUNS", self.root / "runs"), patch.object(ev, "RUNS", self.root / "runs"),
                     patch.dict("os.environ", {"CLAUDE_HOME": str(self.root / "home")})]
        self.spawned = patch("subprocess.run", side_effect=AssertionError("모델·평가기를 부르면 안 됨"))
        patchers.append(self.spawned)
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def tree(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))

    def refusal(self, argv=None, call=None):
        before = self.tree()
        with self.assertRaises(SystemExit) as cm:
            if call:
                call()
            else:
                cli.main(argv)
        message = cm.exception.code
        self.assertIsInstance(message, str)
        self.assertNotIn("\n", message)
        self.assertEqual(self.tree(), before)
        return message

    def skill(self, name="s1", tasks=True, versions=("v0",)):
        sd = self.data / "skills" / name
        for v in versions:
            (sd / v).mkdir(parents=True, exist_ok=True)
            (sd / v / "SKILL.md").write_text(MD, encoding="utf-8")
        sd.mkdir(parents=True, exist_ok=True)
        if tasks:
            (sd / "tasks.json").write_text(json.dumps({"theme": "t", "tasks": [
                {"id": "a", "split": "train", "prompt": "p", "checks": []}]}))
        return sd

    def assert_themes_hint(self, message, path):
        self.assertIn("주제 목록 없음", message)
        self.assertIn(str(path), message)
        self.assertIn("mine", message)

    def test_merge_without_themes(self):
        self.assert_themes_hint(self.refusal(["merge"]), self.data / "themes.json")

    def test_merge_with_missing_src(self):
        src = self.root / "x.json"
        self.assert_themes_hint(self.refusal(call=lambda: merge.merge(src=src)), src)

    def test_gen_without_themes(self):
        self.assert_themes_hint(self.refusal(["gen", "--theme", "x"]), self.data / "themes.json")

    def test_gen_with_missing_themes_path(self):
        src = self.root / "x.json"
        self.assert_themes_hint(self.refusal(call=lambda: gen.gen("x", themes_path=src)), src)

    def test_gen_tasks_without_themes(self):
        self.skill()
        self.assert_themes_hint(self.refusal(["gen-tasks", "--skill", "s1"]), self.data / "themes.json")

    def test_theme_file_order_unchanged(self):
        util.write_json(self.data / "themes.json", {"themes": ["raw"]})
        self.assertEqual(util.read_themes(self.data / "themes_merged.json", self.data / "themes.json"),
                         {"themes": ["raw"]})
        util.write_json(self.data / "themes_merged.json", {"themes": ["merged"]})
        self.assertEqual(util.read_themes(self.data / "themes_merged.json", self.data / "themes.json"),
                         {"themes": ["merged"]})

    def assert_skill_hint(self, message, path, name):
        for part in ("스킬 없음", str(path), "import --skill " + name, "gen --theme", "--version"):
            self.assertIn(part, message)

    def test_gen_tasks_without_imported_skill(self):
        util.write_json(self.data / "themes.json", {"themes": []})
        self.assert_skill_hint(self.refusal(["gen-tasks", "--skill", "none"]),
                               self.data / "skills" / "none" / "v0" / "SKILL.md", "none")

    def test_evaluate_wrong_version(self):
        self.skill()
        self.assert_skill_hint(self.refusal(["evaluate", "--skill", "s1", "--version", "v9"]),
                               self.data / "skills" / "s1" / "v9" / "SKILL.md", "s1")

    def test_evaluate_no_skill_needs_no_skill_md(self):
        sd = self.skill(versions=())
        fake = lambda t, s, m: {"id": t["id"], "split": t["split"], "status": "ok", "passed": True, "cost_usd": 0}
        with patch.object(ev, "skill_dir", return_value=sd):
            r = ev.evaluate("s1", "v0", no_skill=True, runner=fake, out_dir=self.root / "out")
        self.assertEqual(r["version"], "no-skill")

    def test_improve_without_v0_measures_nothing(self):
        self.skill(versions=())
        evaluator = Mock()
        msg = self.refusal(call=lambda: im.improve("s1", evaluator=evaluator))
        self.assertIn("스킬 없음", msg)
        evaluator.assert_not_called()
        self.assert_skill_hint(self.refusal(["improve", "--skill", "s1"]),
                               self.data / "skills" / "s1" / "v0" / "SKILL.md", "s1")

    def pipeline_themes(self, ids="a,b"):
        util.write_json(self.data / "themes_merged.json", {"themes": [
            {"id": "a", "testable": True, "count": 1}, {"id": "b", "testable": True, "count": 2}]})

    def test_pipeline_unknown_ids_stop_before_any_work(self):
        self.pipeline_themes()
        with patch.object(cli.mine_mod, "mine") as mine, patch.object(cli.gen_mod, "gen") as g, \
                patch.object(cli.imp, "improve") as run:
            msg = self.refusal(["pipeline", "--themes", "a, zzz,yyy"])
            for part in ("zzz", "yyy"):
                self.assertIn(part, msg)
            self.assertNotIn("a,", msg.replace("a, zzz", ""))
            mine.assert_not_called(); g.assert_not_called(); run.assert_not_called()

    def test_pipeline_themes_trims_spaces(self):
        self.pipeline_themes()
        with patch.object(cli.mine_mod, "mine") as mine, patch.object(cli.gen_mod, "gen", return_value="x") as g, \
                patch.object(cli.imp, "improve"):
            cli.main(["pipeline", "--themes", "a, b"])
            self.assertEqual([c.args for c in g.call_args_list], [("a",), ("b",)])
            mine.assert_not_called()

    def test_pipeline_themes_without_ids_never_mines(self):
        for value in (",", "", " , "):
            with patch.object(cli.mine_mod, "mine") as mine:
                msg = self.refusal(["pipeline", "--themes", value])
                self.assertIn("--themes", msg)
                mine.assert_not_called()
