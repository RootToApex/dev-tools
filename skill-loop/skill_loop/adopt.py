"""사람이 직접 칠 때만 쓰는 설치 명령. 다른 모듈은 이 모듈을 import 하지 않는다."""
import datetime
import shutil

from .util import claude_home, read_json, skill_dir


def adopt(name, version="best"):
    sd = skill_dir(name)
    if version == "best":
        h = read_json(sd / "history.json")
        if not h:
            raise SystemExit("history.json 없음: improve 를 먼저 실행하거나 --version vN 지정")
        version = h["best"]
        if version == "none":
            raise SystemExit("best=none: 기준선을 넘은 버전이 없어 채택 비권장. 강제하려면 --version vN")
    src = sd / version / "SKILL.md"
    if not src.exists():
        raise SystemExit("없음: %s" % src)
    dst = claude_home() / "skills" / name
    if dst.exists():
        bak = claude_home() / "skills" / ("_bak-%s" % datetime.date.today().isoformat()) / name
        if bak.exists():
            shutil.rmtree(bak)
        bak.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(dst, bak)
        print("백업: %s" % bak)
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst / "SKILL.md")
    print("설치: %s (%s)" % (dst / "SKILL.md", version))
