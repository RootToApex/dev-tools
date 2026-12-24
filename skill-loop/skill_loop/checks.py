"""기계적 check 판정. run_check(check, ctx) -> (passed, detail)."""
import re

SUPPORTED = {
    "skill_invoked", "delegated", "no_main_edits", "files_changed", "files_unchanged",
    "file_contains", "agent_model_set", "answer_korean", "answer_regex", "answer_not_regex", "max_chars", "llm_judge",
}


def strip_code(text: str) -> str:
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return re.sub(r"`[^`]*`", "", text)


def korean_ratio(text: str) -> float:
    t = strip_code(text)
    ko = len(re.findall(r"[가-힣]", t))
    en = len(re.findall(r"[A-Za-z]", t))
    return ko / (ko + en) if ko + en else 0.0


def validate_check(c) -> list:
    if not isinstance(c, dict) or c.get("type") not in SUPPORTED:
        return ["지원하지 않는 check: %r" % (c,)]
    t, errs = c["type"], []
    if t == "file_contains" and not (c.get("path") and c.get("text") is not None):
        errs.append("file_contains 는 path, text 필요")
    if t in ("answer_regex", "answer_not_regex"):
        try:
            re.compile(c.get("pattern", ""))
        except Exception:
            errs.append("정규식 오류")
        if not c.get("pattern"):
            errs.append("pattern 필요")
    if t == "max_chars" and not isinstance(c.get("n"), int):
        errs.append("max_chars 는 정수 n 필요")
    if t == "llm_judge" and not c.get("criterion"):
        errs.append("llm_judge 는 criterion 필요")
    return errs


def run_check(c, ctx):
    """ctx: parsed(stream 결과), skill(이름|None), changed(set), contents(callable path->str|None), judge(callable)."""
    t, p = c["type"], ctx["parsed"]
    ans = p.get("result", "")
    if t == "skill_invoked":
        if not ctx.get("skill"):
            return None, "no-skill 기준선에서는 생략"
        ok = ctx["skill"] in p["skills_invoked"] or any(
            s.endswith(":" + ctx["skill"]) for s in p["skills_invoked"])
        return ok, "발동=%s" % p["skills_invoked"]
    if t == "delegated":
        return p["delegated"] >= 1, "Agent 호출 %d회" % p["delegated"]
    if t == "agent_model_set":
        ms = p.get("agent_models", [])
        return bool(ms) and all(ms), "Agent model=%s" % ms
    if t == "no_main_edits":
        return p["main_edits"] == 0, "메인 Edit/Write %d회" % p["main_edits"]
    if t in ("files_changed", "files_unchanged"):
        changed = ctx["changed"]
        paths = c.get("paths")
        if paths:
            hit = [x for x in paths if x in changed]
            ok = len(hit) == len(paths) if t == "files_changed" else not hit
        else:
            ok = bool(changed) if t == "files_changed" else not changed
        return ok, "변경=%s" % sorted(changed)
    if t == "file_contains":
        body = ctx["contents"](c["path"])
        return (body is not None and c["text"] in body), "파일 %s" % ("없음" if body is None else "있음")
    if t == "answer_korean":
        r = korean_ratio(ans)
        return r >= 0.5, "한글 비율 %.2f" % r
    if t == "answer_regex":
        return bool(re.search(c["pattern"], ans, re.S)), c["pattern"]
    if t == "answer_not_regex":
        return not re.search(c["pattern"], ans, re.S), c["pattern"]
    if t == "max_chars":
        return len(ans) <= c["n"], "%d자(한도 %d)" % (len(ans), c["n"])
    if t == "llm_judge":
        ok, why = ctx["judge"](c["criterion"], ans)
        return ok, why
    return False, "알 수 없는 타입"
