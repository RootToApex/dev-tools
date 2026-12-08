#!/bin/bash
# 실제 EventKit 저장 시험. 임시 캘린더 안에서만 쓰고 끝나면 지운다. 처음 실행하면 이 시험 앱의 캘린더 권한 창이 뜬다.
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
app=build/JarvisCalendarRelayLiveTest.app
out=build/live_save_test.out
rm -rf "$app"
mkdir -p "$app/Contents/MacOS"
cp tests/LiveSaveTest-Info.plist "$app/Contents/Info.plist"
swiftc -Onone Sources/*.swift Sources/App/CalendarAccess.swift tests/live_save_test.swift \
    -o "$app/Contents/MacOS/JarvisCalendarRelayLiveTest"
/usr/bin/codesign --force -s - "$app"
: > "$out"
# 권한을 이 시험 앱에 따로 받도록 터미널 자식이 아니라 앱으로 띄운다.
/usr/bin/open -W -n --stdout "$out" --stderr "$out" "$app"
cat "$out"
grep -qx '실제 저장 시험 통과' "$out"
