# 구조

감시기의 구성 요소, 한 순환의 판정, 상태 전이, 남기는 파일을 설명합니다. 시간·횟수 같은 규칙은 [켜고 끄는 규칙](../policy/on-off.md)에 있습니다.

## 구성 요소

| 파일 | 책임 |
| --- | --- |
| `controller.py` | 시작점. 잠금, 상태 복원, 30초 순환, 제어 소켓 |
| `colima_ondemand/core.py` | 상태 기계. 켜기·끄기·고정·복구 판단 |
| `colima_ondemand/api.py` | GitHub 실행·잡 조회, 페이지 검사, 호출 한도 |
| `colima_ondemand/runtime.py` | 외부 명령 실행. `colima`와 VM 안의 명령, 파일 잠금, 파일 쓰기 |
| `colima_ondemand/config.py` | 설정 파일 읽기, 서비스 이름 만들기 |
| `colima_ondemand/events.py` | 이벤트 로그, 일별 요약, 집계 |
| `controllerctl`, `colima_ondemand/cli.py` | 운영 명령 |
| `launchd/com.colima.ondemand.plist` | 로그인할 때 감시기를 띄우는 LaunchAgent |
| `install.sh` | 운영 기기로 복사하고 기존 VM 자동 시작을 해제 |

순환은 하나뿐이고 겹치지 않습니다. 한 순환이 길어지면 놓친 순환을 몰아서 돌리지 않습니다. 운영 명령도 같은 프로세스가 순환 사이에 처리합니다.

## 한 순환의 판정

```mermaid
flowchart TD
  A[순환 시작] --> B{"VM·잡·서비스를<br/>모두 확인했나"}
  B -->|아니오| P["PIN_ON으로 고정하고<br/>서비스·VM 복구"]
  B -->|예| C{고정 중인가}
  C -->|예| D{VM이 켜져 있나}
  D -->|예| K[켜 둔다]
  D -->|아니오| S[켜기]
  C -->|아니오| E{VM이 켜져 있나}
  E -->|아니오| F{Q나 I가 있나}
  F -->|예| S
  F -->|아니오| O[꺼 둔다]
  E -->|예| G{Q·I·Worker가 있나}
  G -->|예| R[유휴 시간 초기화]
  G -->|아니오| H{유휴 300초가 지났나}
  H -->|아니오| N[계속 센다]
  H -->|예| T[정지 순서 시작]
```

- 켜져 있는데 서비스가 하나라도 `active`가 아니면 확인 실패로 봅니다.
- `start_exhausted`가 켜져 있으면 고정 중에도 켜기를 시도하지 않습니다.
- 판정이 끝나면 VM 상태를 다시 읽어 로그에 남깁니다. 여기까지 성공해야 고정 해제 횟수에 듭니다.

## 상태

```mermaid
stateDiagram-v2
  [*] --> OFF : 상태 파일 없음
  [*] --> PIN_ON : 이전 상태 파일 있음
  OFF --> STARTING : 대상 잡 발생
  OFF --> ACTIVE : VM이 이미 켜져 있음
  STARTING --> ACTIVE : VM과 서비스 확인
  STARTING --> PIN_ON : 기동 시도 실패
  ACTIVE --> DRAINING : 유휴 300초
  DRAINING --> ACTIVE : 새 잡이나 잡 프로세스
  DRAINING --> STOPPING : 마지막 확인 통과
  STOPPING --> OFF : VM 정지 확인
  OFF --> PIN_ON : 확인 실패, pin-on
  ACTIVE --> PIN_ON : 확인 실패, pin-on
  DRAINING --> PIN_ON : 확인 실패
  STOPPING --> PIN_ON : 정지 실패
  PIN_ON --> STARTING : VM이 꺼져 있음
  PIN_ON --> ACTIVE : 고정 해제, VM 켜짐
  PIN_ON --> OFF : 고정 해제, VM 꺼짐
```

고정 중에 켜기에 성공하면 `ACTIVE`가 아니라 `PIN_ON`으로 돌아갑니다. 고정이 풀리는 조건은 [규칙](../policy/on-off.md#고정이-풀리는-조건)에 있습니다.

## 정지 순서

```mermaid
sequenceDiagram
  autonumber
  participant C as 감시기
  participant V as VM
  participant G as GitHub
  C->>V: 러너 서비스 정지
  C->>V: Worker 0, 서비스 전부 inactive 확인
  alt 잡 프로세스가 있거나 서비스가 덜 멈춤
    C->>V: 서비스를 다시 켜고 취소
  else 모두 멈춤
    C->>G: 잡 조회
    alt 새 잡 있음
      C->>V: 서비스를 다시 켜고 취소
    else 없음
      C->>V: Worker와 서비스 재확인
      C->>V: colima stop, 한 번만
      C->>V: 꺼졌는지 확인
      C->>G: 다시 조회, 잡이 있으면 바로 켜기
    end
  end
```

중간에 오류가 나면 `PIN_ON`으로 바뀌고 서비스를 다시 켭니다.

## 외부 명령

| 대상 | 방법 | 상한 |
| --- | --- | --- |
| GitHub | `gh api --method GET`. HTTP 상태와 헤더까지 받아 해석합니다 | 10초 |
| VM 상태 | `colima list --json`의 `default` 프로필 | 180초 |
| VM 켜기·끄기 | `colima start`, `colima stop` | 180초 |
| VM 안 | `colima ssh -- …`로 `pgrep -x Runner.Worker`, `systemctl show`, `sudo -n systemctl start·stop` | 180초 |

- 상한을 넘기면 자식 프로세스 묶음을 종료하고 확인 실패로 다룹니다.
- 자식 명령은 감시기의 잠금을 물려받습니다. 감시기가 죽어도 실행 중인 `colima` 명령이 끝날 때까지 새 감시기가 끼어들지 못합니다.

## 파일

`~/Library/Application Support/colima-ondemand/`

| 파일 | 내용 |
| --- | --- |
| `config.json` | [설정](../runbook.md#설정). 없으면 기본값 |
| `state.json` | `status`의 값과 이미 센 잡 목록. 다시 시작할 때 읽습니다 |
| `api-budget.json` | GitHub 호출 시각과 대기 종료 시각 |
| `controller.lock` | 중복 실행을 막는 잠금. 지우지 않습니다 |
| `control.sock` | `controllerctl`이 연결하는 소켓 |

`~/Library/Logs/colima-ondemand/`

| 파일 | 내용 |
| --- | --- |
| `events-YYYY-MM-DD.jsonl` | 이벤트 한 줄에 하나. 날짜는 한국 시간 |
| `summary-YYYY-MM-DD.json` | [일별 집계](#일별-집계). 이벤트에서 다시 계산할 수 있습니다 |

### 이벤트

| 묶음 | 이벤트 |
| --- | --- |
| 순환 | `cycle`, `snapshot`, `error`, `unpinned` |
| 켜기 | `start_requested`, `start_completed` |
| 끄기 | `drain_requested`, `drain_cancelled`, `stop_requested`, `stop_completed` |
| 잡 | `target_job`(처음 관측), `job_started`, `first_job`(기동 뒤 첫 잡), `first_job_warning`(대기 90초 초과) |

기록하는 항목은 `events.py`의 `FIELDS`에 있는 것뿐입니다. 그 밖의 값은 버립니다.

### 일별 집계

이벤트를 한 건 쓸 때마다 그 이벤트가 값을 바꿀 수 있는 날의 집계만 다시 만듭니다. 지난 로그 전체는 읽지 않습니다.

| 항목 | 범위 |
| --- | --- |
| 다시 쓰는 날 | 바로 앞의 VM 상태 기록이 있는 날부터. 보통 어제와 오늘입니다. 쉬었다 켜졌으면 마지막으로 돌던 날부터입니다 |
| 오래 기다린 잡 | `target_day`(잡을 처음 본 날)가 더 이르면 그날부터 다시 씁니다. 승인을 기다리는 잡은 며칠 뒤에 시작할 수 있습니다 |
| 읽는 로그 | 다시 쓰는 첫날부터 마지막 로그까지. 자정을 걸친 구간을 잇기 위해 그 앞의 VM 상태 기록이 있는 날까지 더 읽습니다 |
| 시계가 뒤로 간 경우 | 새 이벤트보다 뒤 날짜의 로그도 읽고, 그 날들의 집계도 다시 씁니다 |

- `malformed_events`는 일별 집계에서는 그날 로그 파일의 손상된 줄 수, `report`에서는 전체 로그의 손상된 줄 수입니다.
- `report`는 일별 집계를 쓰지 않고 로그 전체를 읽습니다. 집계 파일이 지워지거나 틀려도 `report` 결과는 같습니다.
- 범위 밖의 지난 집계는 지워져도 다시 만들지 않습니다.
- 시계가 이틀 이상 앞서갔다가 돌아온 사이에 잡이 시작했으면, 앞선 날짜의 집계에서 그 잡의 첫 잡 값이 빠질 수 있습니다. `report`에는 들어갑니다.
