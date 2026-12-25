"""train 으로 개선·선택하고 최종 후보 하나만 val 로 확인한다."""
from . import evaluate as ev
from . import ledger
from .llm import call_claude
from .util import changed_lines, extract_json, read_json, read_skill_md, read_task_def, skill_dir, validate_skill_md, write_json

MAX_DIFF = 25
CAUSES = {"A", "B", "C", "D"}


def summarize_failures(result, only_split="train"):
    if only_split != "train":
        return ""
    lines = []
    for r in result["tasks"]:
        if r.get("split") != only_split or r["passed"] or r["status"] == "inconclusive":
            continue
        fails = [("%s(%s)" % (c["check"]["type"], c["detail"])) for c in r["checks"] if c["passed"] is False]
        item = (
            "- 과제 %s: 스킬발동=%s 메인도구=%s 서브도구=%s 위임=%d%s\n  실패 check: %s\n  답변 앞부분: %s"
            % (r["id"], r["skill_invoked"], r["main_tools"], r["sub_tools"], r["delegated"],
               (" 오류=" + r["error"]) if r.get("error") else "",
               "; ".join(fails) or "(없음)", r["answer_head"][:300].replace("\n", " ")))
        lines.append((item[:500] + "\n  실행 근거: " + r.get("evidence", "")[:1500])[:1500])
    return "\n".join(lines)[:6000]


def improve_prompt(skill_md, tasks, fail_summary, rejected, global_claude_md="", lessons=""):
    tj = "\n".join("- %s [%s]: %s | checks=%s" % (t["id"], t["split"], t["prompt"], t["checks"]) for t in tasks if t.get("split") == "train")
    rj = "\n".join("- " + r for r in rejected) or "(없음)"
    lesson_section = ("\n[다른 스킬의 참고 사례, 그대로 옮기지 말 것]\n" + lessons[:1500] + "\n") if lessons else ""
    return f"""너는 Claude Code 스킬(SKILL.md) 디버거다. 아래 스킬을 실측했더니 train 과제가 실패했다.

[현재 SKILL.md]
{skill_md}

[train 과제 정의]
{tj}

[실패한 train 과제 기록]
{fail_summary or "(없음)"}

[이전에 거절된 수정 요약 - 같은 시도를 반복하지 마라]
{rj}

[전역 CLAUDE.md 발췌 - 충돌 확인용]
{global_claude_md[:6000]}
{lesson_section}
원인을 분류하라:
A. 스킬이 발동 안 됨 -> description 수정
B. 발동했는데 안 따름 -> 본문 수정
C. 과제·판정이 잘못됨 -> 과제 수정 제안만 기록(스킬은 그대로 두어도 됨)
D. 다른 규칙과 충돌(예: 전역 CLAUDE.md) -> 충돌 문장을 인용해 기록
제약: 이전 대비 변경 줄 수 {MAX_DIFF} 이하, frontmatter name 유지, {line_limit(skill_md)}줄 이내, 원문에 없는 요구 추가 금지.
JSON 만 출력:
{{"causes":[{{"task":"id","class":"A|B|C|D","why":"근거","quote":"D 일 때 충돌 문장(없으면 빈 문자열)","task_fix":"C 일 때 제안(없으면 빈 문자열)"}}],
 "summary":"수정 요지 한 줄","skill_md":"수정된 SKILL.md 전문"}}"""


def parse_improve(resp):
    d = extract_json(resp)
    for c in d.get("causes", []):
        if c.get("class") not in CAUSES:
            c["class"] = "?"
    return d


def line_limit(old_md):
    """신규 스킬은 80줄. 기존 스킬은 원본이 이미 길 수 있어 원본 줄 수까지 허용."""
    return max(80, len(old_md.splitlines()))


def check_edit(old_md, new_md, name):
    """(ok, reason, n)."""
    errs = validate_skill_md(new_md, name, line_limit(old_md))
    n = changed_lines(old_md, new_md)
    if errs:
        return False, "형식: " + "; ".join(errs), n
    if n == 0:
        return False, "변경 없음", n
    if n > MAX_DIFF:
        return False, "편집 폭 초과(%d>%d줄)" % (n, MAX_DIFF), n
    return True, "", n


def better(val, train, best_val, best_train):
    return val > best_val or (val == best_val and train > best_train)


def _sc(r):
    return r["score_train"], r["score_val"]


def _theme_ids(definition):
    ids = set(definition.get("related") or [])
    theme = definition.get("theme")
    if theme and not theme.startswith("existing:"):
        ids.add(theme)
    return ids


def collect_lessons(sd, definition):
    ids = _theme_ids(definition)
    if not ids:
        return ""
    notes = []
    for other in sorted(sd.parent.iterdir()):
        if other == sd or not other.is_dir():
            continue
        if not ids.intersection(_theme_ids(read_json(other / "tasks.json", {}))):
            continue
        h = read_json(other / "history.json", {})
        for v in h.get("versions", []):
            note = v.get("summary", v.get("note", ""))
            if v.get("accepted") and v.get("parent") is not None and note:
                notes.append("- %s: %s" % (other.name, note))
                if len(notes) == 3:
                    return "\n".join(notes)[:1500]
    return "\n".join(notes)[:1500]


def improve(name, max_iters=3, llm=call_claude, evaluator=ev.evaluate, global_md=None,
            candidates=1, lessons=False):
    if candidates < 1:
        raise ValueError("candidates 는 1 이상")
    start = ledger.checkpoint()
    sd = skill_dir(name)
    definition = read_task_def(sd)
    tasks = definition["tasks"]
    read_skill_md(sd)  # 기준선을 재기(돈이 들기) 전에 v0 가 있는지 본다
    if global_md is None:
        from .util import claude_home
        g = claude_home() / "CLAUDE.md"
        global_md = g.read_text(encoding="utf-8") if g.exists() else ""
    hist = read_json(sd / "history.json", {})
    hist["skill"] = name
    for key in ("versions", "rejected", "task_fixes", "conflicts"):
        hist.setdefault(key, [])
    hist["validation_policy"] = "반복 중 train 만 사용, val 은 최종 1회 (기준선은 train·val 모두 측정)"
    hist["tie_policy"] = "train 동점이면 먼저 생성된 후보 선택; 현재 최고와 동점이면 현재 최고 유지"
    hist["candidates"] = candidates
    lesson_text = collect_lessons(sd, definition) if lessons else ""
    # 이전 실행의 val 관련 거절 기록도 개선 프롬프트로 역류시키지 않는다.
    rejected = [reason for reason in hist["rejected"] if "val" not in reason]
    previous_calls = list(hist.get("call_ledger", []))

    def save():
        hist["call_ledger"] = previous_calls + ledger.since(start)
        hist["call_summary"] = ledger.summarize(hist["call_ledger"])
        write_json(sd / "history.json", hist)

    print("기준선(no-skill) 실측...")
    base = evaluator(name, "v0", "all", no_skill=True)
    hist["baseline"] = {"train": base["score_train"], "val": base["score_val"], "run": base["path"]}
    print("v0 실측...")
    r0 = evaluator(name, "v0", "train")
    cur, cur_r = "v0", r0
    e0 = {"version": "v0", "parent": None, "train": r0["score_train"],
          "run": r0["path"], "note": "초기본", "accepted": False, "retry_count": 0}
    hist["versions"] = [e0]
    hist["best"] = "none"
    save()
    for i in range(1, max_iters + 1):
        if cur_r["score_train"] == 1.0:
            print("train 1.00 - 중단")
            break
        cur_md = (sd / cur / "SKILL.md").read_text(encoding="utf-8")
        fails = summarize_failures(cur_r)
        prompt = improve_prompt(cur_md, tasks, fails, rejected, global_md, lesson_text)
        winner = None
        measured = []
        for k in range(1, candidates + 1):
            ver = "v%d" % i + ("-c%d" % k if k > 1 else "")
            entry = {"version": ver, "parent": cur, "iteration": i, "candidate": k,
                     "accepted": False, "retry_count": 0, "rejection_reasons": []}
            retry_prompt = prompt
            for attempt in (1, 2):
                entry["retry_count"] = attempt - 1
                try:
                    resp = ledger.invoke("improve", attempt, llm, retry_prompt, "opus")
                except Exception:
                    save()
                    raise
                try:
                    d = parse_improve(resp)
                    new_md = d["skill_md"]
                    ok, why, n = check_edit(cur_md, new_md, name)
                    entry["diff_lines"] = n
                except Exception as e:
                    ok, why = False, "응답 파싱 실패: %s" % e
                if ok:
                    break
                entry["rejection_reasons"].append(why)
                entry["note"] = "거절: " + why
                retry_prompt = prompt + "\n\n이전 후보 거절 사유: " + why + "\n고쳐서 JSON 을 다시 출력하라."
            if not ok:
                reason = "%s: %s" % (ver, entry["note"])
                hist["rejected"].append(reason)
                rejected.append(reason)
            else:
                entry.update(causes=d.get("causes", []), summary=d.get("summary", ""), note=d.get("summary", ""))
                for c in entry["causes"]:
                    if c["class"] == "C" and c.get("task_fix"):
                        hist["task_fixes"].append({"version": ver, "task": c.get("task"), "fix": c["task_fix"]})
                    if c["class"] == "D" and c.get("quote"):
                        hist["conflicts"].append({"version": ver, "task": c.get("task"), "quote": c["quote"], "why": c.get("why")})
                (sd / ver).mkdir(exist_ok=True)
                (sd / ver / "SKILL.md").write_text(new_md, encoding="utf-8")
                r = evaluator(name, ver, "train")
                entry.update(train=r["score_train"], run=r["path"])
                measured.append(entry)
                if winner is None or r["score_train"] > winner[1]["score_train"]:
                    winner = (ver, r, entry)
            hist["versions"].append(entry)
            print("%s: %s" % (ver, entry["note"]))
        if winner is not None:
            winner[2]["iteration_winner"] = True
            if winner[1]["score_train"] > cur_r["score_train"]:
                cur, cur_r = winner[:2]
        for entry in measured:
            if entry["version"] != cur:
                reason = "%s: train %.2f 로 미개선 (%s)" % (entry["version"], entry["train"], entry["summary"])
                hist["rejected"].append(reason)
                rejected.append(reason)
        hist["train_best"] = cur
        save()
    # val 결과를 받은 뒤에는 모델을 호출하지 않는다. train 최고 한 후보만 확인한다.
    final = evaluator(name, cur, "val")
    chosen = next(v for v in hist["versions"] if v["version"] == cur)
    chosen.update(val=final["score_val"], val_run=final["path"])
    if better(final["score_val"], cur_r["score_train"], base["score_val"], base["score_train"]):
        hist["best"] = cur
        chosen["accepted"] = True
    else:
        chosen["note"] = "기준선을 넘지 못함: " + chosen["note"]
    hist["train_best"] = cur
    save()
    (sd / "report.md").write_text(render_report(hist), encoding="utf-8")
    print("best=%s  report: %s" % (hist["best"], sd / "report.md"))
    return hist


def render_report(h):
    b = h["baseline"]
    L = ["# 스킬 개선 보고: %s" % h["skill"], "", conclusion(h), "",
         h.get("validation_policy", ""), h.get("tie_policy", ""), "",
         "## 점수표 (통과 과제 비율)", "",
         "| 버전 | train | val | 채택 | 변경줄 | 메모 |", "|---|---|---|---|---|---|",
         "| no-skill 기준선 | %.2f | %.2f | - | - | |" % (b["train"], b["val"])]
    for v in h["versions"]:
        L.append("| %s | %s | %s | %s | %s | %s |" % (
            v["version"], _f(v.get("train")), _f(v.get("val")),
            "예" if v.get("accepted") else "아니오", v.get("diff_lines", "-"), v.get("note", "")))
    L += ["", "## 최종 best: %s" % ("none (스킬 효과 없음 — 채택 비권장)" if h["best"] == "none" else h["best"]),
          "", "## 원인 진단"]
    for v in h["versions"]:
        for c in v.get("causes", []):
            L.append("- %s / 과제 %s / **%s**: %s" % (v["version"], c.get("task"), c["class"], c.get("why")))
    L += ["", "## 충돌 발견 사항 (D)"]
    L += ["- %s 과제 %s: \"%s\" — %s" % (c["version"], c.get("task"), c["quote"], c.get("why")) for c in h["conflicts"]] or ["- 없음"]
    L += ["", "## 과제 수정 제안 (C, 자동 수정 안 함)"]
    L += ["- %s 과제 %s: %s" % (c["version"], c["task"], c["fix"]) for c in h["task_fixes"]] or ["- 없음"]
    L += ["", "## 거절된 수정"] + ["- " + r for r in h["rejected"]]
    L += ["", "## 모델 호출 장부", "",
          "추정 USD: claude -p 의 비용 값이며 구독 인증의 실제 청구액이 아님. 비용 미제공 호출은 별도 집계.", "",
          "| 단계 | 호출 수 | 추정 USD (확인된 값 합계) | 비용 미제공 호출 |", "|---|---|---|---|"]
    for stage, s in sorted(h.get("call_summary", {}).items()):
        L.append("| %s | %d | %.6f | %d |" % (stage, s["calls"], s["estimated_usd"], s["unknown_cost_calls"]))
    return "\n".join(L) + "\n"


def conclusion(h):
    b = h["baseline"]
    if h["best"] == "none":
        return "**결론: 스킬 효과 없음 — 채택 비권장** (train 최고 후보가 기준선 (val %.2f, train %.2f) 을 넘지 못함)" % (b["val"], b["train"])
    v = next(x for x in h["versions"] if x["version"] == h["best"])
    return ("**결론: 기준선 대비 val %.2f -> %.2f, train %.2f -> %.2f (best=%s) — 채택 권장**"
            % (b["val"], v["val"], b["train"], v["train"], h["best"]))


def _f(x):
    return "-" if x is None else "%.2f" % x
