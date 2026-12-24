"""스킬 묶음을 프로젝트 범위에 설치하는 격리 통합 평가."""
import datetime
import functools
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import evaluate as ev
from .llm import clean_env
from .util import RUNS, read_task_def, skill_dir, write_json

TEMP_ROOT = "/private/tmp"
SETTING_SOURCES = "project,local"


def setup_workdir(task, set_dir, hooks=False):
    # 충돌을 복사 전에 검사하여 fixture 원문을 보존한다.
    fixture = task.get("fixture") or {}
    for rel in fixture:
        if not ev.safe_rel(rel):
            raise ValueError("fixture 경로 부적합: " + rel)
        if Path(rel) == Path("CLAUDE.md"):
            raise ValueError("fixture CLAUDE.md 충돌")
    wd = Path(tempfile.mkdtemp(prefix="skill-loop-integration-", dir=TEMP_ROOT))
    try:
        for rel, content in fixture.items():
            f = wd / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(content, encoding="utf-8")
        bundle = Path(set_dir)
        shutil.copytree(bundle / "skills", wd / ".claude/skills", dirs_exist_ok=True)
        shutil.copy2(bundle / "CLAUDE.md", wd / "CLAUDE.md")
        if hooks:
            dest = wd / ".claude/hooks/skill-gate"
            shutil.copytree(bundle / "hooks/skill-gate", dest, dirs_exist_ok=True)
            entries = {}
            for event, script, matcher in [
                    ("UserPromptSubmit", "prompt_hint.py", None),
                    ("PreToolUse", "pretool_gate.py", None),
                    ("PostToolUse", "observe_skill.py", "Skill"),
                    ("Stop", "stop_check.py", None)]:
                entry = {"hooks": [{"type": "command", "command": shlex.join(
                    ["/usr/bin/python3", str(dest / script)])}]}
                if matcher is not None:
                    entry["matcher"] = matcher
                entries[event] = [entry]
            write_json(wd / ".claude/settings.json", {"hooks": entries})
        for args in [("init", "-q"), ("add", "-A"),
                     ("commit", "-q", "--allow-empty", "-m", "base")]:
            p = ev._git(wd, *args)
            if p.returncode:
                raise RuntimeError("작업 폴더 git 기준 생성 실패: " + p.stderr[:300])
        return wd
    except Exception:
        shutil.rmtree(wd, ignore_errors=True)
        raise


def global_fingerprint(root):
    """전역 문맥의 내용은 읽지 않고 경로·크기·mtime만 기록한다."""
    root = Path(root)
    result = []
    for name in ("skills", "CLAUDE.md", "settings.json", "hooks"):
        base = root / name
        if not base.exists() and not base.is_symlink():
            continue
        paths = [base]
        if base.is_dir() and not base.is_symlink():
            for directory, dirs, files in os.walk(base, followlinks=False):
                paths.extend(Path(directory) / n for n in dirs + files)
        for path in paths:
            stat = path.lstat()
            result.append((path.relative_to(root).as_posix(), stat.st_size, stat.st_mtime_ns))
    return sorted(result)


def compare_fingerprints(before, after):
    old = {r[0]: list(r[1:]) for r in before}
    new = {r[0]: list(r[1:]) for r in after}
    differences = [{"path": p, "before": old.get(p), "after": new.get(p)}
                   for p in sorted(old.keys() | new.keys()) if old.get(p) != new.get(p)]
    return {"global_untouched": not differences, "global_differences": differences}


def collect_hook_state(state, report, env, dry_run=False):
    out = {"files": []}
    for f in sorted(Path(state).rglob("*")):
        if f.is_file() and not f.is_symlink():
            with f.open("rb") as src:
                lines = sum(1 for _ in src)
            out["files"].append({"path": f.relative_to(state).as_posix(), "lines": lines})
    if dry_run:
        out["report_skipped"] = "dry-run"
        return out
    try:
        cmd = ["/usr/bin/python3", str(report)]
        help_result = subprocess.run(cmd + ["--help"], env=env, cwd=str(state),
                                     capture_output=True, text=True, timeout=30)
        if help_result.returncode:
            raise RuntimeError(help_result.stderr or help_result.stdout)
        # CLI를 가정하지 않는다. 알려진 상태 경로 옵션이 도움말에 있을 때만 추가한다.
        if "--state-dir" in help_result.stdout:
            cmd += ["--state-dir", str(state)]
        p = subprocess.run(cmd, env=env, cwd=str(state), capture_output=True, text=True, timeout=30)
        out.update(report_stdout=p.stdout, report_stderr=p.stderr, report_returncode=p.returncode)
        if p.returncode:
            out["report_error"] = p.stderr or p.stdout or "report 실패"
    except Exception as e:
        out["report_error"] = str(e)
    return out


def run_task(task, skill_name, set_dir, hooks=False, model="opus", dry_run=False):
    with tempfile.TemporaryDirectory(prefix="skill-loop-gate-", dir=TEMP_ROOT) as state:
        env = clean_env()
        env["SKILL_GATE_STATE_DIR"] = state
        env.pop("SKILL_GATE_CONFIG", None)
        judge = functools.partial(ev.llm_judge, setting_sources=SETTING_SOURCES, env=env)
        rec = ev.run_task(task, skill_name, model=model, judge=judge,
                          workdir_setup=lambda t: setup_workdir(t, set_dir, hooks),
                          setting_sources=SETTING_SOURCES, env=env, dry_run=dry_run)
        if hooks:
            rec["hook_state"] = collect_hook_state(
                state, Path(set_dir) / "hooks/skill-gate/report.py", env, dry_run)
        return rec


def integration(set_dir, label, skills, repeat=1, hooks=False, model="opus", dry_run=False):
    bundle = Path(set_dir)
    if not bundle.is_absolute():
        raise ValueError("--set-dir 는 절대경로 필요")
    if not label or Path(label).name != label or label in (".", ".."):
        raise ValueError("--label 은 결과 폴더 이름이어야 함")
    if repeat < 1:
        raise ValueError("--repeat 은 1 이상")
    names = list(dict.fromkeys(s.strip() for s in skills.split(",") if s.strip()))
    if not names or any(not ev.safe_rel(s) or len(Path(s).parts) != 1 for s in names):
        raise ValueError("--skills 에 스킬 이름 필요")
    # 앞 스킬에 비용을 쓴 뒤 뒤 스킬에서 멈추지 않도록 과제를 모두 먼저 읽는다.
    task_lists = {name: read_task_def(skill_dir(name))["tasks"] for name in names}
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest = RUNS / (ts + "-integration-" + label)
    summary = {"label": label, "set_dir": str(bundle), "hooks": hooks, "model": model,
               "repeat": repeat, "dry_run": dry_run, "skills": {}}
    global_root = Path.home() / ".claude"
    before = global_fingerprint(global_root)
    try:
        for name in names:
            tasks = task_lists[name]
            records = []
            for iteration in range(repeat):
                for task in tasks:
                    rec = run_task(task, name, bundle, hooks, model, dry_run)
                    rec["repeat"] = iteration + 1
                    records.append(rec)
            stats = {"records": len(records), "score": None if dry_run else ev.score(records),
                     "skill_invoked": sum(r.get("skill_invoked", False) for r in records),
                     "cost_usd": sum(r.get("cost_usd", 0) for r in records),
                     "errors": sum(r["status"] == "error" for r in records),
                     "inconclusive": sum(r["status"] == "inconclusive" for r in records)}
            if hooks:
                states = [r["hook_state"] for r in records if "hook_state" in r]
                stats["hook_state"] = {
                    "files": sum(len(s["files"]) for s in states),
                    "lines": sum(f["lines"] for s in states for f in s["files"]),
                    "report_errors": sum("report_error" in s for s in states)}
            summary["skills"][name] = stats
            if not dry_run:
                write_json(dest / (name + "-records.json"), records)
    finally:
        summary.update(compare_fingerprints(before, global_fingerprint(global_root)))
        if not dry_run:
            write_json(dest / "summary.json", summary)
    if not dry_run:
        print("결과: " + str(dest))
    return summary
