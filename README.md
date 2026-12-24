# dev-tools

직접 만들어 쓰는 작은 도구 모음. 폴더마다 도구 하나이고, 쓰는 법은 각 폴더의 README 에 있습니다.

| 폴더 | 하는 일 | 필요한 것 | 주의 |
| --- | --- | --- | --- |
| [skill-loop](skill-loop/README.md) | 반복된 지적을 모아 스킬로 만들고 실측해 고칩니다 | Python 3.9 이상, Claude Code | 프롬프트 기록을 모델에 보내고, 모델이 만든 과제를 확인 없이 실행합니다 |
| [jarvis-calendar](jarvis-calendar/README.md) | 공유 폴더로 받은 요청을 macOS 캘린더에 반영합니다 | macOS 14 이상, Swift | 실제 일정을 확인 없이 추가·수정·삭제합니다 |
| [voice-variants](voice-variants/README.md) | 녹음 하나로 느낌이 다른 음성 여러 개를 만듭니다 | Python 3.10 이상, C++ 컴파일러 | 같은 이름의 출력 파일을 덮어씁니다 |
| [colima-ondemand](colima-ondemand/README.md) | CI 작업이 있을 때만 맥의 컨테이너 VM 을 켭니다 | macOS, Colima, `gh` | VM과 러너를 실제로 켜고 끕니다 |

## 만든 방법

방향과 결정은 제가 맡고, 구현과 검토에는 Claude Code와 Codex를 썼습니다.

## 라이선스

[MIT](LICENSE)입니다.
