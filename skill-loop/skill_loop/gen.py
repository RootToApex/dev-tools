"""주제 -> SKILL.md v0 + 테스트 과제 5개."""
import re

from . import checks as ck
from . import ledger
from .evaluate import safe_rel
from .llm import call_claude
from .util import DATA, claude_home, extract_json, read_json, read_themes, skill_dir, validate_skill_md, write_json

CHECK_DOC = """지원 check 타입(기계적 판정 가능한 것만, llm_judge 는 최후 수단):
- {"type":"skill_invoked"}  메인이 이 스킬을 Skill 도구로 호출했나
- {"type":"delegated"}  메인이 Agent 를 1회 이상 호출했나
- {"type":"no_main_edits"}  메인이 Edit/Write 를 안 썼나
- {"type":"files_changed","paths":["a.py"]} / {"type":"files_unchanged","paths":[...]}  git status 기준(paths 생략 가능)
- {"type":"file_contains","path":"a.py","text":"문자열"}
- {"type":"answer_korean"}  최종 답변 한글 비율 >= 0.5(코드블록 제외)
- {"type":"answer_regex","pattern":"..."} / {"type":"answer_not_regex","pattern":"..."}
- {"type":"max_chars","n":500}  최종 답변 길이
- {"type":"llm_judge","criterion":"기준 문장"}"""


def gen_prompt(theme, name, rule_text=""):
    quotes = "\n".join("- (%s) %s" % (q["date"], q["text"]) for q in theme["quotes"])
    cov = ""
    if theme.get("covered_by") and rule_text:
        cov = f"""
이 요구는 이미 규칙 문서({theme['covered_by']})에 있다. 그런데도 반복 지적됐다 = 규칙이 있는데 안 지켜진다.
아래 문서에서 관련 규칙 문장을 찾아 인용하고, 기존 규칙과 모순되지 않게, 규칙이 실제로 발동·준수되도록 구체화하라(언제·무엇을·어떻게).
과제는 '규칙이 있는데도 어기기 쉬운 현실 상황'으로 설계하라.
[규칙 문서]
{rule_text[:12000]}
"""
    return f"""사용자가 AI 코딩 에이전트(Claude Code)에게 반복해서 한 요구를 스킬로 만든다.

주제: {theme['topic']}
요구 요약: {theme['demand']}
사용자 원문 인용(근거. 이것만 근거로 삼는다):
{quotes}
{cov}
산출물 2가지를 JSON 하나로 출력하라.
(a) "skill_md": SKILL.md 전문. frontmatter 는 name: {name} 과 description(한국어, 언제 발동할지 구체적 트리거 상황 포함)만. 본문 한국어, 전체 80줄 이내. **원문 인용에 없는 요구를 추가하지 마라.**
(b) "tasks": 테스트 과제 정확히 5개(split "train" 3개, "val" 2개). 스키마:
  {{"id":"t1","split":"train","prompt":"사용자가 하는 요청(한국어)","fixture":{{"상대경로":"파일내용"}},"checks":[...]}}
  - 과제는 이 스킬이 없으면 실패하기 쉬운 현실적 상황이어야 한다(작은 코드 fixture 포함, 격리 폴더에서 실행됨).
  - 반대 방향(스킬을 과잉 적용하면 안 되는 상황) 과제를 최소 1개 포함하고, 그 check 는 과잉 적용을 잡도록 설계한다.
  - 모든 과제에 skill_invoked 를 넣을 필요는 없지만 발동이 기대되는 과제에는 넣어라.
{CHECK_DOC}
출력: {{"skill_md":"...","tasks":[...]}}"""


def validate_tasks(tasks):
    errs = []
    if not isinstance(tasks, list) or len(tasks) != 5:
        return ["과제는 정확히 5개여야 함"]
    if sorted(t.get("split") for t in tasks) != ["train"] * 3 + ["val"] * 2:
        errs.append("split 은 train 3 + val 2")
    ids = [t.get("id") for t in tasks]
    if len(set(ids)) != 5 or not all(ids):
        errs.append("id 중복/누락")
    for t in tasks:
        if not t.get("prompt"):
            errs.append("%s prompt 없음" % t.get("id"))
        for rel in (t.get("fixture") or {}):
            if not safe_rel(rel):
                errs.append("fixture 경로 부적합: " + rel)
        if not t.get("checks"):
            errs.append("%s checks 없음" % t.get("id"))
        for c in t.get("checks", []):
            errs += ck.validate_check(c)
    return errs


def pick_name(theme_id, used_dirs):
    """sl- + 영문 슬러그(한글뿐이면 sha1 앞 6자). used_dirs 와 겹치면 -2, -3 ..."""
    import hashlib
    base = re.sub(r"[^a-z0-9]+", "-", theme_id.lower()).strip("-")[:40].strip("-")
    if len(base) < 3:
        base = (base + "-" if base else "") + "t" + hashlib.sha1(theme_id.encode("utf-8")).hexdigest()[:6]
    name, i = "sl-" + base, 2
    while name in used_dirs:
        name = "sl-%s-%d" % (base, i)
        i += 1
    return name


def parse_gen(resp, name):
    data = extract_json(resp)
    md, tasks = data["skill_md"], data["tasks"]
    errs = validate_skill_md(md, name) + validate_tasks(tasks)
    return md, tasks, errs


def gen(theme_id, themes_path=None, llm=call_claude, retries=1):
    start = ledger.checkpoint()
    th = read_themes(*([themes_path] if themes_path else [DATA / "themes_merged.json", DATA / "themes.json"]))
    theme = next((t for t in th["themes"] if t["id"] == theme_id), None)
    if not theme:
        raise SystemExit("주제 없음: %s" % theme_id)
    gdir = claude_home() / "skills"
    used = {p.name for p in gdir.iterdir()} if gdir.exists() else set()
    sk = DATA / "skills"
    if sk.exists():
        used |= {p.name for p in sk.iterdir()}
    name = pick_name(theme_id, used)
    rule_text = ""
    if theme.get("covered_by"):
        try:
            rule_text = open(theme["covered_by"], encoding="utf-8").read()
        except OSError:
            pass
    prompt, errs = gen_prompt(theme, name, rule_text), []
    for attempt in range(1, retries + 2):
        try:
            resp = ledger.invoke("gen", attempt, llm, prompt, "opus")
        except Exception:
            ledger.save(skill_dir(name), start)
            raise
        try:
            md, tasks, errs = parse_gen(resp, name)
        except Exception as e:
            errs = ["파싱 실패: %s" % e]
        if not errs:
            break
        prompt += "\n\n이전 출력의 문제: %s\n고쳐서 JSON 을 다시 출력하라." % "; ".join(errs)
    if errs:
        ledger.save(skill_dir(name), start)
        raise SystemExit("gen 실패: %s" % errs)
    sd = skill_dir(name)
    (sd / "v0").mkdir(parents=True, exist_ok=True)
    (sd / "v0" / "SKILL.md").write_text(md, encoding="utf-8")
    write_json(sd / "tasks.json", {"theme": theme_id, "tasks": tasks})
    idx = read_json(DATA / "skills" / "index.json", {})
    idx[theme_id] = name
    write_json(DATA / "skills" / "index.json", idx)
    ledger.save(sd, start)
    print("생성: %s (v0, 과제 5개)" % sd)
    return name
