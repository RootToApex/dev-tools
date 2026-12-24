#!/bin/bash
set -euo pipefail

dry_run=false
case "${1:-}" in
    "") ;;
    --dry-run) dry_run=true ;;
    *) printf '사용법 %s [--dry-run]\n' "$0" >&2; exit 2 ;;
esac
if (( $# > 1 )); then
    printf '사용법 %s [--dry-run]\n' "$0" >&2
    exit 2
fi

run() {
    if "$dry_run"; then
        printf '%q ' "$@"
        printf '\n'
    else
        "$@"
    fi
}

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
label=com.local.jarvis-calendar-relay
built=build/JarvisCalendarRelay.app
app="$HOME/Applications/JarvisCalendarRelay.app"
agent="$HOME/Library/LaunchAgents/$label.plist"
shared="${JARVIS_CALENDAR_DIR-/Users/Shared/jarvis-calendar}"
domain="gui/$(id -u)"
bot_user="${JARVIS_BOT_USER:?요청 프로그램이 도는 맥 계정 이름을 JARVIS_BOT_USER에 넣으세요}"

if [[ "$shared" != /* ]]; then
    printf 'JARVIS_CALENDAR_DIR에 절대 경로를 지정하세요.\n' >&2
    exit 2
fi
if ! "$dry_run" && [[ ! -x "$built/Contents/MacOS/JarvisCalendarRelay" ]]; then
    printf '먼저 ./build.sh를 실행하세요.\n' >&2
    exit 1
fi

run mkdir -p "$HOME/Applications" "$HOME/Library/LaunchAgents"
run mkdir -p "$shared/requests/bad" "$shared/results"
run chgrp staff "$shared" "$shared/requests" "$shared/requests/bad" "$shared/results"
run chmod 2775 "$shared/requests" "$shared/requests/bad" "$shared/results"
# 맨 위 폴더를 닫고 요청 프로그램 계정에만 연다. 요청자를 가리지 않으므로 다른 계정이 일정을 읽거나 바꾸지 못하게 한다.
run chmod -N "$shared"
run chmod +a "user:$bot_user allow list,search,add_file,add_subdirectory,delete_child,readattr,writeattr,readextattr,writeextattr,readsecurity" "$shared"
run chmod 700 "$shared"

if "$dry_run"; then
    printf '등록된 경우 /bin/launchctl bootout %q\n' "$domain/$label"
elif /bin/launchctl print "$domain/$label" >/dev/null 2>&1; then
    run /bin/launchctl bootout "$domain/$label"
fi
run /usr/bin/ditto "$built" "$app"

if "$dry_run"; then
    printf 'RunAtLoad 및 KeepAlive가 켜진 LaunchAgent 설정 작성 %q\n' "$agent"
else
    cat > "$agent" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.local.jarvis-calendar-relay</string>
    <key>ProgramArguments</key>
    <array><string></string></array>
    <key>EnvironmentVariables</key>
    <dict><key>JARVIS_CALENDAR_DIR</key><string></string></dict>
    <key>LimitLoadToSessionType</key>
    <string>Aqua</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
</dict>
</plist>
PLIST
fi
run /usr/bin/plutil -replace ProgramArguments.0 -string "$app/Contents/MacOS/JarvisCalendarRelay" "$agent"
run /usr/bin/plutil -replace EnvironmentVariables.JARVIS_CALENDAR_DIR -string "$shared" "$agent"
run /bin/launchctl bootstrap "$domain" "$agent"
