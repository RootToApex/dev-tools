"""잘게 쪼개진 주제 병합 + testable 판정."""
from .llm import call_claude
from .util import DATA, extract_json, read_themes, write_json


def merge_prompt(themes):
    ts = "\n".join("- %s | %s | %s | %d일" % (t["id"], t["topic"], t["demand"], t["count"]) for t in themes)
    return (
        "아래는 사용자의 반복 요구 주제 목록이다(id | 주제 | 요구 | 일수). 너무 잘게 쪼개져 있다. "
        "의미가 같은 것끼리 묶어라(모든 id 는 정확히 한 그룹에 속해야 한다).\n"
        "각 그룹에 대해 testable 도 판정하라: 격리된 임시 폴더에서 `claude -p` 한 번으로 재현·판정 가능한가. "
        "외부 서비스·원격 저장소·배포·실기기가 있어야 하면 false.\n"
        "JSON 만 출력: {\"groups\":[{\"topic\":\"묶음 주제명\",\"demand\":\"한 줄 요구\",\"ids\":[...],"
        "\"testable\":true,\"reason\":\"한 줄\"}]}\n\n" + ts)


def merge_groups(themes, groups, max_quotes=30):
    by_id = {t["id"]: t for t in themes}
    seen, out = set(), []
    def build(members, topic, demand, testable, reason):
        members = sorted(members, key=lambda t: -t["count"])
        dates = sorted({d for t in members for d in t["dates"]})
        quotes, qs = [], set()
        for q in sorted((q for t in members for q in t["quotes"]), key=lambda q: q["date"]):
            if q["text"] not in qs:
                qs.add(q["text"]); quotes.append(q)
        cov = next((t["covered_by"] for t in members if t.get("covered_by")), None)
        return {"id": members[0]["id"], "topic": topic or members[0]["topic"],
                "demand": demand or members[0]["demand"], "count": len(dates), "dates": dates,
                "occurrences": sum(t.get("occurrences", 0) for t in members),
                "quotes": quotes[:max_quotes], "covered_by": cov,
                "merged_ids": [t["id"] for t in members],
                "testable": bool(testable), "reason": reason or ""}
    for g in groups:
        ms = [by_id[i] for i in g.get("ids", []) if i in by_id and i not in seen]
        seen.update(t["id"] for t in ms)
        if ms:
            out.append(build(ms, g.get("topic"), g.get("demand"), g.get("testable"), g.get("reason")))
    for t in themes:  # LLM 이 빠뜨린 주제는 단독 유지, testable 미판정=false
        if t["id"] not in seen:
            out.append(build([t], None, None, False, "병합 응답에서 누락(미판정)"))
    out.sort(key=lambda t: -t["count"])
    return out


def merge(src=None, dst=None, llm=call_claude):
    th = read_themes(src or DATA / "themes.json")["themes"]
    groups = extract_json(llm(merge_prompt(th), "sonnet"))
    groups = groups["groups"] if isinstance(groups, dict) else groups
    merged = merge_groups(th, groups)
    dst = dst or DATA / "themes_merged.json"
    write_json(dst, {"source_count": len(th), "themes": merged})
    print("주제 %d -> %d개 -> %s" % (len(th), len(merged), dst))
    return merged


def select_themes(themes, top=3, ids=None):
    """testable=true 만, count 내림차순. covered 여부로 미루지 않는다."""
    if ids:
        by = {t["id"]: t for t in themes}
        missing = [i for i in ids if i not in by]
        if missing:
            raise SystemExit("없는 주제 id: %s (주제 목록: data/themes_merged.json)" % ", ".join(missing))
        return [by[i] for i in ids]
    return sorted((t for t in themes if t.get("testable")), key=lambda t: -t["count"])[:top]
