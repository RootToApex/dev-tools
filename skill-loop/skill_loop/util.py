"""경로·JSON 추출·편집 폭 계산 등 공용 함수."""
import difflib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RUNS = ROOT / "runs"


def claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_HOME") or (Path.home() / ".claude"))


def skill_dir(name: str) -> Path:
    return DATA / "skills" / name


def slugify(s: str) -> str:
    s = re.sub(r"[^0-9A-Za-z가-힣]+", "-", s.strip().lower()).strip("-")
    return s or "theme"


def extract_json(text: str):
    """LLM 응답에서 JSON 하나를 꺼낸다. ```json 펜스 우선, 없으면 첫 {/[ 부터 끝 괄호까지."""
    m = re.search(r"```(?:json)?\s*\n(.*?)```", text, re.S)
    cands = [m.group(1)] if m else []
    cands.append(text)
    for c in cands:
        c = c.strip()
        try:
            return json.loads(c)
        except Exception:
            pass
        for o, cl in (("{", "}"), ("[", "]")):
            i, j = c.find(o), c.rfind(cl)
            if i != -1 and j > i:
                try:
                    return json.loads(c[i : j + 1])
                except Exception:
                    continue
    raise ValueError("JSON 을 찾지 못함: " + text[:200])


def changed_lines(old: str, new: str) -> int:
    """변경 줄 수 = 비동일 구간마다 max(삭제줄, 추가줄) 합."""
    a, b = old.splitlines(), new.splitlines()
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    n = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            n += max(i2 - i1, j2 - j1)
    return n


def parse_frontmatter(md: str):
    """(dict, body). 단순 key: value 만 지원."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", md, re.S)
    if not m:
        return {}, md
    fm = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip().strip("'\"")
    return fm, m.group(2)


def validate_skill_md(md: str, name: str = None, max_lines: int = 80):
    """문제 목록 반환(빈 리스트면 통과)."""
    errs = []
    fm, _ = parse_frontmatter(md)
    if not fm.get("name"):
        errs.append("frontmatter name 없음")
    elif name and fm["name"] != name:
        errs.append("frontmatter name 이 %r 이 아님" % name)
    if not fm.get("description"):
        errs.append("frontmatter description 없음")
    if len(md.splitlines()) > max_lines:
        errs.append("%d줄 초과" % max_lines)
    return errs


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path, default=None):
    if not Path(path).exists():
        return default
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_themes(*paths):
    """주제 목록 전체({"themes": [...]}). 앞에서부터 처음 있는 파일을 쓴다. 하나도 없으면 마지막 경로를 대며 mine 을 안내하고 끝낸다."""
    f = next((Path(p) for p in paths if Path(p).exists()), Path(paths[-1]))
    data = read_json(f)
    if data is None:
        raise SystemExit("주제 목록 없음: %s (mine 을 먼저 실행)" % f)
    return data


def read_skill_md(sd: Path, version="v0"):
    """스킬 폴더의 <version>/SKILL.md 본문. 없으면 먼저 할 일을 한 줄로 알리고 끝낸다."""
    f, name = Path(sd) / version / "SKILL.md", Path(sd).name
    if not f.is_file():
        raise SystemExit("스킬 없음: %s (가져온 스킬이면 import --skill %s, 새 스킬이면 gen --theme <주제 id>, "
                         "버전을 잘못 줬으면 --version 확인)" % (f, name))
    return f.read_text(encoding="utf-8")


def read_task_def(sd: Path):
    """스킬 폴더의 tasks.json 전체({"tasks": [...], ...}). 없으면 먼저 돌릴 명령을 한 줄로 알리고 끝낸다."""
    f, name = Path(sd) / "tasks.json", Path(sd).name
    data = read_json(f)
    if data is None:
        raise SystemExit("과제 없음: %s (새 스킬이면 gen --theme <주제 id>, 가져온 스킬이면 "
                         "import --skill %s 다음 gen-tasks --skill %s 를 먼저 실행)" % (f, name, name))
    return data
