# 운영 절차

설치, 설정 변경, VM 메모리 변경, 상시 가동 복귀, 문제 확인 절차입니다. 켜고 끄는 조건은 [규칙](policy/on-off.md)에 있습니다.

아래 명령은 따로 적지 않으면 운영 기기에서 VM을 소유한 계정으로 로그인해 실행합니다. `controllerctl`은 설치 폴더에서 실행합니다.

```sh
cd ~/Library/Application\ Support/colima-ondemand
```

## 다른 환경에서 쓸 때

다음 값은 설정 파일이 아니라 코드에 고정돼 있습니다. 적힌 저장소·SSH 별칭·계정은 예시 값입니다. 자기 환경에 맞게 고치고 설치합니다.

| 값 | 위치 |
| --- | --- |
| 조회할 GitHub 저장소 | `colima_ondemand/api.py`의 `ROOT` |
| 러너 서비스 이름의 소유자·저장소 부분 | `colima_ondemand/config.py`의 `units` |
| 원격 SSH 별칭, 계정, 홈 경로 | `install.sh` |
| 실행 파일·설정 파일의 절대 경로 | `launchd/com.colima.ondemand.plist` |
| Colima 경로와 프로필(`default`) | `colima_ondemand/runtime.py`의 `Colima` |
| Python 경로 | plist와 `controllerctl` 첫 줄. 함께 고칩니다 |
| 설치할 때 있는지 보는 `gh` 경로 | `install.sh`. 설정의 `gh_path`와 따로 고정돼 있습니다 |
| 날짜를 나누는 시간대(`Asia/Seoul`) | `colima_ondemand/events.py`의 `KST`, `colima_ondemand/core.py`의 `observe` |

서비스 이름은 `actions.runner.<소유자>-<저장소>.<접두사><번호>.service` 모양입니다. 러너마다 등록된 저장소가 다를 수 있습니다. 코드에 고정된 값은 1~3번과 4번 이후가 서로 다른 저장소입니다.

## 설정

`config.json` 한 파일입니다. 파일이나 항목이 없으면 `colima_ondemand/config.py`의 기본값을 씁니다.

```json
{"runner_count": 3, "runner_prefix": "node-", "gh_path": "/opt/homebrew/bin/gh"}
```

| 키 | 값 |
| --- | --- |
| `runner_count` | 켜고 끌 러너 서비스 수. 1 이상의 정수. 기본 3 |
| `runner_prefix` | 러너 이름 접두사. 영문·숫자·`_`·`-`. 기본 `node-`. [러너 개수 실험](../experiments/runner-count/README.md)은 이 기본값만 씁니다 |
| `gh_path` | `gh`의 절대 경로 |

- 위치는 환경 변수 `COLIMA_ONDEMAND_CONFIG`로 바꿀 수 있습니다. plist에도 같은 경로를 적습니다.
- 잘못된 값이나 모르는 키가 있으면 감시기가 `controller_unavailable`을 내고 끝납니다.
- 개수를 늘리기 전에 그 번호의 러너와 서비스를 먼저 등록해 둡니다. 감시기는 등록하지 않습니다.
- 인증 정보를 넣지 않습니다. 파일 권한은 `0600`으로 둡니다.

### 설정 바꾸기

1. `./controllerctl quiesce`를 실행하고 응답을 기다립니다.
2. [감시기를 내립니다](#감시기-올리고-내리기).
3. `config.json`을 고치고 감시기를 올립니다. 운영자 고정이 이어지므로 `PIN_ON`에서 시작합니다.
4. 러너가 GitHub에 온라인인지, 잡을 받는지 확인한 뒤 `./controllerctl unpin`을 실행합니다.

## 설치

### 1. 먼저 확인할 것

모두 읽기만 하는 명령입니다. `<소유자>/<저장소>`는 대상 저장소로 바꿉니다.

```sh
/opt/homebrew/bin/python3 --version
/opt/homebrew/bin/colima list --json
/opt/homebrew/bin/gh api --hostname github.com 'repos/<소유자>/<저장소>/actions/runs?status=queued&per_page=1' --jq .total_count
/bin/launchctl print-disabled "gui/$(id -u)"
/opt/homebrew/bin/colima ssh -- systemctl show --property=ActiveState --value <러너 서비스 이름>
/opt/homebrew/bin/colima ssh -- pgrep -x Runner.Worker
```

- `gh` 명령은 숫자를, `systemctl show`는 `active`를 내야 합니다. `pgrep`은 잡이 도는 동안에만 번호를 냅니다.
- VM 안의 계정이 `sudo -n systemctl start`와 `stop`을 비밀번호 없이 쓸 수 있어야 합니다.
- 기존 VM 자동 시작(`com.colima.autostart`)의 등록·비활성 상태를 적어 둡니다. 상시 가동으로 돌아갈 때 씁니다.
- 이미 설치돼 있으면 `quiesce` 응답을 받고 감시기를 내린 뒤, 설치 폴더의 사본을 남깁니다. 설치 스크립트는 코드를 덮어씁니다.

### 2. 복사

개발 기기의 `colima-ondemand` 폴더에서 실행합니다. 인자 없이 실행하면 안내만 내고 끝납니다.

```sh
/bin/sh install.sh --approved-copy
```

이 명령이 바꾸는 것:

- 설치 폴더, 로그 폴더, `~/Library/LaunchAgents/com.colima.ondemand.plist`를 만들거나 덮어씁니다. 폴더 권한은 `0700`, 파일은 `0600`이고 실행 파일 `controllerctl`만 `0700`입니다.
- 기존 `com.colima.autostart`를 비활성화하고 내립니다. 그 plist와 `config.json`은 지우지 않습니다.

원격 계정·홈 경로가 다르거나 `gh`가 없으면 아무것도 만들지 않고 멈춥니다. 감시기는 아직 뜨지 않습니다.

### 3. 켜고 지켜보기

1. [감시기를 올립니다](#감시기-올리고-내리기).
2. **5분 안에** `./controllerctl pin-on`을 실행합니다. 처음 뜬 감시기는 고정 없이 시작해 일이 없으면 VM을 끕니다.
3. 러너가 온라인인지, 잡을 받는지 확인합니다.
4. 자동 정지를 허용하려면 `./controllerctl unpin`을 실행하고 `status`에서 `pinned`와 `unpin_pending`이 모두 `false`가 되는지 봅니다.

## 감시기 올리고 내리기

```sh
# 올리기
/bin/launchctl enable "gui/$(id -u)/com.colima.ondemand"
/bin/launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.colima.ondemand.plist

# 내리기
/bin/launchctl bootout "gui/$(id -u)/com.colima.ondemand"
```

- 내리기 전에 `quiesce` 응답을 받습니다. 응답이 없거나 실패하면 내리지 않습니다.
- LaunchAgent라서 재부팅한 뒤 **로그인하기 전에는 돌지 않습니다.** 디스크 암호화(FileVault)를 켠 기기는 자동 로그인이 되지 않습니다.

## VM 메모리 바꾸기

감시기는 VM 설정을 바꾸지 않습니다. 직접 바꿀 때는 자동 정지와 겹치지 않게 합니다.

1. `quiesce` 응답을 받고 감시기를 내립니다.
2. 대기·실행 중인 잡과 `Runner.Worker`가 없는지 확인한 뒤 러너 서비스를 멈추고, 한 번 더 확인합니다. 잡이 있으면 서비스를 다시 켜고 그만둡니다.
3. `colima stop`으로 끕니다. `--force`는 쓰지 않습니다.
4. `~/.colima/default/colima.yaml`의 사본을 남기고 `memory`만 고칩니다.
5. `colima start`로 켜고 서비스가 모두 `active`인지 본 뒤 감시기를 올리고 `unpin`합니다.

되돌릴 때도 같은 순서로 합니다.

## 상시 가동으로 돌아가기

1. `./controllerctl quiesce`를 실행합니다. 응답이 오면 VM과 서비스가 켜져 있습니다. **응답이 없으면 다음으로 가지 않습니다.**
2. 감시기를 비활성화하고 내립니다.

   ```sh
   /bin/launchctl disable "gui/$(id -u)/com.colima.ondemand"
   /bin/launchctl bootout "gui/$(id -u)/com.colima.ondemand"
   ```

3. 러너가 온라인이고 잡을 받는지 확인합니다.
4. 설치 전에 VM 자동 시작을 쓰고 있었다면 되살립니다.

   ```sh
   /bin/launchctl enable "gui/$(id -u)/com.colima.autostart"
   /bin/launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.colima.autostart.plist
   ```

코드·상태·로그는 지우지 않아도 됩니다.

## 문제가 생기면

`./controllerctl status`와 오늘 로그를 먼저 봅니다.

```sh
tail -n 30 ~/Library/Logs/colima-ondemand/events-$(TZ=Asia/Seoul date +%F).jsonl
```

| 보이는 것 | 뜻과 할 일 |
| --- | --- |
| `controller_unavailable` | 감시기가 없거나 응답하지 않습니다. `launchctl print "gui/$(id -u)/com.colima.ondemand"`로 떠 있는지 봅니다. 뜨자마자 끝난다면 `config.json`의 값과 다른 감시기가 잠금을 잡고 있는지 확인합니다 |
| `control_failed` | 명령을 처리하지 못했고 `PIN_ON`이 됐습니다. 로그의 `error`를 봅니다 |
| `error`가 `gh_failed`, `http_401` 등 | GitHub 조회 실패. `gh` 로그인과 권한을 확인합니다. 고치면 저절로 풀립니다 |
| `rate_deferred` | 호출 한도 때문에 쉬는 중입니다. 기다리면 됩니다 |
| `services_not_active` | 러너 서비스가 덜 켜졌습니다. 감시기가 다시 켭니다. 되풀이되면 VM 안에서 `systemctl status`를 봅니다 |
| `guest_inspection_failed`, `vm_status_unknown` | VM 안이나 `colima list`를 읽지 못했습니다 |
| `start_exhausted: true` | 기동이 세 번 실패했습니다. 원인을 고친 뒤 `pin-on`으로 다시 시도합니다 |
| `PIN_ON`이 계속됩니다 | `manual_pinned`가 `true`면 `unpin`이 필요합니다. `false`면 되풀이되는 `error`를 고칩니다 |
| VM과 서비스는 켜졌는데 잡을 받지 않습니다 | GitHub에서 러너가 온라인인지 봅니다. 14일 넘게 연결하지 않은 러너는 GitHub가 등록을 지우므로 다시 등록합니다 |

잠금 파일을 지우거나 상태 파일을 고쳐서 고정을 풀지 않습니다.
