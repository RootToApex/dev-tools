"""실측: 격리 폴더에서 claude -p 실행 -> stream-json 파싱 -> check 판정."""
import datetime
import json
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import checks as ck
from . import ledger
from .llm import call_claude, clean_env
from .stream import parse_stream
from .util import RUNS, skill_dir, write_json, read_json, read_task_def

ALLOWED_TOOLS = ",".join("Bash(%s *)" % c for c in
                         ["ls", "cat", "git status", "git diff", "git log", "python3", "grep", "find", "wc", "head"])
FILE_CHECKS = {"files_changed", "files_unchanged", "file_contains"}
GIT = ["git", "-c", "user.name=skill-loop", "-c", "user.email=skill-loop@local"]


def _git(cwd, *a):
    return subprocess.run(GIT + list(a), cwd=cwd, capture_output=True, text=True)


def safe_rel(p: str) -> bool:
    q = Path(p)
    return not q.is_absolute() and ".." not in q.parts


def cand_name(name: str) -> str:
    """전역 원본과 이름이 겹치지 않는 후보 스킬 이름(실측: 같은 이름이면 전역이 이기고, off 하면 둘 다 사라짐)."""
    return name + "-cand"


def rename_skill_md(md: str, new: str) -> str:
    """frontmatter 의 name 만 바꾼다."""
    m = re.match(r"^(---\s*\n)(.*?)(\n---)", md, re.S)
    if not m:
        return md
    head = re.sub(r"(?m)^name:.*$", "name: " + new, m.group(2), count=1)
    return m.group(1) + head + md[m.end(2):]


def isolation_settings(name: str) -> str:
    """--settings 로 넘길 JSON: 전역 원본 스킬을 숨긴다."""
    return json.dumps({"skillOverrides": {name: "off"}}, ensure_ascii=False)


def setup_workdir(task, skill_name=None, skill_md=None, extra_dir=None) -> Path:
    wd = Path(tempfile.mkdtemp(prefix="skill-loop-task-"))
    for rel, content in (task.get("fixture") or {}).items():
        if not safe_rel(rel):
            raise ValueError("fixture 경로 부적합: " + rel)
        f = wd / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
    if skill_md is not None:
        d = wd / ".claude" / "skills" / skill_name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(skill_md, encoding="utf-8")
        if extra_dir and Path(extra_dir).is_dir():
            for f in Path(extra_dir).rglob("*"):
                if f.is_file():
                    t = d / f.relative_to(extra_dir)
                    t.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, t)
    _git(wd, "init", "-q")
    _git(wd, "add", "-A")
    _git(wd, "commit", "-q", "--allow-empty", "-m", "base")
    return wd


def git_changed(wd) -> set:
    out = _git(wd, "status", "--porcelain", "-uall").stdout
    return {line[3:].strip().strip('"') for line in out.splitlines() if len(line) > 3}


def llm_judge(criterion: str, answer: str, **claude_options):
    prompt = ("다음 기준을 AI 답변이 충족하는지 판정하라. 첫 줄에 PASS 또는 FAIL 만 쓰고, 둘째 줄에 한 줄 이유.\n"
              "기준: %s\n\n[답변]\n%s" % (criterion, answer[:6000]))
    out = ledger.invoke("llm_judge", 1, call_claude, prompt, "sonnet", timeout=300, **claude_options).strip()
    first = out.splitlines()[0].upper() if out else ""
    return first.startswith("PASS"), out[:200]


def judge_task(task, parsed, wd, skill_name, judge=llm_judge):
    def contents(rel):
        if not safe_rel(rel):
            return None
        f = Path(wd) / rel
        return f.read_text(encoding="utf-8", errors="replace") if f.is_file() else None

    ctx = {"parsed": parsed, "skill": skill_name, "changed": git_changed(wd),
           "contents": contents, "judge": judge}
    res = []
    for c in task.get("checks", []):
        try:
            ok, detail = ck.run_check(c, ctx)
        except Exception as e:  # check 자체 오류는 실패로
            ok, detail = False, "check 오류: %s" % e
        res.append({"check": c, "passed": ok, "detail": detail})
    return res


def is_inconclusive(status, passed, check_results, denials):
    """실패한 check 가 전부 파일 결과형이고 권한 거부가 있었을 때만."""
    if status != "ok" or passed or not denials:
        return False
    failed = [r["check"]["type"] for r in check_results if r["passed"] is False]
    return bool(failed) and all(t in FILE_CHECKS for t in failed)


def train_evidence(task, parsed, wd):
    """삭제 전 check 대상만 발췌. 도구 750자 + 산출물 750자 이내."""
    if task.get("split") != "train":
        return ""
    paths = set()
    for c in task.get("checks", []):
        if c["type"] == "file_contains":
            paths.add(c["path"])
        elif c["type"] in ("files_changed", "files_unchanged"):
            paths.update(c.get("paths") or git_changed(wd))
    excerpts = ""
    for rel in sorted(paths):
        if len(excerpts) >= 740:
            break
        if not safe_rel(rel):
            continue
        f = Path(wd) / rel
        if not f.resolve().is_relative_to(Path(wd).resolve()):
            continue
        try:
            with f.open(encoding="utf-8", errors="replace") as src:
                body = src.read(500)
        except OSError:
            body = "(파일 없음/읽기 실패)"
        excerpts = (excerpts + "\n%s: %s" % (rel, body))[:740]
    return (parsed.get("tool_sequence", "")[:750] + "\n[산출물]" + excerpts)[:1500]


def run_task(task, skill_name=None, skill_md=None, model="opus", timeout=900, judge=llm_judge,
             existing=False, extra_dir=None, *, workdir_setup=None, setting_sources=None,
             env=None, dry_run=False):
    """existing=True: 기존 전역 스킬 개선 모드. skill_md 없음 = 기준선(전역 원본이 그대로 보임, 원본 이름으로 발동 판정),
    skill_md 있음 = 후보(<name>-cand 로 설치 + 전역 원본 off)."""
    wd = None
    settings = None
    if existing and skill_md is not None:
        settings = isolation_settings(skill_name)
        skill_name = cand_name(skill_name)
        skill_md = rename_skill_md(skill_md, skill_name)
    rec = {"id": task["id"], "split": task.get("split"), "status": "ok"}
    parsed, cr = parse_stream([]), []
    try:
        wd = (workdir_setup(task) if workdir_setup else
              setup_workdir(task, skill_name if skill_md is not None else None, skill_md, extra_dir))
        cmd = ["claude", "-p", "--model", model, "--permission-mode", "acceptEdits",
               "--output-format", "stream-json", "--verbose", "--allowedTools", ALLOWED_TOOLS]
        if settings:
            cmd += ["--settings", settings]
        if setting_sources is not None:
            cmd += ["--setting-sources", setting_sources]
        if dry_run:
            rec.update(status="dry-run", workdir=str(wd), command=cmd)
            print(json.dumps(rec, ensure_ascii=False))
            return rec
        with ledger.track("evaluate", 1) as call:
            p = subprocess.run(
                cmd,
                input=task["prompt"], capture_output=True, text=True,
                timeout=timeout, env=clean_env() if env is None else env, cwd=str(wd))
            parsed = parse_stream(p.stdout.splitlines(), collect_tools=task.get("split") == "train")
            ledger.set_cost(parsed.get("estimated_usd"))
            call["success"] = p.returncode == 0 and bool(p.stdout.strip()) and not parsed["is_error"]
            if not call["success"]:
                rec.update(status="error", error="claude 실패(%d): %s" % (p.returncode, p.stderr[:300]))
        cr = judge_task(task, parsed, wd, skill_name, judge)
    except subprocess.TimeoutExpired:
        rec.update(status="error", error="timeout")
        parsed, cr = parse_stream([]), []
    except Exception as e:
        rec.update(status="error", error=str(e)[:300])
        parsed, cr = parse_stream([]), []
    finally:
        if wd:
            try:
                if task.get("split") == "train":
                    rec["evidence"] = train_evidence(task, parsed, wd)
            finally:
                shutil.rmtree(wd, ignore_errors=True)
    scored = [r for r in cr if r["passed"] is not None]
    passed = bool(scored) and all(r["passed"] for r in scored) and rec["status"] == "ok"
    if is_inconclusive(rec["status"], passed, cr, parsed["permission_denials"]):
        rec["status"] = "inconclusive"  # Bash 거부 + 파일 결과형 check 만 실패한 경우
    rec.update(
        passed=passed, checks=cr,
        skill_invoked=bool(skill_name and (skill_name in parsed["skills_invoked"])),
        skill_loaded=bool(skill_name and any(skill_name in s for s in parsed["skills_loaded"])),
        skills_invoked=parsed["skills_invoked"], agent_models=parsed.get("agent_models", []), main_tools=parsed["main_tools"],
        sub_tools=parsed["sub_tool_counts"], delegated=parsed["delegated"],
        permission_denials=parsed["permission_denials"],
        answer_head=parsed["result"][:500], cost_usd=parsed["cost"])
    return rec


def score(records, split=None):
    rs = [r for r in records if split in (None, "all") or r.get("split") == split]
    rs = [r for r in rs if r["status"] != "inconclusive"]
    return (sum(1 for r in rs if r["passed"]) / len(rs)) if rs else 0.0


def is_existing(name) -> bool:
    return bool((read_json(skill_dir(name) / "meta.json") or {}).get("existing"))


def evaluate(name, version, split="all", no_skill=False, tasks=None, workers=4,
             runner=run_task, out_dir=None):
    start = ledger.checkpoint()
    sd = skill_dir(name)
    tasks = tasks if tasks is not None else read_task_def(sd)["tasks"]
    if split != "all":
        tasks = [t for t in tasks if t.get("split") == split]
    md = None
    if not no_skill:
        md = (sd / version / "SKILL.md").read_text(encoding="utf-8")
    existing = is_existing(name)
    if existing:  # 기준선도 원본 이름을 넘겨 skill_invoked 를 원본 기준으로 판정
        kw = {"existing": True, "extra_dir": sd / "extra"}
        call = lambda t: runner(t, name, md, **kw)
    else:
        sname = None if no_skill else name
        call = lambda t: runner(t, sname, md)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        recs = list(ex.map(call, tasks))
    out = {
        "skill": name, "version": "no-skill" if no_skill else version, "split": split,
        "score": score(recs), "score_train": score(recs, "train"), "score_val": score(recs, "val"),
        "cost_usd": sum(r["cost_usd"] for r in recs), "tasks": recs,
        "call_ledger": ledger.since(start),
    }
    out["call_summary"] = ledger.summarize(out["call_ledger"])
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    d = Path(out_dir) if out_dir else RUNS / ts
    f = d / ("%s-%s-%s.json" % (name, out["version"], split))
    write_json(f, out)
    out["path"] = str(f)
    return out
