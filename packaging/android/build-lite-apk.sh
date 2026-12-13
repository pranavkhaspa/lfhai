#!/usr/bin/env bash
# Build the dependency-free "lite" lfhai node APK (auto-join, no Gradle/NDK).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SRC="${SRC:-$ROOT/apps/android-lite/src}"
MANIFEST="${MANIFEST:-$ROOT/apps/android-lite/AndroidManifest.xml}"
OUT="${OUT:-$ROOT/dist/lfhai-node-0.2.0-autojoin.apk}"
LIB_SOURCE="${LIB_SOURCE:-$ROOT/dist/app-debug.apk}"
KS="${KS:-$HOME/.lfhai/debug.keystore}"
WORK="${WORK:-/tmp/lfhai-lite-build}"

SDK="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-/home/pro/Android/Sdk}}"
BT="${ANDROID_BUILD_TOOLS:-$SDK/build-tools/36.0.0}"
ANDROID_JAR="${ANDROID_JAR:-$SDK/platforms/android-37.0/android.jar}"

for tool in "$BT/aapt2" "$BT/d8" "$BT/zipalign" "$BT/apksigner"; do
  [[ -x "$tool" ]] || { echo "missing tool: $tool" >&2; exit 1; }
done
[[ -f "$ANDROID_JAR" ]] || { echo "missing android.jar: $ANDROID_JAR" >&2; exit 1; }
[[ -f "$MANIFEST" ]] || { echo "missing manifest: $MANIFEST" >&2; exit 1; }
command -v javac >/dev/null || { echo "missing javac" >&2; exit 1; }

if [[ ! -f "$KS" ]]; then
  mkdir -p "$(dirname "$KS")"
  keytool -genkeypair -keystore "$KS" -storepass android -keypass android \
    -alias androiddebugkey -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=Android Debug,O=Android,C=US" >/dev/null 2>&1
fi

rm -rf "$WORK"
mkdir -p "$WORK/classes" "$WORK/dex" "$WORK/libs"

if [[ ! -d "$WORK/libs/lib/arm64-v8a" ]]; then
  unzip -o -q "$LIB_SOURCE" 'lib/*' -d "$WORK/libs"
fi

mapfile -t JAVA_SOURCES < <(find "$SRC" -name '*.java')
echo "[1/5] compiling ${#JAVA_SOURCES[@]} java files"
javac --release 17 -classpath "$ANDROID_JAR" -d "$WORK/classes" "${JAVA_SOURCES[@]}"

echo "[2/5] dexing"
mapfile -t CLASS_FILES < <(find "$WORK/classes" -name '*.class')
"$BT/d8" --release --min-api 24 --lib "$ANDROID_JAR" \
  --output "$WORK/dex" "${CLASS_FILES[@]}"

echo "[3/5] linking resources + manifest"
"$BT/aapt2" link -o "$WORK/base.apk" -I "$ANDROID_JAR" --manifest "$MANIFEST"

echo "[4/5] packaging classes + native libs"
cp "$WORK/base.apk" "$WORK/unsigned.apk"
( cd "$WORK/dex" && zip -q "$WORK/unsigned.apk" classes.dex )
( cd "$WORK/libs" && zip -q -r "$WORK/unsigned.apk" lib )

echo "[5/5] aligning + signing"
"$BT/zipalign" -f 4 "$WORK/unsigned.apk" "$WORK/aligned.apk"
mkdir -p "$(dirname "$OUT")"
"$BT/apksigner" sign \
  --ks "$KS" --ks-pass pass:android --key-pass pass:android \
  --ks-key-alias androiddebugkey \
  --out "$OUT" "$WORK/aligned.apk"

"$BT/apksigner" verify "$OUT"
echo
echo "built: $OUT"
"$BT/aapt2" dump badging "$OUT" | grep -E "package:|versionCode|uses-permission: name='android.permission.FOREGROUND_SERVICE_DATA_SYNC'|uses-permission: name='android.permission.POST_NOTIFICATIONS'|native-code"
sha256sum "$OUT"
