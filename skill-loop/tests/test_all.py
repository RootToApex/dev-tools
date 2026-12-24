import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# 모든 시험 산출물을 격리 폴더에 한정한다.
tempfile.tempdir = str(Path(__file__).resolve().parents[2] / ".harness-tmp")
Path(tempfile.tempdir).mkdir(exist_ok=True)

from skill_loop import checks as ck, gen, improve, mine
from skill_loop import evaluate as ev
from skill_loop.stream import parse_stream
from skill_loop.util import changed_lines, extract_json

EVENTS = [
    {"type": "system", "subtype": "init", "skills": ["sl-x", "brainstorming"]},
    {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
        {"type": "tool_use", "name": "Skill", "input": {"skill": "sl-x"}},
        {"type": "tool_use", "name": "Agent", "input": {"model": "sonnet"}}]}},
    {"type": "assistant", "parent_tool_use_id": "t1", "message": {"content": [
        {"type": "tool_use", "name": "Edit", "input": {}}]}},
    {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {}}]}},
    {"type": "result", "result": "안녕하세요 완료했습니다", "total_cost_usd": 0.12,
     "permission_denials": [{"tool_name": "Bash"}]},
]


def parsed():
    return parse_stream([json.dumps(e) for e in EVENTS] + ["not json"])


class StreamTest(unittest.TestCase):
    def test_parse(self):
        p = parsed()
        self.assertEqual(p["skills_invoked"], ["sl-x"])
        self.assertEqual(p["delegated"], 1)
        self.assertEqual(p["main_edits"], 0)  # 서브에이전트 Edit 은 제외
        self.assertEqual(p["sub_tool_counts"], {"Edit": 1})
        self.assertEqual(p["main_tools"]["Bash"], 1)
        self.assertEqual(p["cost"], 0.12)
        self.assertEqual(p["permission_denials"], ["Bash"])


class CheckTest(unittest.TestCase):
    def ctx(self, **kw):
        c = {"parsed": parsed(), "skill": "sl-x", "changed": {"a.py"},
             "contents": lambda p: "hello world" if p == "a.py" else None,
             "judge": lambda c, a: (True, "ok")}
        c.update(kw)
        return c

    def r(self, check, **kw):
        return ck.run_check(check, self.ctx(**kw))[0]

    def test_basic(self):
        self.assertTrue(self.r({"type": "skill_invoked"}))
        self.assertIsNone(self.r({"type": "skill_invoked"}, skill=None))
        self.assertTrue(self.r({"type": "delegated"}))
        self.assertTrue(self.r({"type": "no_main_edits"}))
        self.assertTrue(self.r({"type": "files_changed"}))
        self.assertTrue(self.r({"type": "files_changed", "paths": ["a.py"]}))
        self.assertFalse(self.r({"type": "files_changed", "paths": ["a.py", "b.py"]}))
        self.assertFalse(self.r({"type": "files_unchanged"}))
        self.assertTrue(self.r({"type": "files_unchanged", "paths": ["b.py"]}))
        self.assertTrue(self.r({"type": "file_contains", "path": "a.py", "text": "world"}))
        self.assertFalse(self.r({"type": "file_contains", "path": "z.py", "text": "x"}))
        self.assertTrue(self.r({"type": "max_chars", "n": 100}))
        self.assertFalse(self.r({"type": "max_chars", "n": 3}))
        self.assertTrue(self.r({"type": "answer_regex", "pattern": "완료"}))
        self.assertTrue(self.r({"type": "answer_not_regex", "pattern": "error"}))
        self.assertTrue(self.r({"type": "llm_judge", "criterion": "x"}))

    def test_korean(self):
        self.assertAlmostEqual(ck.korean_ratio("```python\nprint('hello world')\n```\n안녕하세요"), 1.0)
        self.assertLess(ck.korean_ratio("Done. All tests pass 완료"), 0.5)
        self.assertEqual(ck.korean_ratio(""), 0.0)

    def test_validate(self):
        self.assertTrue(ck.validate_check({"type": "bogus"}))
        self.assertFalse(ck.validate_check({"type": "max_chars", "n": 5}))
        self.assertTrue(ck.validate_check({"type": "answer_regex", "pattern": "("}))


class ThemeTest(unittest.TestCase):
    def test_merge(self):
        items = [{"source": "history", "date": "2026-09-0%d" % (i % 9 + 1), "text": "발언%d" % i} for i in range(12)]
        res = [[{"topic": "한글 답변", "demand": "한글로", "indices": [0, 1, 2, 3, 4, 99]}],
               [{"topic": "한글답변", "demand": "한글로", "indices": [5, 6]},
                {"topic": "드문 주제", "demand": "x", "indices": [0, 1]}]]
        t = mine.merge_themes(res, items, min_count=5)
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0]["count"], 7)
        self.assertEqual(len(t[0]["quotes"]), 7)
        self.assertEqual(mine.merge_themes(res, items, min_count=8), [])

    def test_days_not_occurrences(self):
        items = [{"source": "history", "date": "2026-09-01", "text": "a%d" % i} for i in range(10)]
        t = mine.merge_themes([[{"topic": "t", "demand": "d", "indices": list(range(10))}]], items, 5)
        self.assertEqual(t, [])  # 같은 날 10번 = 1일

    def test_parse_and_coverage(self):
        r = mine.parse_chunk_response('```json\n{"themes":[{"topic":"a","demand":"b","indices":[1,2]}]}\n```')
        self.assertEqual(r[0]["indices"], [1, 2])
        ths = [{"id": "a"}, {"id": "b"}]
        mine.parse_coverage('{"a":{"covered_by":"/x/CLAUDE.md","reason":"r"},"b":{"covered_by":null}}', ths)
        self.assertEqual(ths[0]["covered_by"], "/x/CLAUDE.md")
        self.assertIsNone(ths[1]["covered_by"])

    def test_filter(self):
        self.assertTrue(mine.FILTER.search("왜 표를 뺐어"))
        self.assertFalse(mine.FILTER.search("로그인 API 만들어줘"))


class EditLimitTest(unittest.TestCase):
    MD = "---\nname: sl-x\ndescription: d\n---\n" + "\n".join("line%d" % i for i in range(30))

    def test_changed_lines(self):
        self.assertEqual(changed_lines("a\nb\nc", "a\nb\nc"), 0)
        self.assertEqual(changed_lines("a\nb\nc", "a\nX\nc"), 1)
        self.assertEqual(changed_lines("a\nb", "a\nb\nc\nd"), 2)

    def test_check_edit(self):
        ok, _, n = improve.check_edit(self.MD, self.MD.replace("line3", "changed"), "sl-x")
        self.assertTrue(ok)
        big = self.MD.replace("line", "Z")
        ok, why, n = improve.check_edit(self.MD, big, "sl-x")
        self.assertFalse(ok)
        self.assertIn("편집 폭", why)
        self.assertFalse(improve.check_edit(self.MD, self.MD, "sl-x")[0])
        self.assertFalse(improve.check_edit(self.MD, self.MD.replace("sl-x", "other", 1), "sl-x")[0])

    def test_better(self):
        self.assertTrue(improve.better(0.5, 0.0, 0.0, 1.0))
        self.assertTrue(improve.better(0.5, 0.6, 0.5, 0.3))
        self.assertFalse(improve.better(0.5, 0.3, 0.5, 0.3))
        self.assertFalse(improve.better(0.0, 1.0, 0.5, 0.0))


class PromptParseTest(unittest.TestCase):
    def test_gen_parse(self):
        md = "---\nname: sl-x\ndescription: d\n---\n본문"
        tasks = [{"id": "t%d" % i, "split": "train" if i < 3 else "val", "prompt": "p", "fixture": {"a.py": "x"},
                  "checks": [{"type": "answer_korean"}]} for i in range(5)]
        m, t, errs = gen.parse_gen(json.dumps({"skill_md": md, "tasks": tasks}), "sl-x")
        self.assertEqual(errs, [])
        tasks[0]["fixture"] = {"../evil": "x"}
        tasks[1]["checks"] = [{"type": "nope"}]
        self.assertTrue(gen.validate_tasks(tasks))
        self.assertTrue(gen.gen_prompt({"topic": "t", "demand": "d", "quotes": [{"date": "x", "text": "q"}]}, "sl-x"))

    def test_improve_parse_and_prompt(self):
        d = improve.parse_improve(json.dumps({"causes": [{"task": "t1", "class": "Z"}], "skill_md": "x"}))
        self.assertEqual(d["causes"][0]["class"], "?")
        p = improve.improve_prompt("MD", [{"id": "t1", "split": "train", "prompt": "p", "checks": []}], "FAIL", ["v1: 거절"], "G")
        self.assertIn("v1: 거절", p)
        self.assertIn("FAIL", p)

    def test_extract_json(self):
        self.assertEqual(extract_json('앞말 {"a": 1} 뒷말'), {"a": 1})


class EvaluateFakeRunnerTest(unittest.TestCase):
    def test_evaluate_pipeline_with_fake(self):
        import skill_loop.evaluate as e
        td = Path(tempfile.mkdtemp())
        sd = td / "skills" / "sl-x"
        (sd / "v0").mkdir(parents=True)
        (sd / "v0" / "SKILL.md").write_text("x", encoding="utf-8")
        tasks = [{"id": "a", "split": "train", "prompt": "p", "checks": []},
                 {"id": "b", "split": "val", "prompt": "p", "checks": []}]
        fake = lambda t, s, m: {"id": t["id"], "split": t["split"], "status": "ok",
                                "passed": t["id"] == "a", "cost_usd": 0.1}
        old = e.skill_dir
        e.skill_dir = lambda n: sd
        try:
            r = e.evaluate("sl-x", "v0", tasks=tasks, runner=fake, out_dir=td / "runs")
        finally:
            e.skill_dir = old
        self.assertEqual((r["score_train"], r["score_val"], r["score"]), (1.0, 0.0, 0.5))
        self.assertTrue(Path(r["path"]).exists())


if __name__ == "__main__":
    unittest.main()


class MergeTest(unittest.TestCase):
    def test_merge_union_and_select(self):
        from skill_loop import merge as mg
        th = [{"id": "a", "topic": "A", "demand": "d", "count": 2, "dates": ["1", "2"], "occurrences": 2,
               "quotes": [{"date": "1", "text": "x"}], "covered_by": None},
              {"id": "b", "topic": "B", "demand": "d", "count": 2, "dates": ["2", "3"], "occurrences": 2,
               "quotes": [{"date": "2", "text": "x"}, {"date": "3", "text": "y"}], "covered_by": "/r.md"},
              {"id": "c", "topic": "C", "demand": "d", "count": 1, "dates": ["9"], "occurrences": 1,
               "quotes": [], "covered_by": None}]
        out = mg.merge_groups(th, [{"topic": "AB", "ids": ["a", "b"], "testable": True, "reason": "r"}])
        ab = next(t for t in out if t["topic"] == "AB")
        self.assertEqual(ab["count"], 3)          # 날짜 합집합
        self.assertEqual(len(ab["quotes"]), 2)    # 중복 인용 제거
        self.assertEqual(ab["covered_by"], "/r.md")
        c = next(t for t in out if t["id"] == "c")
        self.assertFalse(c["testable"])           # 누락 주제는 미판정=false
        sel = mg.select_themes(out + [dict(ab, id="z", count=99, testable=False)], top=5)
        self.assertEqual([t["id"] for t in sel], [ab["id"]])  # testable 만, covered 여부 무관
        self.assertEqual([t["id"] for t in mg.select_themes(out, ids=["c"])], ["c"])

    def test_gen_prompt_covered(self):
        p = gen.gen_prompt({"topic": "t", "demand": "d", "covered_by": "/r.md", "quotes": []}, "sl-x", "규칙문장")
        self.assertIn("규칙이 있는데 안 지켜진다", p)
        self.assertIn("규칙문장", p)


class FixTest(unittest.TestCase):
    def test_inconclusive_narrow(self):
        f = lambda t: {"check": {"type": t}, "passed": False}
        ok = lambda t: {"check": {"type": t}, "passed": True}
        d = ["Bash"]
        self.assertTrue(ev.is_inconclusive("ok", False, [f("files_changed"), ok("delegated")], d))
        self.assertFalse(ev.is_inconclusive("ok", False, [f("delegated"), f("files_changed")], d))
        self.assertFalse(ev.is_inconclusive("ok", False, [f("files_changed")], []))
        self.assertFalse(ev.is_inconclusive("ok", True, [], d))
        self.assertFalse(ev.is_inconclusive("error", False, [f("file_contains")], d))
        self.assertIn("Bash(git status *)", ev.ALLOWED_TOOLS)

    def test_pick_name(self):
        a = gen.pick_name("표로-답하기", set())
        b = gen.pick_name("시험-돌리기", set())
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("sl-t") and a.isascii())
        self.assertEqual(gen.pick_name("commit-convention", set()), "sl-commit-convention")
        self.assertEqual(gen.pick_name("commit-convention", {"sl-commit-convention"}), "sl-commit-convention-2")


class ImproveFlowTest(unittest.TestCase):
    def run_improve(self, scores, llm_md_edits=1):
        """scores: {'base':(train,val), 'v0':..., 'v1':...}"""
        import skill_loop.improve as im
        td = Path(tempfile.mkdtemp()); sd = td / "sl-x"
        md = "---\nname: sl-x\ndescription: d\n---\n" + "\n".join("l%d" % i for i in range(10))
        (sd / "v0").mkdir(parents=True); (sd / "v0" / "SKILL.md").write_text(md)
        tk = [{"id": "t1", "split": "train", "prompt": "SECRETPROMPT", "checks": []},
              {"id": "v1", "split": "val", "prompt": "VALPROMPT", "checks": []}]
        (sd / "tasks.json").write_text(json.dumps({"tasks": tk}))
        prompts = []

        def evaluator(name, ver, split, no_skill=False):
            tr, va = scores["base" if no_skill else ver]
            mk = lambda i, sp, p: {"id": i, "split": sp, "passed": p, "status": "ok", "skill_invoked": False,
                                   "main_tools": {}, "sub_tools": {}, "delegated": 0, "answer_head": "ANS",
                                   "checks": [{"check": {"type": "answer_regex", "pattern": "SECRETPAT"}, "passed": p, "detail": "d"}]}
            return {"score_train": tr, "score_val": va, "path": "p", "tasks": [mk("t1", "train", tr == 1), mk("v1", "val", va == 1)]}

        def llm(prompt, model):
            prompts.append(prompt)
            new = md.replace("l1", "changed%d" % len(prompts))
            return json.dumps({"causes": [], "summary": "s", "skill_md": new})
        old = im.skill_dir; im.skill_dir = lambda n: sd
        try:
            h = im.improve("sl-x", 2, llm=llm, evaluator=evaluator, global_md="")
        finally:
            im.skill_dir = old
        return h, prompts, sd

    def test_no_early_stop_when_val_fails_and_val_summary_hidden(self):
        h, prompts, _ = self.run_improve({"base": (0.0, 0.5), "v0": (0.5, 0.0), "v1": (1.0, 1.0), "v2": (1.0, 1.0)})
        self.assertEqual(h["best"], "v1")           # train 최고 후보만 마지막에 val 확인
        self.assertEqual(len(prompts), 1)           # train 1.00 이면 생성 중단
        self.assertNotIn("val 과제 v1", prompts[0])
        self.assertNotIn("VALPROMPT", prompts[0])
        self.assertNotIn("[검증(val)", prompts[0])

    def test_baseline_beats_all_gives_none(self):
        h, _, sd = self.run_improve({"base": (0.5, 0.5), "v0": (1.0, 0.0), "v1": (0.5, 0.0), "v2": (0.0, 0.5)})
        self.assertEqual(h["best"], "none")
        rep = (sd / "report.md").read_text()
        self.assertTrue(rep.splitlines()[2].startswith("**결론: 스킬 효과 없음 — 채택 비권장"))

    def test_v0_adopted_only_if_beats_baseline(self):
        h, _, sd = self.run_improve({"base": (0.0, 0.0), "v0": (1.0, 1.0)})
        self.assertEqual(h["best"], "v0")
        self.assertIn("채택 권장", (sd / "report.md").read_text())


class ExistingSkillTest(unittest.TestCase):
    MD = "---\nname: brainstorming\ndescription: d\n---\n본문"

    def test_isolation_settings_and_rename(self):
        s = json.loads(ev.isolation_settings("brainstorming"))
        self.assertEqual(s, {"skillOverrides": {"brainstorming": "off"}})
        self.assertEqual(ev.cand_name("x"), "x-cand")
        r = ev.rename_skill_md(self.MD, "brainstorming-cand")
        self.assertIn("name: brainstorming-cand", r)
        self.assertIn("description: d", r)
        self.assertTrue(r.endswith("본문"))

    def test_existing_branch_in_evaluate(self):
        td = Path(tempfile.mkdtemp()); sd = td / "skills" / "brainstorming"
        (sd / "v0").mkdir(parents=True)
        (sd / "v0" / "SKILL.md").write_text(self.MD, encoding="utf-8")
        (sd / "meta.json").write_text('{"existing": true}')
        calls = []
        fake = lambda t, s, m, **kw: calls.append((s, m is None, kw.get("existing"))) or {
            "id": t["id"], "split": t["split"], "status": "ok", "passed": True, "cost_usd": 0.0}
        tasks = [{"id": "a", "split": "train", "prompt": "p", "checks": []}]
        old = ev.skill_dir; ev.skill_dir = lambda n: sd
        try:
            ev.evaluate("brainstorming", "v0", no_skill=True, tasks=tasks, runner=fake, out_dir=td / "r")
            ev.evaluate("brainstorming", "v0", tasks=tasks, runner=fake, out_dir=td / "r")
        finally:
            ev.skill_dir = old
        self.assertEqual(calls, [("brainstorming", True, True), ("brainstorming", False, True)])

    def test_run_task_candidate_uses_cand_name_and_settings(self):
        import subprocess
        seen = {}
        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            sk = Path(kw["cwd"]) / ".claude" / "skills"
            seen["skills"] = sorted(p.name for p in sk.glob("*"))
            if (sk / "brainstorming-cand").exists():
                seen["md"] = (sk / "brainstorming-cand" / "SKILL.md").read_text()
            class P: stdout = ""; stderr = ""; returncode = 1
            return P()
        old = subprocess.run
        ev.subprocess.run = lambda cmd, **kw: old(cmd, **kw) if cmd[0] == "git" else fake_run(cmd, **kw)
        try:
            git_patch = patch.object(ev, "_git")
            git_patch.start()
            ev.run_task({"id": "a", "split": "train", "prompt": "p", "checks": []}, "brainstorming", self.MD, existing=True)
            cand_cmd, cand_skills, cand_md = seen["cmd"], seen["skills"], seen["md"]
            seen.clear()
            ev.run_task({"id": "a", "split": "train", "prompt": "p", "checks": []}, "brainstorming", None, existing=True)
            base_has_settings = "--settings" in seen.get("cmd", [])
        finally:
            git_patch.stop()
            ev.subprocess.run = old
        self.assertFalse(base_has_settings)  # 기준선: 설정 없음, 스킬 미주입
        self.assertEqual(seen["skills"], [])
        self.assertEqual(cand_skills, ["brainstorming-cand"])
        self.assertIn("name: brainstorming-cand", cand_md)
        self.assertEqual(json.loads(cand_cmd[cand_cmd.index("--settings") + 1]), {"skillOverrides": {"brainstorming": "off"}})

    def test_import_and_gen_tasks_validation(self):
        from skill_loop import existing as exs
        import skill_loop.util as u
        td = Path(tempfile.mkdtemp())
        src = td / "home" / "skills" / "brainstorming"; src.mkdir(parents=True)
        (src / "SKILL.md").write_text(self.MD, encoding="utf-8"); (src / "ref.md").write_text("r")
        os.environ["CLAUDE_HOME"] = str(td / "home")
        old = exs.skill_dir; exs.skill_dir = lambda n: td / "data" / n
        try:
            exs.import_skill("brainstorming")
            self.assertEqual((td / "data/brainstorming/v0/SKILL.md").read_text(), self.MD)
            self.assertTrue(json.loads((td / "data/brainstorming/meta.json").read_text())["existing"])
            self.assertTrue((td / "data/brainstorming/extra/ref.md").exists())
            with self.assertRaises(SystemExit):
                exs.import_skill("brainstorming")
        finally:
            exs.skill_dir = old; os.environ.pop("CLAUDE_HOME")
        mk = lambda i, sp, kind, checks: {"id": i, "split": sp, "kind": kind, "prompt": "p", "checks": checks}
        ok = [mk("t1", "train", "trigger", [{"type": "skill_invoked"}]),
              mk("t2", "train", "negative", [{"type": "files_unchanged"}]),
              mk("t3", "train", "overlap", [{"type": "delegated"}, {"type": "no_main_edits"}]),
              mk("v1", "val", "trigger", [{"type": "answer_korean"}]),
              mk("v2", "val", "trigger", [{"type": "answer_korean"}])]
        self.assertEqual(exs.validate_existing_tasks(ok), [])
        bad = [dict(t) for t in ok]; bad[2] = mk("t3", "train", "overlap", [{"type": "delegated"}])
        self.assertTrue(exs.validate_existing_tasks(bad))
        self.assertEqual(exs.claude_md_mentions("brainstorming", "a\n`brainstorming` 먼저\nb"), ["`brainstorming` 먼저"])

    def test_line_limit_for_long_existing(self):
        long_md = "---\nname: x\ndescription: d\n---\n" + "\n".join("l%d" % i for i in range(200))
        ok, _, _ = improve.check_edit(long_md, long_md.replace("l5\n", "changed\n", 1), "x")
        self.assertTrue(ok)
