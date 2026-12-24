"""stream-json 이벤트 파싱."""
import json
from collections import Counter


def parse_stream(lines, collect_tools=False):
    r = {
        "skills_loaded": [], "main_tools": [], "sub_tool_counts": {},
        "skills_invoked": [], "delegated": 0, "agent_models": [],
        "main_edits": 0, "result": "", "cost": 0.0, "is_error": False,
        "permission_denials": [],
    }
    main, sub = Counter(), Counter()
    if collect_tools:
        r["tool_sequence"] = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            r["skills_loaded"] = list(ev.get("skills") or [])
        elif t == "assistant":
            is_main = ev.get("parent_tool_use_id") is None
            for c in (ev.get("message") or {}).get("content") or []:
                if not isinstance(c, dict) or c.get("type") != "tool_use":
                    continue
                name, inp = c.get("name", "?"), c.get("input") or {}
                if collect_tools and len(r["tool_sequence"]) < 750:
                    args = {k: str(inp[k])[:120] for k in
                            ("file_path", "path", "command", "pattern", "skill", "name", "model", "subagent_type", "description")
                            if k in inp}
                    r["tool_sequence"] = (r["tool_sequence"] + "%s %s %s\n" % (
                        "main" if is_main else "sub", name, json.dumps(args, ensure_ascii=False)))[:750]
                if not is_main:
                    sub[name] += 1
                    continue
                main[name] += 1
                if name == "Skill":
                    r["skills_invoked"].append(inp.get("skill") or inp.get("name") or "")
                elif name == "Agent":
                    r["delegated"] += 1
                    r["agent_models"].append(inp.get("model"))
                elif name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                    r["main_edits"] += 1
        elif t == "result":
            r["result"] = ev.get("result") or ""
            r["cost"] = ev.get("total_cost_usd") or 0.0
            r["estimated_usd"] = ev.get("total_cost_usd")
            r["is_error"] = bool(ev.get("is_error"))
            r["permission_denials"] = [
                d.get("tool_name", "?") if isinstance(d, dict) else str(d)
                for d in (ev.get("permission_denials") or [])
            ]
    r["main_tools"] = dict(main)
    r["sub_tool_counts"] = dict(sub)
    return r
