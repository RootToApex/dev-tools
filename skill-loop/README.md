# skill-loop

Claude Code에 되풀이해서 한 요구를 찾아 스킬로 만들고, 그 스킬이 실제로 지켜지는지 재서 고치는 명령줄 도구입니다.
스킬이 있을 때와 없을 때의 과제 통과율을 비교해, 기준선보다 나을 때만 채택을 권합니다. 이미 설치한 스킬도 같은 방법으로 고칩니다.

**필요한 것**

- Python 3.9 이상과 `git`. Python 외부 패키지는 쓰지 않습니다.
- 로그인된 `claude` 명령. 모델 호출은 모두 `claude -p`로 합니다.
- `integration`은 `/private/tmp`와 `/usr/bin/python3`을 쓰므로 macOS에서만 돕니다.

**하지 않는 것**

- 만든 스킬을 저절로 설치하지 않습니다. `adopt`를 직접 실행할 때만 `~/.claude/skills/`에 씁니다.
- 과제나 판정 기준을 저절로 고치지 않습니다. 과제가 잘못됐다고 보이면 보고서에 제안만 적습니다.

**`mine`은 `~/.claude`의 프롬프트 기록, 피드백 메모, 전역 `CLAUDE.md`와 설치된 스킬의 앞부분을 모델에 보내고, 원문 인용을 `data/`에 저장합니다.** `gen`·`gen-tasks`는 그 원문 인용을, `gen-tasks`·`improve`는 스킬 본문 전체를 다시 보냅니다. 셋 다 전역 규칙의 일부도 보냅니다. 저장소를 공유하기 전에 `data/`를 빼거나 내용을 확인합니다.

**`evaluate`·`improve`·`pipeline`·`pipeline-existing`·`integration`은 모델이 만든 과제를 `claude`로 돌리면서 파일 수정과 `python3`·`find` 같은 명령을 확인 창 없이 허용합니다.** 작업 위치는 임시 폴더지만 샌드박스가 아니라서 폴더 밖의 파일과 네트워크도 막지 않습니다. 중요한 자료가 없는 계정이나 가상 머신에서 돌리고, 먼저 `tasks.json`을 읽어 봅니다.

[첫 확인](#설치와-첫-확인) · [주요 명령](#주요-명령) · [작동 방식](#작동-방식) · [스킬 묶음 비교](#스킬-묶음을-통째로-비교하기) · [시험](#시험)

---

## 설치와 첫 확인

설치 과정은 없습니다. 이 폴더에서 시험을 먼저 돌립니다. 모델을 부르지 않으며 끝에 `OK`가 나오면 됩니다.

```sh
python3 -m unittest discover -s tests
python3 -m skill_loop --help
```

그다음 주제를 찾고 하나를 골라 스킬로 만듭니다. **여기부터 모델을 부릅니다.**

```sh
python3 -m skill_loop mine
python3 -m skill_loop gen --theme <주제 id>
python3 -m skill_loop improve --skill <만들어진 스킬 이름>
```

`mine`은 주제 id와 되풀이한 날 수를, `gen`은 만든 스킬 폴더를 출력합니다. `improve`가 끝나면 `best=v1`이나 `best=none`과 보고서 경로가 나옵니다.

---

## 주요 명령

| 명령 | 하는 일 | 쓰는 곳 |
| --- | --- | --- |
| `mine [--min-count 5]` | 서로 다른 날에 5일 이상 나온 요구를 주제로 묶고 비슷한 주제를 합칩니다 | `data/themes.json`, `data/themes_merged.json` |
| `merge` | 주제 합치기만 다시 합니다 | `data/themes_merged.json` |
| `gen --theme <id>` | 주제 하나로 스킬 초안과 과제 5개를 만듭니다 | `data/skills/<이름>/` |
| `evaluate --skill <이름>` | 과제를 돌려 점수를 냅니다. `--version v0`, `--split train\|val\|all`, `--no-skill` | `runs/` |
| `improve --skill <이름>` | 재고 고치기를 되풀이합니다. `--max-iters 3`, `--candidates 1`, `--lessons` | `data/skills/<이름>/`, `runs/` |
| `pipeline [--top 3]` | `mine` → `gen` → `improve`를 이어서 합니다. `--themes id1,id2`를 주면 `mine`을 건너뜁니다 | 위와 같음 |
| `import --skill <이름>` | 설치된 스킬을 복사해 옵니다. 다시 가져오려면 `--force` | `data/skills/<이름>/` |
| `gen-tasks --skill <이름>` | 가져온 스킬용 과제 5개를 만듭니다. 먼저 `mine`을 한 번 돌려야 합니다 | `data/skills/<이름>/tasks.json` |
| `pipeline-existing --skills a,b` | `import` → `gen-tasks` → `improve`를 이어서 합니다 | 위와 같음 |
| `integration …` | [스킬 묶음을 통째로 잽니다](#스킬-묶음을-통째로-비교하기) | `runs/` |
| **`adopt --skill <이름>`** | **스킬을 설치합니다.** 기본은 `best` 버전, `--version v2`로 지정할 수 있습니다 | `~/.claude/skills/<이름>/SKILL.md` |

- `adopt`는 기존 스킬 폴더를 `~/.claude/skills/_bak-<날짜>/`에 복사한 뒤 `SKILL.md`만 바꿉니다. 같은 날 다시 실행하면 그날의 백업을 덮어씁니다.
- `gen-tasks`는 과제 하나에 "하위 에이전트에 맡겼는가" 판정을 넣습니다. 그런 규칙을 쓰지 않으면 `tasks.json`에서 그 과제를 고칩니다.
- `best=none`이면 `adopt`가 거절합니다. `--version`으로 버전을 지정하면 그래도 설치합니다.
- 기본값의 `improve` 한 번은 `claude`로 과제를 최대 19번 실행합니다. 스킬 수정과 문장 판정에 쓰는 호출은 따로 듭니다.
- 필요한 파일이 없으면 파이썬 오류나 조용한 종료 대신 한 줄 안내와 오류 코드로 끝납니다. 모델은 부르지 않고 새 파일도 만들지 않습니다.
  - `tasks.json`(`evaluate`·`improve`·`integration`): 새 스킬이면 `gen --theme <id>`, 가져온 스킬이면 `import` 다음 `gen-tasks`입니다. `integration`은 스킬을 하나도 돌리기 전에 `--skills`의 과제를 모두 확인합니다.
  - 주제 목록(`merge`·`gen`·`gen-tasks`·`pipeline`): `mine`을 먼저 실행합니다. `gen`·`gen-tasks`는 `data/themes_merged.json`이 있으면 그것을, 없으면 `data/themes.json`을 읽습니다. `merge`는 `themes.json`, `pipeline`은 `themes_merged.json`만 읽습니다.
  - `SKILL.md`(`evaluate`·`gen-tasks`·`improve`): 가져온 스킬이면 `import`, 새 스킬이면 `gen`, `--version`을 잘못 줬으면 그 값을 확인합니다. `improve`는 기준선을 재기 전에 확인하고, `evaluate --no-skill`은 `SKILL.md` 없이도 돕니다.
  - 없는 주제 id(`pipeline --themes`): 하나라도 목록에 없으면 어떤 주제도 만들기 전에 없는 id를 모두 적고 끝납니다. 쉼표 뒤 공백은 무시하고, `--themes`를 주면 `mine`은 돌지 않습니다.

---

## 작동 방식

```mermaid
flowchart TD
  H[프롬프트 기록·피드백 메모] --> M["mine: 되풀이한 요구 찾기"]
  M --> G["gen: 스킬 초안 v0 + 과제 5개"]
  X[이미 설치한 스킬] --> I["import, gen-tasks"]
  G --> B[기준선과 v0 재기]
  I --> B
  B --> C{train을 모두 통과했거나<br/>횟수를 다 썼나}
  C -->|아니오| D["실패 원인을 나누고<br/>스킬 수정안 만들기"]
  D --> E[수정안을 train 과제로 재기]
  E --> F["점수가 오른 것만 남기기"]
  F --> C
  C -->|예| V[가장 나은 버전을 val 과제로 한 번 재기]
  V --> R{기준선보다 나은가}
  R -->|예| Y["best=버전"]
  R -->|아니오| N["best=none"]
  Y --> A["adopt: 직접 실행할 때만 설치"]
```

과제 5개는 고칠 때 보는 train 3개와 마지막 확인에만 쓰는 val 2개로 나뉩니다.

### 재는 방법

- 과제마다 임시 폴더에 예제 파일을 두고 git 저장소를 만든 뒤 `claude -p`를 돌립니다. 끝나면 폴더를 지웁니다.
- 판정은 되도록 기계로 합니다. 스킬을 불렀는지, 하위 에이전트에 맡겼는지, 어느 파일이 바뀌었는지, 답이 한국어인지 등을 봅니다. 전체 종류는 `skill_loop/checks.py`에 있습니다.
- 점수는 통과한 과제의 비율입니다. 권한이 거부돼 파일 결과를 확인할 수 없던 과제는 점수에서 뺍니다.
- 새 스킬의 기준선은 스킬이 없는 상태이고, 가져온 스킬의 기준선은 지금 설치된 원본입니다. 원본과 섞이지 않게 후보는 `<이름>-cand`로 설치하고 원본을 숨깁니다.
- 전역 `CLAUDE.md`와 다른 스킬은 그대로 적용됩니다. 이것까지 떼어 놓고 재려면 `integration`을 씁니다.

### 고치는 규칙

- 실패 원인은 네 가지로 나눕니다. A 스킬이 불리지 않음, B 불렸지만 따르지 않음, C 과제가 잘못됨, D 다른 규칙과 충돌.
- 한 번에 25줄까지만 바꿉니다. 스킬은 80줄 이내여야 하고, 원래 더 길었으면 원래 길이까지 허용합니다. 형식이 틀린 수정안은 이유를 붙여 한 번 더 받습니다.
- `--candidates K`는 회차마다 수정안을 K개 만들어 train 점수가 가장 높은 것을 고릅니다. 동점이면 먼저 만든 것을 씁니다.
- val 점수가 기준선보다 높거나, val이 같고 train이 높아야 `best`가 됩니다.
- `--lessons`는 관련 주제의 다른 스킬에서 채택된 수정 이유를 최대 3건 참고합니다. 스킬 원문은 넘기지 않습니다.

### 남는 기록

| 파일 | 내용 |
| --- | --- |
| `data/skills/<이름>/v*/SKILL.md` | 버전별 스킬. 같은 회차의 두 번째 후보부터는 `v1-c2`처럼 붙습니다 |
| `data/skills/<이름>/report.md` | 결론, 점수표, 실패 원인, 충돌, 과제 수정 제안 |
| `data/skills/<이름>/history.json` | 같은 내용의 원자료와 단계별 모델 호출 장부 |
| `runs/<시각>/` | 과제별 판정과 답변 앞부분 |

보고서의 USD는 `claude -p`가 알려 준 추정 비용입니다. 구독으로 쓰면 실제 청구액과 다릅니다.

### 왜 이렇게 만들었나

- **기준선과 비교** — 스킬 없이도 통과하는 과제라면 그 스킬은 필요 없습니다. 그래서 `best=none`도 정상 결과로 둡니다.
- **val 분리** — 고칠 때 본 과제로만 점수를 매기면 그 과제에만 맞는 스킬이 됩니다. val 내용은 수정 단계에 넘기지 않습니다.
- **조금씩 수정** — 한 번에 많이 바꾸면 무엇이 효과가 있었는지 알 수 없습니다.
- **수동 설치** — 전역 스킬은 모든 프로젝트에 영향을 주므로 설치는 따로 실행하게 했습니다.

---

## 스킬 묶음을 통째로 비교하기

`integration`은 스킬 여러 개와 `CLAUDE.md`를 함께 바꿨을 때를 잽니다. 묶음을 임시 프로젝트에 설치하고 전역 설정은 읽지 않습니다.

```sh
python3 -m skill_loop integration --set-dir /path/to/set --label new --skills skill-a,skill-b --dry-run
```

`--dry-run`은 모델을 부르지 않고 작업 폴더와 실행할 명령만 보여 줍니다. 그 작업 폴더는 끝나면 지워지므로 경로만 남습니다. 빼면 실제로 재서 `runs/<시각>-integration-<label>/`에 저장합니다.

| 인자 | 뜻 |
| --- | --- |
| `--set-dir` | 묶음 폴더의 절대 경로. `skills/`와 `CLAUDE.md`가 있어야 합니다 |
| `--label` | 결과 폴더에 붙일 이름 |
| `--skills` | 잴 스킬. 이 폴더의 `data/skills/<이름>/tasks.json`을 과제로 씁니다 |
| `--repeat` | 반복 횟수. 기본 1 |
| `--hooks` | 묶음의 `hooks/skill-gate`(`prompt_hint.py`·`pretool_gate.py`·`observe_skill.py`·`stop_check.py`·`report.py`)도 등록하고 훅이 남긴 기록을 모읍니다 |
| `--model` | 과제를 돌릴 모델. 기본 `opus` |

- 과제의 예제 파일에 `CLAUDE.md`가 있으면 묶음의 것과 부딪히므로 그 과제는 오류로 남습니다.
- 실행 전후로 `~/.claude`의 스킬·설정·훅 파일의 크기와 수정 시각을 비교해, 바뀐 것이 없는지 `global_untouched`에 적습니다.

---

## 시험

```sh
python3 -m unittest discover -s tests
```

가짜 모델과 평가기를 쓰므로 `claude`를 부르지 않습니다. 임시 파일은 `skill-loop/.harness-tmp/`와 한 단계 위 폴더의 `.harness-tmp/`에 생기며 일부가 남습니다. 지워도 됩니다.
