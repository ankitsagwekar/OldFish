#!/usr/bin/env bash
# Rebuild the runtime payload from the latest Termux packages and package a new APK.
#
#   tools/build-apk.sh [path/to/baseline.tar.gz] [extra build_payload.py args...]
#
# Baseline defaults to ../baseline/jellyfin-bootstrap-v1.4.6.tar.gz (extracted from the
# v1.4.6 release APK). Any previous build's build/runtime/jellyfin-bootstrap.tar.gz works too.
set -euo pipefail
cd "$(dirname "$0")/.."

BASELINE="${1:-../baseline/jellyfin-bootstrap-v1.4.6.tar.gz}"
shift || true

export JAVA_HOME="${JAVA_HOME:-$HOME/Android/jdk17}"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/sdk}"
[ -f local.properties ] || printf 'sdk.dir=%s\n' "$ANDROID_HOME" > local.properties

# Fresh package index every run so new Termux releases are picked up.
rm -f build/runtime/Packages.*
python3 -I tools/runtime/build_payload.py --baseline "$BASELINE" "$@"

./gradlew --no-daemon assembleRelease
echo
ls -l app/build/outputs/apk/release/*.apk
cat runtime.properties
