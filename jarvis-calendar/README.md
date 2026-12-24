# jarvis-calendar

다른 프로그램이 macOS 캘린더를 조회하고 고칠 수 있게 해 주는 중계 앱입니다.
요청 프로그램이 공유 폴더에 요청 파일을 넣으면 앱이 1초마다 읽어 처리하고 결과 파일을 돌려줍니다.

**필요한 것**

- macOS 14 이상과 Swift 컴파일러(`swiftc`).
- 캘린더 주인 계정의 로그인 세션. 로그아웃하면 앱도 멈춥니다.
- 캘린더 **전체 접근** 권한.

**하지 않는 것**

- 네트워크 포트를 열지 않습니다. 요청 프로그램과는 파일로만 주고받습니다.
- 캘린더 자체를 만들거나 지우지 않습니다. 일정만 다룹니다.
- 반복 일정 전체를 한꺼번에 바꾸지 않습니다. 지정한 한 회차만 바꿉니다.

**요청이 오면 확인 창 없이 실제 캘린더에 일정을 추가·수정·삭제합니다.** 공유 폴더는 캘린더 주인과 `JARVIS_BOT_USER`로 지정한 계정만 열 수 있습니다. 그 계정에서 도는 프로그램은 모두 요청을 넣을 수 있습니다.

[첫 확인](#설치와-첫-확인) · [요청 종류](#요청-종류) · [요청과 결과 형식](#요청과-결과-형식) · [작동 방식](#작동-방식) · [제거](#제거)

---

## 설치와 첫 확인

캘린더 주인 계정으로 로그인해 이 폴더에서 실행합니다. 먼저 무엇을 할지 봅니다.

```sh
./build.sh --dry-run
JARVIS_BOT_USER=<요청 프로그램 계정> ./install.sh --dry-run
```

그대로 진행해도 되면 빌드하고 설치합니다.

```sh
./build.sh
JARVIS_BOT_USER=<요청 프로그램 계정> ./install.sh
```

1. 권한 창이 뜨면 **전체 접근 허용**을 고릅니다. 이미 거절했다면 **시스템 설정 → 개인정보 보호 및 보안 → 캘린더**에서 JarvisCalendarRelay를 켭니다.
2. `~/Library/Logs/jarvis-calendar-relay.log`에 `캘린더 중계를 시작했습니다.`가 있는지 봅니다.
3. 읽기만 하는 요청을 하나 넣어 봅니다.

   ```sh
   cd /Users/Shared/jarvis-calendar
   id=$(python3 -c 'import uuid; print(uuid.uuid4().hex)')
   printf '{"v":1,"id":"%s","op":"calendars","created_at":"%s+09:00"}' \
     "$id" "$(TZ=Asia/Seoul date +%FT%T)" > "requests/.$id"
   mv "requests/.$id" "requests/$id.json"
   sleep 2; cat "results/$id.json"
   ```

   `"ok":true`와 캘린더 목록이 나오면 됩니다. `no_permission`이면 1번 권한을 다시 확인합니다.

`install.sh`는 앱을 `~/Applications/`에, 자동 실행 설정을 `~/Library/LaunchAgents/`에 두고 공유 폴더를 만듭니다. 다시 실행하면 앱을 바꿔 끼웁니다.

공유 폴더의 기본 위치는 `/Users/Shared/jarvis-calendar`입니다. 바꾸려면 `JARVIS_CALENDAR_DIR`에 절대 경로를 넣어 `install.sh`를 실행하고, 요청 프로그램에도 같은 경로를 알려 줍니다. 맨 위 폴더는 700으로 닫고 요청 프로그램 계정에만 접근 규칙(ACL)으로 엽니다. 요청 프로그램 계정 이름은 `JARVIS_BOT_USER`로 넣습니다(필수).

---

## 요청 종류

| `op` | 효과 | 결과 |
| --- | --- | --- |
| `calendars` | 읽기만 합니다 | 캘린더 이름, 쓰기 가능 여부, 기본 캘린더 여부 |
| `list` | 읽기만 합니다. 최대 31일 | 시작 시각 순서의 일정 목록 |
| `add` | **일정을 추가합니다.** 같은 캘린더에 제목·시각이 같은 일정이 있으면 추가하지 않습니다 | 추가했거나 이미 있던 일정 |
| `update` | **보낸 항목만 바꿉니다** | 바뀐 일정 |
| `delete` | **일정을 지웁니다** | 지운 일정의 `id`·제목·시각 |

---

## 요청과 결과 형식

요청은 `requests/<id>.json`, 결과는 `results/<id>.json`입니다.

**모든 요청에 넣는 항목**

| 항목 | 값 |
| --- | --- |
| `v` | `1` |
| `id` | 하이픈을 뺀 UUID v4(32자). 파일 이름과 같아야 합니다 |
| `op` | 위 표의 다섯 가지 |
| `created_at` | 만든 시각. 이 순서대로 처리합니다 |

시각은 모두 `2026-01-31T09:00:00+09:00`처럼 한국 시간대를 붙여 씁니다. 소수점 아래 초는 있어도 됩니다.

**종류별 항목**

| `op` | 필수 | 선택 |
| --- | --- | --- |
| `calendars` | 없음 | 없음 |
| `list` | `start`, `end` | 없음 |
| `add` | `title`, `start`, `end`, `all_day`, `calendar`, `location`, `notes`. 뒤 셋은 값이 없으면 `null`로 보냅니다 | 없음 |
| `update` | `event_id`와 바꿀 항목 하나 이상 | `title`, `start`, `end`, `all_day`, `location`, `notes`, `occurrence_start` |
| `delete` | `event_id` | `occurrence_start` |

- 제목은 1~200자, `event_id`는 1~512자입니다. 종료는 시작보다 뒤여야 합니다.
- 종일 일정의 시작과 종료는 자정이고, 종료는 마지막 날의 **다음 날** 자정입니다.
- `add`의 `calendar`가 `null`이면 기본 캘린더에 넣습니다.
- `update`에서 `location`이나 `notes`를 `null`로 보내면 그 내용을 지웁니다. 시각을 일부만 보내면 기존 값과 합쳐서 검사합니다.
- 반복 일정의 회차들은 `id`가 같습니다. 고치거나 지울 때 `list`에서 받은 그 회차의 `start`를 `occurrence_start`에 넣습니다.

**결과**

성공하면 `ok`가 `true`이고 `calendars`, `events`, `event`, `deleted` 가운데 하나가 들어 있습니다. 일정에는 `id`, `title`, `start`, `end`, `all_day`, `calendar`가 있고, `list`와 `add`에는 반복 여부 `recurring`이, `list`에는 `location`이 더 붙습니다. 실패하면 `ok`가 `false`이고 `error`와 설명 `detail`이 있습니다.

| `error` | 뜻 |
| --- | --- |
| `no_permission` | 캘린더 전체 접근 권한이 없습니다 |
| `bad_request` | 항목이 빠졌거나 형식이 틀렸습니다. 반복 일정에 `occurrence_start`가 없을 때도 나옵니다 |
| `calendar_not_found` | 그 이름의 캘린더가 없습니다 |
| `calendar_readonly` | 읽기 전용 캘린더입니다 |
| `not_found` | 그 일정이나 회차가 없습니다 |
| `too_wide` | 조회 기간이 31일을 넘습니다 |
| `internal` | 캘린더에 저장하지 못했습니다 |

---

## 작동 방식

```mermaid
sequenceDiagram
  autonumber
  participant B as 요청 프로그램
  participant Q as 공유 폴더
  participant R as 중계 앱
  participant K as macOS 캘린더
  B->>Q: requests에 요청 파일
  loop 1초마다
    R->>Q: 요청을 만든 시각 순서로 읽기
  end
  alt id를 읽을 수 없음
    R->>Q: requests/bad로 옮김, 결과 없음
  else 형식 오류, 권한 없음, 기간 초과
    R->>Q: results에 실패 결과
  else 정상
    R->>K: 조회·추가·수정·삭제
    K-->>R: 처리 결과
    R->>Q: results에 결과 파일
  end
  R->>Q: 처리한 요청 파일 삭제, bad로 옮긴 것은 그대로
  B->>Q: 결과 파일 읽기
```

- 요청 프로그램은 요청을 숨김 파일(`.`으로 시작)로 다 쓴 다음 이름을 바꿔 넣습니다. 쓰는 도중에 읽히면 `bad`로 옮겨집니다.
- 결과 파일은 완성된 뒤에 나타나므로 요청 프로그램이 반쯤 쓰인 결과를 읽지 않습니다. 24시간이 지난 결과는 지웁니다.
- 같은 `id`의 결과가 이미 있으면 다시 처리하지 않습니다.
- 로그에는 성공 여부와 오류 코드만 남습니다. 일정 내용은 적지 않습니다.

### 왜 이렇게 만들었나

- **권한 분리** — 캘린더 권한은 이 앱에만 주고, 요청 프로그램은 정해진 다섯 가지 요청만 할 수 있습니다.
- **파일로 주고받기** — 계정이 달라도 폴더 권한만으로 이어지고, 앱이 잠시 꺼져 있어도 요청이 남습니다.
- **두 번 추가 방지** — 저장한 뒤 결과를 쓰기 전에 앱이 다시 시작될 수 있습니다. 그래서 같은 일정이 있으면 새로 넣지 않고 그 일정을 돌려줍니다.

---

## 시험

캘린더에 닿지 않는 자체 시험입니다. `자체 시험 통과`가 나오면 됩니다.

```sh
swiftc -Onone Sources/*.swift tests/run_tests.swift -o /tmp/relay_run_tests && /tmp/relay_run_tests
```

실제 저장까지 확인하는 시험은 따로 있습니다. **`중계 시험 …`이라는 임시 캘린더를 만들어 그 안에서만 쓰고, 끝나면 지웁니다.** `실제 저장 시험 통과`가 나오면 됩니다.

```sh
./live_save_test.sh
```

터미널 앱에 캘린더 전체 접근 권한이 없으면 멈춥니다. 그때는 `./live_save_test.sh --app`으로 시험 앱을 띄워 권한을 줍니다.

---

## 제거

이 폴더에서 자동 실행을 멈춘 뒤 파일을 지웁니다.

```sh
label=$(sed -n 's/^label=//p' install.sh)
launchctl bootout "gui/$(id -u)/$label"
rm ~/Library/LaunchAgents/"$label".plist
rm -r ~/Applications/JarvisCalendarRelay.app
```

공유 폴더는 요청 프로그램과의 연결을 끊고, 남은 요청과 결과가 필요 없는지 확인한 뒤 지웁니다.
