# colima-ondemand

GitHub Actions 자체 호스팅 러너가 들어 있는 Colima VM을 **일이 있을 때만 켜는** macOS용 감시기입니다.
30초마다 대기·실행 중인 잡을 조회해 잡이 생기면 VM을 켜고, 5분 동안 일이 없으면 러너 서비스를 멈춘 뒤 VM을 끕니다.

**필요한 것**

- macOS, Homebrew 경로(`/opt/homebrew/bin`)의 Python 3.9 이상·Colima·`gh`. Python 외부 패키지는 쓰지 않습니다.
- 대상 저장소의 Actions를 조회할 수 있는 `gh` 로그인.
- VM 안에 systemd 서비스로 미리 등록해 둔 러너와, 그 서비스를 켜고 끌 수 있는 비대화형 `sudo` 권한.
- 운영 기기에 SSH로 접속할 수 있는 개발 기기. 설치 스크립트가 SSH로 파일을 복사합니다. 한 대로 쓰려면 그 기기 자신을 SSH 대상으로 잡습니다.

**하지 않는 것**

- 감시기는 러너를 등록하거나 삭제하지 않습니다. 이미 있는 서비스를 켜고 끄기만 합니다. 따로 실행하는 [러너 개수 실험](experiments/runner-count/README.md) 도구는 러너를 등록하고 해제합니다.
- VM을 강제로 끄지 않습니다(`--force` 없음). 상태를 확인하지 못하면 끄지 않고 켜 둡니다.
- `gh` 인증 값을 읽거나 저장하지 않습니다. `gh`의 오류 출력과 응답 원문도 로그에 남기지 않습니다.

**실행하면 VM과 VM 안의 러너 서비스가 실제로 켜지고 꺼집니다.** 기본 프로필(`default`) VM을 통째로 끄므로 같은 VM에서 돌리던 다른 컨테이너도 함께 멈춥니다. 러너 전용 VM에서 씁니다. 대상 저장소와 배포 대상은 코드에 예시 값으로 고정돼 있어 다른 환경에서 쓰려면 [고쳐야 할 곳](docs/runbook.md#다른-환경에서-쓸-때)이 있습니다.

[첫 확인](#설치와-첫-확인) · [주요 명령](#주요-명령) · [작동 방식](#작동-방식) · [운영 절차](docs/runbook.md) · [문서 안내](#문서-안내)

---

## 설치와 첫 확인

이 폴더에서 VM이나 GitHub에 닿지 않는 모의 시험부터 돌립니다. 마지막 줄에 `OK`가 나오면 됩니다.

```sh
/usr/bin/python3 -m unittest discover -s tests -t .
```

설치는 [운영 절차](docs/runbook.md#설치)를 따릅니다. 설치한 뒤에는 운영 기기에서 상태를 읽습니다.

```sh
cd ~/Library/Application\ Support/colima-ondemand
./controllerctl status
```

아래 같은 JSON이 나오면 감시기가 응답하고 있는 것입니다. `q`·`i`는 대기·실행 중인 잡 수, `worker`는 VM 안에서 도는 잡 프로세스 수입니다.

```json
{
  "q": 0,
  "i": 0,
  "worker": 0,
  "rate_remaining": 4900,
  "state": "ACTIVE",
  "pinned": false,
  "manual_pinned": false,
  "unpin_pending": false,
  "start_exhausted": false
}
```

`controller_unavailable`이 나오면 감시기가 떠 있지 않은 것입니다. [문제가 생기면](docs/runbook.md#문제가-생기면)을 봅니다.

---

## 주요 명령

모두 설치 폴더의 `controllerctl`로 실행합니다.

| 명령 | 효과 |
| --- | --- |
| `status` | 읽기만 합니다. 감시기의 현재 상태를 보여 줍니다. |
| `report --days 14` | 읽기만 합니다. 로그를 모아 켜짐·꺼짐 시간, 기동 횟수, 첫 잡 지연을 집계합니다. 감시기가 꺼져 있어도 됩니다. |
| `pin-on` | **VM과 러너를 켜고** 자동 정지를 막습니다. `unpin` 전까지 풀리지 않습니다. |
| `quiesce` | `pin-on`과 같은 동작입니다. 감시기를 내리거나 바꾸기 전에 씁니다. |
| `unpin` | **자동 정지를 다시 허용합니다.** 접수만 바로 되고, 조회가 연속 2회 성공한 뒤 풀립니다. |

`pin-on`과 `quiesce`는 VM과 서비스가 켜진 것을 확인한 뒤에 응답합니다. 진행 중인 기동·정지가 있으면 최대 30분 기다립니다.

---

## 작동 방식

```mermaid
flowchart LR
  CLI[controllerctl] -->|제어 소켓| C
  GH[GitHub Actions API]
  subgraph host[운영 기기]
    CLI
    C[감시기 controller.py]
    F[(상태 파일·로그)]
    subgraph vm[Colima VM]
      S[러너 서비스 1..N]
      W[잡 프로세스 Runner.Worker]
    end
  end
  C -->|gh api, 읽기만| GH
  C -->|colima start·stop| vm
  C -->|systemctl start·stop| S
  C -->|실행 중인지 확인| W
  C --> F
```

감시기는 한 대만 돕니다. 파일 잠금을 얻지 못하면 바로 끝납니다.

### 켜고 끄는 순서

```mermaid
sequenceDiagram
  autonumber
  participant G as GitHub
  participant C as 감시기
  participant V as VM
  participant R as 러너 서비스
  loop 30초마다
    C->>G: 대기·실행 중인 잡 조회
  end
  Note over G,R: VM이 꺼져 있고 잡이 생기면
  C->>V: colima start
  C->>R: 서비스 시작 후 모두 켜졌는지 확인
  G->>R: 잡 배정
  Note over G,R: 잡도 잡 프로세스도 없는 채로 5분이 지나면
  C->>R: 서비스 정지
  C->>G: 마지막으로 잡 조회
  alt 그사이 새 잡이 있음
    C->>R: 서비스를 다시 켜고 정지 취소
  else 여전히 없음
    C->>V: colima stop
    C->>G: 곧바로 다시 조회, 잡이 있으면 다시 켬
  end
```

- 조회·VM·서비스 가운데 하나라도 확인하지 못하면 `PIN_ON` 상태로 바뀌어 자동 정지를 막습니다.
- GitHub 조회가 실패하는 동안에는 꺼진 VM을 켜지 않습니다.
- 상태 전이와 한 순환의 판정은 [구조](docs/sa/overview.md), 시간·횟수·고정 해제 조건은 [켜고 끄는 규칙](docs/policy/on-off.md)에 있습니다.

### 왜 이렇게 만들었나

- **메모리 반환** — VM은 CI가 쉬어도 한번 받은 메모리를 돌려주지 않습니다. 16GiB를 배정한 VM에서 `colima stop`에 4초, 다시 켜서 러너가 잡을 받기까지 19초가 걸려(1회 측정) 필요할 때만 켭니다.
- **러너 먼저 정지** — 서비스를 멈춘 다음 큐를 다시 확인해, 정지 직전에 들어온 잡이 끊기지 않게 합니다.
- **모르면 켜 둡니다** — 잘못 끄면 잡이 끊기고 잘못 켜 두면 메모리만 더 씁니다. 그래서 불확실할 때는 정지를 막습니다.
- **5분** — 짧은 틈마다 껐다 켜는 일을 줄이면서 긴 유휴 시간은 살립니다. [근거 표](docs/policy/on-off.md#유휴-시간을-5분으로-둔-이유)

---

## 시험

```sh
/usr/bin/python3 -m unittest discover -s tests -t .
/usr/bin/python3 -m unittest discover -s experiments/runner-count/tests -t .
```

둘째 시험에는 직접 넣어야 하는 [입력 파일](experiments/runner-count/README.md#시험)이 하나 있습니다. 둘 다 가짜 시계·API·VM을 씁니다. 실제 `gh` 응답, VM 안의 서비스 권한, 메모리 반환은 이 시험으로 확인되지 않으므로 설치할 때 직접 봅니다.

---

## 문서 안내

| 질문 | 문서 |
| --- | --- |
| 설치·설정 변경·제거는 어떻게 하나? | [운영 절차](docs/runbook.md) |
| 문제가 생기면 어디를 보나? | [문제가 생기면](docs/runbook.md#문제가-생기면) |
| 언제 켜고 끄며 실패하면 어떻게 되나? | [켜고 끄는 규칙](docs/policy/on-off.md) |
| 구성 요소·상태·파일·로그 형식은? | [구조](docs/sa/overview.md) |
| 러너를 몇 개 두는 게 좋은가? | [러너 개수 실험](experiments/runner-count/README.md) |
