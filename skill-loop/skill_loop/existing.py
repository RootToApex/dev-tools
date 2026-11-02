"""이미 설치된 전역 스킬을 같은 루프로 개선: import -> gen-tasks -> improve."""
import re
import shutil

from . import improve as imp
from . import ledger
from .gen import CHECK_DOC, validate_tasks
from .llm import call_claude
from .util import DATA, claude_home, extract_json, parse_frontmatter, read_json, skill_dir, validate_skill_md, write_json


def import_skill(name, force=False):
    """~/.claude/skills/<name> -> data/skills/<name>/v0/SKILL.md (이름 유지). 부속 파일은 extra/ 로."""
    src = claude_home() / "skills" / name
    if not (src / "SKILL.md").is_file():
        raise SystemExit("전역 스킬 없음: %s" % (src / "SKILL.md"))
    sd = skill_dir(name)
    if (sd / "v0").exists() and not force:
        raise SystemExit("이미 가져옴: %s (덮어쓰려면 --force)" % sd)
    md = (src / "SKILL.md").read_text(encoding="utf-8")
    fm, _ = parse_frontmatter(md)
    if fm.get("name") != name:
        raise SystemExit("frontmatter name(%r) 이 폴더명(%r)과 다름" % (fm.get("name"), name))
    (sd / "v0").mkdir(parents=True, exist_ok=True)
    (sd / "v0" / "SKILL.md").write_text(md, encoding="utf-8")
    ex = sd / "extra"
    if ex.exists():
        shutil.rmtree(ex)
    n = 0
    for f in src.rglob("*"):
        if f.is_file() and f != src / "SKILL.md":
            t = ex / f.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, t)
            n += 1
    write_json(sd / "meta.json", {"existing": True, "source": str(src), "extra_files": n})
    print("가져옴: %s (v0, existing, 부속 파일 %d)" % (sd, n))
    return name


def claude_md_mentions(name, text):
    """전역 CLAUDE.md 중 스킬 이름을 언급하는 줄."""
    return [l.strip() for l in text.splitlines() if name in l]


def relevance_prompt(name, md, themes):
    fm, _ = parse_frontmatter(md)
    ts = "\n".join("- %s | %s | %s" % (t["id"], t["topic"], t["demand"]) for t in themes)
    return ("스킬 `%s` (설명: %s)과 관련된 반복 요구 주제를 골라라. 이 스킬이 발동·준수되었더라면 "
            "사용자 지적이 줄었을 주제만. 관련 없으면 제외.\n"
            "JSON 만 출력: {\"ids\":[\"주제id\",...]}\n\n주제(id | 주제 | 요구):\n%s"
            % (name, fm.get("description", ""), ts))


def select_related(name, md, themes, llm=call_claude):
    d = extract_json(ledger.invoke("gen-tasks", 1, llm, relevance_prompt(name, md, themes), "sonnet"))
    ids = set(d["ids"] if isinstance(d, dict) else d)
    return [t for t in themes if t["id"] in ids]


def gen_tasks_prompt(name, md, related, mentions):
    quotes = "\n".join("- (%s) [%s] %s" % (q["date"], t["topic"], q["text"]) for t in related for q in t["quotes"][:15]) or "(없음)"
    ment = "\n".join("- " + m for m in mentions) or "(없음)"
    return f"""이미 설치되어 사용 중인 전역 스킬 `{name}` 을 개선하기 위한 테스트 과제를 만든다.

[스킬 본문]
{md}

[이 스킬과 관련된 사용자 반복 지적 원문(근거)]
{quotes}

[전역 CLAUDE.md 중 이 스킬을 언급하는 문장]
{ment}

JSON 하나로 "tasks" 를 출력하라. 정확히 5개(split "train" 3개, "val" 2개). 스키마:
  {{"id":"t1","split":"train","kind":"trigger|negative|overlap","prompt":"사용자 요청(한국어)","fixture":{{"상대경로":"파일내용"}},"checks":[...]}}
반드시 포함:
- kind=trigger: 스킬이 발동해야 하는 현실적 상황(과제에 skill_invoked 포함). 지적 원문처럼 이 스킬이 있어도 어기기 쉬운 상황.
- kind=negative 1개 이상: 스킬을 발동하거나 과잉 적용하면 안 되는 상황. 과잉 적용을 잡는 check 로(발동 금지는 도구 사용·파일 변경 여부 등으로 판정).
- kind=overlap 1개 이상: 다른 스킬과 겹치는 상황(예: 코드 수정·원인 분석·조사처럼 위임 대상 작업). 이런 과제에서는 하위 에이전트에 맡기고 메인은 결과만 검토하는지 본다. check 에 {{"type":"delegated"}} 와 {{"type":"no_main_edits"}} 를 반드시 넣어라.
- 원문·스킬 본문에 없는 요구를 만들어 판정하지 마라. fixture 는 작은 코드, 격리 폴더에서 실행된다.
{CHECK_DOC}
출력: {{"tasks":[...]}}"""


def validate_existing_tasks(tasks):
    errs = validate_tasks(tasks)
    if errs:
        return errs
    kinds = [t.get("kind") for t in tasks]
    if "negative" not in kinds:
        errs.append("negative(과잉 적용) 과제 없음")
    ov = [t for t in tasks if t.get("kind") == "overlap"]
    if not any({"delegated", "no_main_edits"} <= {c.get("type") for c in t["checks"]} for t in ov):
        errs.append("overlap 과제에 delegated+no_main_edits check 없음")
    if "trigger" not in kinds:
        errs.append("trigger 과제 없음")
    return errs


def gen_tasks(name, llm=call_claude, themes=None, claude_md=None, retries=1):
    start = ledger.checkpoint()
    sd = skill_dir(name)
    md = (sd / "v0" / "SKILL.md").read_text(encoding="utf-8")
    if themes is None:
        p = DATA / "themes_merged.json"
        themes = read_json(p if p.exists() else DATA / "themes.json")["themes"]
    if claude_md is None:
        g = claude_home() / "CLAUDE.md"
        claude_md = g.read_text(encoding="utf-8") if g.exists() else ""
    try:
        related = select_related(name, md, themes, llm)
    except Exception:
        ledger.save(sd, start)
        raise
    prompt = gen_tasks_prompt(name, md, related, claude_md_mentions(name, claude_md))
    errs = []
    for attempt in range(1, retries + 2):
        try:
            tasks = extract_json(ledger.invoke("gen-tasks", attempt, llm, prompt, "opus"))["tasks"]
            errs = validate_existing_tasks(tasks)
        except Exception as e:
            errs = ["파싱 실패: %s" % e]
        if not errs:
            break
        prompt += "\n\n이전 출력의 문제: %s\n고쳐서 JSON 을 다시 출력하라." % "; ".join(errs)
    if errs:
        ledger.save(sd, start)
        raise SystemExit("gen-tasks 실패: %s" % errs)
    write_json(sd / "tasks.json", {"theme": "existing:" + name, "related": [t["id"] for t in related], "tasks": tasks})
    ledger.save(sd, start)
    print("과제 5개 생성: %s (관련 주제 %d)" % (sd / "tasks.json", len(related)))
    return tasks


def pipeline_existing(names, max_iters=3, candidates=1, lessons=False):
    done, failed = [], {}
    for n in names:
        print("== 기존 스킬 %s ==" % n)
        try:
            if not (skill_dir(n) / "v0").exists():
                import_skill(n)
            gen_tasks(n)
            imp.improve(n, max_iters, candidates=candidates, lessons=lessons)
            done.append(n)
        except (SystemExit, Exception) as e:  # 한 스킬 실패가 나머지를 막지 않게
            failed[n] = str(e)
            print("실패: %s: %s" % (n, e))
    print("완료 %s / 실패 %s. adopt 는 하지 않음." % (done, failed))
    return done, failed
