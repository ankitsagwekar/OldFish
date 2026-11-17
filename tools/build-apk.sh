#!/usr/bin/env bash
# Rebuild the runtime payload from the latest Termux packages and package a new APK.
#
#   tools/build-apk.sh [baseline] [extra build_payload.py args...]
#
# The baseline is the runtime from a previous build that gets upgraded:
#   (none)        download the APK from this repo's latest GitHub release (needs `gh`)
#   vX.Y.Z        download the APK from that release tag
#   file.apk      use a local APK
#   file.tar.gz   use an already-extracted payload (jellyfin-bootstrap.tar.gz)
#
# Set OLDFISH_REPO=owner/name to download from a different repository.
set -euo pipefail
cd "$(dirname "$0")/.."

BASELINE="${1:-latest}"
[ $# -gt 0 ] && shift

export JAVA_HOME="${JAVA_HOME:-$HOME/Android/jdk17}"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/sdk}"
[ -f local.properties ] || printf 'sdk.dir=%s\n' "$ANDROID_HOME" > local.properties

BASE_DIR=build/baseline
mkdir -p "$BASE_DIR"

# Join an APK's split payload assets back into one tar.gz.
extract_from_apk() {
    local apk="$1" out="$2" tmp
    tmp="$(mktemp -d)"
    unzip -q "$apk" 'assets/jellyfin-bootstrap.tar.gz.part_*' -d "$tmp"
    cat "$tmp"/assets/jellyfin-bootstrap.tar.gz.part_* > "$out"
    rm -rf "$tmp"
    gzip -t "$out"
}

case "$BASELINE" in
    *.tar.gz)
        PAYLOAD="$BASELINE"
        ;;
    *.apk)
        PAYLOAD="$BASE_DIR/$(basename "$BASELINE" .apk).tar.gz"
        extract_from_apk "$BASELINE" "$PAYLOAD"
        ;;
    *)
        # Use the `origin` remote explicitly: `gh repo view` would pick `upstream` (Suz41/Fishbowl).
        REPO="${OLDFISH_REPO:-$(git remote get-url origin | sed -E 's#^(https://github\.com/|git@github\.com:)##; s#\.git$##')}"
        TAG="$BASELINE"
        [ "$TAG" = latest ] && TAG="$(gh release view --repo "$REPO" --json tagName --jq .tagName)"
        PAYLOAD="$BASE_DIR/baseline-$TAG.tar.gz"
        if [ ! -s "$PAYLOAD" ]; then
            echo "Downloading baseline APK from $REPO release $TAG ..."
            rm -f "$BASE_DIR"/*.apk
            gh release download "$TAG" --repo "$REPO" --pattern '*.apk' --dir "$BASE_DIR"
            extract_from_apk "$(ls "$BASE_DIR"/*.apk | head -1)" "$PAYLOAD"
            rm -f "$BASE_DIR"/*.apk
        fi
        ;;
esac
echo "Baseline payload: $PAYLOAD"

# Fresh package index every run so new Termux releases are picked up.
rm -f build/runtime/Packages.*
python3 -I tools/runtime/build_payload.py --baseline "$PAYLOAD" "$@"

./gradlew --no-daemon assembleRelease
echo
ls -l app/build/outputs/apk/release/*.apk
cat runtime.properties
