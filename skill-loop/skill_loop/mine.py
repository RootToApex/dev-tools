"""반복 요구 채굴."""
import datetime
import json
import re
from collections import defaultdict

from .llm import call_claude
from .util import DATA, claude_home, extract_json, slugify, write_json, parse_frontmatter

FILTER = re.compile(
    r"왜|하지\s*말|말라고|몇\s*번|제대로|멋대로|알아서|직접|서브\s*에이전트|추측|확인|한글|한국어|짧게|보류|갱신|"
    r"했잖아|라고\s*했|안\s*했|아니라|그만|금지|꼭|반드시|항상|매번|또\s|다시", re.I)
CHUNK = 300


def local_date(ms) -> str:
    return datetime.datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d")


def load_history(path=None):
    path = path or (claude_home() / "history.jsonl")
    items = []
    if not path.exists():
        return items
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            d = json.loads(line)
        except Exception:
            continue
        t = (d.get("display") or "").strip()
        if len(t) < 6 or t.startswith("/") or not FILTER.search(t):
            continue
        items.append({"source": "history", "date": local_date(d.get("timestamp", 0)),
                      "text": t, "project": d.get("project", "")})
    return items


def load_memory(root=None):
    root = root or (claude_home() / "projects")
    items = []
    for f in sorted(root.glob("*/memory/*.md")):
        if f.name == "MEMORY.md":
            continue
        txt = f.read_text(encoding="utf-8", errors="replace")
        fm, body = parse_frontmatter(txt)
        if fm.get("type") != "feedback":
            continue
        date = datetime.datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d")
        items.append({"source": "memory", "date": date, "text": body.strip(), "project": str(f)})
    return items


def chunk_prompt(chunk):
    lines = ["[%d] (%s) %s" % (i, it["source"], it["text"][:400].replace("\n", " ")) for i, it in chunk]
    return (
        "아래는 한 사용자가 AI 코딩 에이전트에게 한 발언(프롬프트 기록)과 그가 남긴 피드백 메모다.\n"
        "이 중 '같은 요구를 반복해서 한' 주제를 묶어라. 일회성 작업 지시는 제외하고, 에이전트의 행동 방식에 대한 "
        "지적·요구(예: 답변은 표로 줘라, 시킨 파일만 고쳐라, 끝나면 시험을 돌려라)만 대상이다.\n"
        "JSON 만 출력: {\"themes\":[{\"topic\":\"짧은 주제명\",\"demand\":\"한 줄 요구\",\"indices\":[발언번호,...]}]}\n\n"
        + "\n".join(lines))


def parse_chunk_response(text):
    data = extract_json(text)
    themes = data["themes"] if isinstance(data, dict) else data
    out = []
    for t in themes:
        if t.get("topic") and isinstance(t.get("indices"), list):
            out.append({"topic": str(t["topic"]), "demand": str(t.get("demand", "")),
                        "indices": [int(i) for i in t["indices"] if isinstance(i, int) or str(i).isdigit()]})
    return out


def norm_topic(s):
    return re.sub(r"[\s\-_·/]+", "", s.lower())


def merge_themes(chunk_results, items, min_count=5, max_quotes=30):
    """chunk_results: [[{topic,demand,indices}],...] (indices 는 items 전역 인덱스). 주제명 정규화 일치로 병합."""
    acc = {}
    for res in chunk_results:
        for t in res:
            k = norm_topic(t["topic"])
            a = acc.setdefault(k, {"topic": t["topic"], "demand": t["demand"], "idx": set()})
            a["idx"].update(i for i in t["indices"] if 0 <= i < len(items))
    themes = []
    for k, a in acc.items():
        its = sorted(a["idx"], key=lambda i: items[i]["date"])
        dates = sorted({items[i]["date"] for i in its})
        if len(dates) < min_count:
            continue
        quotes = [{"date": items[i]["date"], "source": items[i]["source"],
                   "text": items[i]["text"][:300]} for i in its[:max_quotes]]
        themes.append({"id": slugify(a["topic"]), "topic": a["topic"], "demand": a["demand"],
                       "count": len(dates), "occurrences": len(its), "dates": dates,
                       "quotes": quotes, "covered_by": None})
    themes.sort(key=lambda t: -t["count"])
    return themes


def coverage_prompt(themes):
    home = claude_home()
    parts = []
    g = home / "CLAUDE.md"
    if g.exists():
        parts.append("=== %s ===\n%s" % (g, g.read_text(encoding="utf-8")[:12000]))
    for f in sorted((home / "skills").glob("*/SKILL.md")):
        parts.append("=== %s ===\n%s" % (f, f.read_text(encoding="utf-8")[:1500]))
    ts = "\n".join("- %s: %s / %s" % (t["id"], t["topic"], t["demand"]) for t in themes)
    return ("아래 주제 각각이 이미 전역 규칙 문서(CLAUDE.md 또는 스킬)에 '규칙으로' 명시돼 있는지 판정하라.\n"
            "JSON 만 출력: {\"<id>\":{\"covered_by\":\"파일경로 또는 null\",\"reason\":\"한 줄\"}}\n\n[주제]\n%s\n\n[규칙 문서]\n%s"
            % (ts, "\n\n".join(parts)))


def parse_coverage(text, themes):
    data = extract_json(text)
    for t in themes:
        v = data.get(t["id"]) or {}
        cb = v.get("covered_by")
        t["covered_by"] = cb if cb and str(cb).lower() != "null" else None
        t["covered_reason"] = v.get("reason", "")
    return themes


def mine(min_count=5, llm=call_claude, out=None):
    items = load_history() + load_memory()
    print("수집: history %d + memory feedback %d" % (
        sum(i["source"] == "history" for i in items), sum(i["source"] == "memory" for i in items)))
    results = []
    indexed = list(enumerate(items))
    for s in range(0, len(indexed), CHUNK):
        chunk = indexed[s : s + CHUNK]
        try:
            results.append(parse_chunk_response(llm(chunk_prompt(chunk), "sonnet")))
        except Exception as e:
            print("청크 %d 실패: %s" % (s // CHUNK, e))
    themes = merge_themes(results, items, min_count)
    if themes:
        try:
            parse_coverage(llm(coverage_prompt(themes), "sonnet"), themes)
        except Exception as e:
            print("covered_by 판정 실패: %s" % e)
    out = out or DATA / "themes.json"
    write_json(out, {"min_count": min_count, "themes": themes})
    print("주제 %d개 -> %s" % (len(themes), out))
    try:
        from .merge import merge
        merge(out, out.parent / "themes_merged.json")
    except Exception as e:
        print("병합 실패(원본은 저장됨, `merge` 로 재시도): %s" % e)
    for t in themes:
        print("  %-30s 일수 %d  covered_by=%s" % (t["id"], t["count"], t["covered_by"]))
    return themes
