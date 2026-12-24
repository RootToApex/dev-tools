#!/bin/bash
# 실제 EventKit 저장 시험. 임시 캘린더 안에서만 쓰고 끝나면 지운다.
# 기본: 터미널에서 바로 실행한다. 터미널 앱에 캘린더 전체 접근 권한이 있어야 하고 권한 창은 뜨지 않는다.
# --app: 시험 앱으로 묶어 실행한다. 처음 실행하면 시험 앱의 캘린더 권한 창이 뜬다.
set -euo pipefail

mode=terminal
case "${1:-}" in
    "") ;;
    --app) mode=app ;;
    *) printf '사용법 %s [--app]\n' "$0" >&2; exit 2 ;;
esac
if (( $# > 1 )); then
    printf '사용법 %s [--app]\n' "$0" >&2
    exit 2
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
out=build/live_save_test.out
mkdir -p build
sources=(Sources/*.swift Sources/App/CalendarAccess.swift tests/live_save_test.swift)
if [[ "$mode" == terminal ]]; then
    binary=build/live_save_test
    swiftc -Onone "${sources[@]}" -o "$binary"
    "$binary" 2>&1 | tee "$out" || true
else
    app=build/JarvisCalendarRelayLiveTest.app
    rm -rf "$app"
    mkdir -p "$app/Contents/MacOS"
    cp tests/LiveSaveTest-Info.plist "$app/Contents/Info.plist"
    swiftc -Onone "${sources[@]}" -o "$app/Contents/MacOS/JarvisCalendarRelayLiveTest"
    /usr/bin/codesign --force -s - "$app"
    : > "$out"
    # 권한을 이 시험 앱에 따로 받도록 터미널 자식이 아니라 앱으로 띄운다.
    /usr/bin/open -W -n --stdout "$out" --stderr "$out" "$app"
    cat "$out"
fi
grep -qx '실제 저장 시험 통과' "$out"
