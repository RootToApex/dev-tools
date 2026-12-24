# 러너 개수 실험

VM 안의 러너를 3·4·6개로 바꿔 가며 실제 CI를 돌려 대기 시간과 메모리를 재는 도구입니다.
부하는 동시에 여는 PR 수(2·4·8)이고, 러너 수와 곱한 9칸을 차례로 돕니다.

**실행하면 대상 저장소에 가지를 push하고 초안 PR을 엽니다.** 끝나면 자기가 만든 PR을 닫고 가지를 지운 뒤 러너를 3개로 되돌립니다. 운영 기기의 홈에 만든 `experiments/runner-count/results/…/load.git`은 지우지 않습니다. VM을 켜거나 끄지 않고 메모리 설정도 바꾸지 않습니다.

---

## 첫 확인

`colima-ondemand` 폴더에서 실행합니다. `--dry-run`은 외부에 닿지 않고 실행할 명령만 출력하며 모든 명령에 쓸 수 있습니다.

```sh
python3 experiments/runner-count/cli.py runners status --dry-run
```

실제로 돌리기 전에 갖출 것:

- 운영 기기에 비밀번호 없이 SSH로 접속되고, 그 기기의 `gh`가 대상 저장소의 PR·러너를 다룰 권한을 가집니다. SSH 별칭, 저장소, 경로는 `common.py`, `runners.py`, `load.py`, `recording.py`에 고정돼 있습니다. VM 계정 이름은 `runners.py`, 기준 가지(`dev`)는 `load.py`, 기다릴 워크플로 이름(`ci`)은 `driver.py`에 있습니다.
- 운영 기기에 대상 저장소의 체크아웃이 있습니다. 원격 주소를 읽을 때만 쓰고 고치지 않습니다.
- VM이 켜져 있고, 실험하는 동안 [감시기](../../README.md)가 VM을 끄지 않게 `pin-on`해 둡니다.
- 다른 CI가 돌지 않습니다. 칸마다 저장소의 실행이 모두 끝날 때까지 최대 120분 기다립니다.

---

## 실행 순서

`SOURCE`는 운영 기기 안의 체크아웃 절대 경로입니다.

```sh
SOURCE=/path/to/checkout
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
CLI=experiments/runner-count/cli.py

python3 $CLI run --source "$SOURCE" --stamp "$STAMP" --dry-run      # 계획만 출력
python3 $CLI run --source "$SOURCE" --stamp "$STAMP" --cell 2,3     # PR 2개, 러너 3개 한 칸
python3 $CLI analyze --stamp "$STAMP"

python3 $CLI runners register 4                                     # 5, 6도 같은 방법으로
python3 $CLI run --source "$SOURCE" --stamp "$STAMP" --resume       # 나머지 칸
```

| 명령 | 효과 |
| --- | --- |
| `runners status` | 읽기만 합니다 |
| `runners register\|unregister 4~6` | 러너를 등록하거나 해제합니다. 1~3번은 다루지 않습니다 |
| `runners set 3\|4\|6` | 그 개수만 켜고 나머지를 끕니다 |
| `run` | 9칸(또는 `--cell` 한 칸)을 돌고 분석까지 합니다. `--cooldown` 기본 180초 |
| `load create\|cleanup`, `record` | 부하·기록만 따로 돌리는 진단용 |
| `analyze` | 저장한 기록으로 `summary.csv`와 `summary.md`를 씁니다 |

- `register`는 1번 러너에서 실행 파일만 복사하고 인증 정보와 작업 폴더는 복사하지 않습니다. 이미 등록된 번호면 아무것도 하지 않습니다.
- `unregister`는 서비스를 지우고 등록을 해제하지만 폴더는 남깁니다.
- 등록 토큰은 SSH 표준 입력으로 넘깁니다. 파일·명령 인수·로그에는 남기지 않습니다.

---

## 한 칸이 도는 순서

```mermaid
flowchart LR
  A[다른 CI가 끝나길 기다림] --> B[러너 수 맞춤]
  B --> C[5초 간격 기록 시작]
  C --> D[가지 push 후<br/>초안 PR 동시 생성]
  D --> E{모든 잡 완료}
  E -->|완료| F[기록 정지, PR·가지 정리]
  E -->|중단 조건| F
  F --> G[쿨다운 뒤 다음 칸]
```

- **중단 조건**: 새 메모리 부족(OOM) 기록, VM 루트 여유 1.5GiB 미만, 러너 볼륨 여유 3GiB 미만, 120분 초과. 중단된 러너 수는 더 큰 부하에서 건너뜁니다.
- 오류나 `Ctrl-C`로 멈추면 같은 명령에 `--resume`을 붙여 잇습니다. 끝난 칸은 다시 돌지 않고, 멈춘 칸은 `-try2` 폴더에서 새로 합니다.
- 어떻게 끝나든 러너 3개로 되돌리려 합니다. 연결이 끊겨 되돌리지 못했으면 `runners set 3`을 직접 실행합니다. 결과는 `state.json`의 `restore`에 있습니다.
- 정리할 때는 기록해 둔 커밋과 같은 가지만 지웁니다. 기준 가지가 칸 사이에 바뀌면 비교가 깨지므로 멈춥니다.

---

## 결과

VM 6코어·16GiB, PR 2개를 동시에 연 칸만 쟀습니다. 칸마다 한 번이라 차이를 단정할 수 없고, PR 4·8개는 재지 않았습니다.

| 러너 | 실험 | 완료까지(초) | 잡 대기 p90(초) | VM 최대 사용(GiB) | OOM |
| ---: | --- | ---: | ---: | ---: | ---: |
| 3 | 1회차 | 818 | 698 | 12.7 | 0 |
| 3 | 3회차 | 973 | 455 | 9.8 | 0 |
| 4 | 1회차 | 822 | 358 | 11.2 | 0 |
| 4 | 2회차 | 600 | 336 | 13.6 | 0 |
| 6 | 2회차 | 665 | 159 | 13.3 | 0 |

- 러너가 많을수록 잡 대기는 짧았지만, 같은 회차의 완료 시간은 줄지 않았습니다.
- 1회차의 러너 6개는 러너 볼륨 여유가 3GiB 아래로 내려가 중단됐습니다.
- 메모리 필요량 추정은 잡이 도는 동안의 증가분을 모두 잡 하나의 몫으로 본 상한입니다. 5초 사이의 순간 최대는 알 수 없습니다.

칸마다 `load.json`(부하), `samples.csv`(자원), `jobs.json`(잡 기록)이 `results/<시각>/`에 남습니다.

---

## 시험

```sh
/usr/bin/python3 -m unittest discover -s experiments/runner-count/tests -t .
```

`test_marker_triggers_all_scopes_from_input`는 대상 저장소의 잡 선택 스크립트를 `inputs/ci-scope.py`에 두어야 돕니다. 공개본에는 넣지 않았으므로
파일이 없으면 이 시험 하나만 건너뜁니다.
