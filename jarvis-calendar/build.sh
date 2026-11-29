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
app=build/JarvisCalendarRelay.app
run mkdir -p "$app/Contents/MacOS"
run cp Info.plist "$app/Contents/Info.plist"
run swiftc Sources/*.swift Sources/App/*.swift -o "$app/Contents/MacOS/JarvisCalendarRelay"
run /usr/bin/codesign --force -s - "$app"
