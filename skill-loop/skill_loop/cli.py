import argparse

from . import adopt as adopt_mod
from . import existing as ex
from . import evaluate as ev
from . import gen as gen_mod
from . import improve as imp
from . import integration as integration_mod
from . import mine as mine_mod
from .merge import merge as merge_themes_cmd, select_themes
from .util import DATA, read_themes


def pipeline(top=3, ids=None, candidates=1, lessons=False):
    if ids is None:
        mine_mod.mine()
    elif not ids:
        raise SystemExit("--themes 에 주제 id 가 없음 (id1,id2 로 지정)")
    merged = read_themes(DATA / "themes_merged.json")["themes"]
    for t in select_themes(merged, top, ids):
        print("== 주제 %s ==" % t["id"])
        name = gen_mod.gen(t["id"])
        imp.improve(name, candidates=candidates, lessons=lessons)
    print("adopt 는 하지 않음. 사람이 `adopt --skill <name>` 으로 설치.")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="skill_loop")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("mine"); p.add_argument("--min-count", type=int, default=5)
    p = sub.add_parser("gen"); p.add_argument("--theme", required=True)
    p = sub.add_parser("evaluate")
    p.add_argument("--skill", required=True); p.add_argument("--version", default="v0")
    p.add_argument("--split", choices=["train", "val", "all"], default="all")
    p.add_argument("--no-skill", action="store_true")
    p = sub.add_parser("integration")
    p.add_argument("--set-dir", required=True)
    p.add_argument("--label", required=True)
    p.add_argument("--skills", required=True, help="a,b,c")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--hooks", action="store_true")
    p.add_argument("--model", default="opus")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("improve"); p.add_argument("--skill", required=True)
    p.add_argument("--max-iters", type=int, default=3)
    p.add_argument("--candidates", type=int, default=1)
    p.add_argument("--lessons", action="store_true")
    p = sub.add_parser("adopt"); p.add_argument("--skill", required=True); p.add_argument("--version", default="best")
    p = sub.add_parser("pipeline"); p.add_argument("--top", type=int, default=3)
    p.add_argument("--themes", default=None, help="id1,id2 직접 지정(mine 생략)")
    p.add_argument("--candidates", type=int, default=1)
    p.add_argument("--lessons", action="store_true")
    sub.add_parser("merge")
    p = sub.add_parser("import"); p.add_argument("--skill", required=True); p.add_argument("--force", action="store_true")
    p = sub.add_parser("gen-tasks"); p.add_argument("--skill", required=True)
    p = sub.add_parser("pipeline-existing"); p.add_argument("--skills", required=True, help="a,b,c")
    p.add_argument("--max-iters", type=int, default=3)
    p.add_argument("--candidates", type=int, default=1)
    p.add_argument("--lessons", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "mine":
        mine_mod.mine(a.min_count)
    elif a.cmd == "gen":
        gen_mod.gen(a.theme)
    elif a.cmd == "evaluate":
        r = ev.evaluate(a.skill, a.version, a.split, a.no_skill)
        print("점수 %.2f (train %.2f / val %.2f) 비용 $%.3f\n결과: %s" % (
            r["score"], r["score_train"], r["score_val"], r["cost_usd"], r["path"]))
    elif a.cmd == "improve":
        imp.improve(a.skill, a.max_iters, candidates=a.candidates, lessons=a.lessons)
    elif a.cmd == "integration":
        integration_mod.integration(a.set_dir, a.label, a.skills, a.repeat, a.hooks, a.model, a.dry_run)
    elif a.cmd == "adopt":
        adopt_mod.adopt(a.skill, a.version)
    elif a.cmd == "pipeline":
        pipeline(a.top, None if a.themes is None else [i.strip() for i in a.themes.split(",") if i.strip()], candidates=a.candidates, lessons=a.lessons)
    elif a.cmd == "import":
        ex.import_skill(a.skill, a.force)
    elif a.cmd == "gen-tasks":
        ex.gen_tasks(a.skill)
    elif a.cmd == "pipeline-existing":
        ex.pipeline_existing([s.strip() for s in a.skills.split(",") if s.strip()], a.max_iters,
                             candidates=a.candidates, lessons=a.lessons)
    elif a.cmd == "merge":
        merge_themes_cmd()
    return 0
