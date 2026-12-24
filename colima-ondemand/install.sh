#!/bin/sh
# 개발 기기에서 실행하면 운영 기기에 복사한다.
# --approved-copy 를 줄 때만 복사하고 기존 autostart 를 해제한다.
set -eu
if [ "${1-}" != "--approved-copy" ]; then
    printf '%s\n' '승인 필요: runbook의 배포 경로·ssh my-remote 사용자·autostart 해제를 확인한 뒤 --approved-copy로 실행'
    exit 1
fi
cd "$(dirname "$0")"
# 운영 계정이 개발 기기의 홈을 읽지 않도록 파일 내용을 전송한다.
# 원격 계정과 HOME이 다르면 어떤 디렉터리도 만들지 않는다.
ssh my-remote 'test "$(id -un)" = operator && test "$HOME" = /Users/operator && test -x /opt/homebrew/bin/gh'
tar --exclude=__pycache__ -cf - controller.py controllerctl colima_ondemand launchd/com.colima.ondemand.plist |
ssh my-remote 'set -eu
test "$(id -un)" = operator
test "$HOME" = /Users/operator
umask 077
code="$HOME/Library/Application Support/colima-ondemand"
agents="$HOME/Library/LaunchAgents"
logs="$HOME/Library/Logs/colima-ondemand"
mkdir -p "$code" "$agents" "$logs"
chmod 700 "$code" "$logs"
tar -xf - -C "$code"
find "$code" -type d -exec chmod 700 {} \;
find "$code" -type f -exec chmod 600 {} \;
chmod 700 "$code/controllerctl"
cp "$code/launchd/com.colima.ondemand.plist" "$agents/com.colima.ondemand.plist"
chmod 600 "$agents/com.colima.ondemand.plist"
domain="gui/$(id -u)"
/bin/launchctl disable "$domain/com.colima.autostart"
if /bin/launchctl print "$domain/com.colima.autostart" >/dev/null 2>&1; then
    /bin/launchctl bootout "$domain/com.colima.autostart"
fi
printf "%s\n" "복사·기존 autostart 해제 완료. 기존 plist와 config.json은 보존. 새 감시기 등록은 runbook을 따른다."
'
