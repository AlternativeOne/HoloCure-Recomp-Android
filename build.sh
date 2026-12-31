#!/usr/bin/env bash
# Build the Android APK (no game data inside; the app installs it from the itch.io zip).
#
#   ./build.sh                  build out/HoloCure-recomp.apk
#   ./build.sh --install        ... and install it on the connected phone (adb install -r)
#   ./build.sh --regen          re-translate HoloCure.exe first (slow, ~10 min)
#   ./build.sh -j 4             compile jobs (default 3, up to ~1.7 GB RAM each)
#   ./build.sh --serial IP:PORT adb device to install to (or set ADB_SERIAL)
#
# Toolchain locations (override with environment variables):
#   ANDROID_SDK      Android SDK with NDK 26.1.10909125 and platform-tools (required)
#   JAVA_HOME        JDK 17+ for Gradle
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${ANDROID_SDK:=}"
NDK_VER=26.1.10909125
: "${ANDROID_NDK_BIN:=$ANDROID_SDK/ndk/$NDK_VER/toolchains/llvm/prebuilt/linux-x86_64/bin}"
: "${JAVA_HOME:=/usr/lib/jvm/java-1.21.0-openjdk-amd64}"
export ANDROID_NDK_BIN JAVA_HOME
export LIBYOYO_A="$HERE/third_party/gamemaker-runtime-2023.800.0.410/libyoyo.a"

JOBS=3; REGEN=0; INSTALL=0; SERIAL="${ADB_SERIAL:-}"
while [ $# -gt 0 ]; do
    case "$1" in
        -j) JOBS="$2"; shift 2 ;;
        -j*) JOBS="${1#-j}"; shift ;;
        --regen) REGEN=1; shift ;;
        --install) INSTALL=1; shift ;;
        --serial) SERIAL="$2"; shift 2 ;;
        -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

step() { printf '\n== %s\n' "$*"; }
die()  { echo "error: $*" >&2; exit 1; }

GAME="$HERE/game"; RECOMP="$HERE/recomp"; APK="$HERE/apk"
ASSETS="$APK/app/src/main/assets"; JNILIB="$APK/app/src/main/jniLibs/arm64-v8a"

step "checking prerequisites"
[ -n "$ANDROID_SDK" ] || die "ANDROID_SDK is not set (export ANDROID_SDK=/path/to/android-sdk)"
command -v python3 >/dev/null || die "python3 not found"
python3 -c "import pefile, capstone" 2>/dev/null || die "python modules missing: pip install pefile capstone"
command -v ninja >/dev/null || die "ninja not found (apt install ninja-build)"
[ -x "$ANDROID_NDK_BIN/aarch64-linux-android24-clang" ] || die "NDK clang not found in $ANDROID_NDK_BIN (set ANDROID_SDK)"
[ -x "$JAVA_HOME/bin/java" ] || die "JDK not found at $JAVA_HOME (set JAVA_HOME)"
[ -f "$LIBYOYO_A" ] || die "missing $LIBYOYO_A"
for f in HoloCure.exe data.win audiogroup1.dat audiogroup2.dat; do
    [ -f "$GAME/$f" ] || die "missing game file game/$f"
done
command -v ccache >/dev/null || echo "note: ccache not installed; rebuilds will be slower"

step "game file list (the APK does not carry the game data)"
# size + SHA-256 of each file, so the launcher only accepts the build we translated
mkdir -p "$ASSETS" "$JNILIB" "$HERE/out"
# game data packaged by older versions of this script
rm -f "$ASSETS"/{game.droid,audiogroup1.dat,audiogroup2.dat,holocure.img,controllertypes.csv,controllerblacklist.csv,sdl2.txt}
BUILD_LABEL=$(sed -n 's/^Latest Build:[[:space:]]*//p' "$GAME/CHANGELOG.txt" 2>/dev/null | head -1 | tr -d '\r')
{
    echo "build ${BUILD_LABEL:-unknown}"
    # stored name     name in zip      required?
    while read -r dest src need; do
        f="$GAME/$src"
        if [ -f "$f" ]; then
            hash=-
            [ "$need" = required ] && hash=$(sha256sum "$f" | cut -d' ' -f1)
            echo "$dest $src $(stat -c %s "$f") $hash $need"
        elif [ "$need" = required ]; then
            die "missing game file game/$src"
        fi
    done <<'LIST'
holocure.exe            HoloCure.exe            required
game.droid              data.win                required
audiogroup1.dat         audiogroup1.dat         required
audiogroup2.dat         audiogroup2.dat         required
controllertypes.csv     controllertypes.csv     optional
controllerblacklist.csv controllerblacklist.csv optional
LIST
} > "$ASSETS/gamefiles.txt"
cat "$ASSETS/gamefiles.txt"

if [ "$REGEN" = 1 ] || [ ! -d "$RECOMP/build/gen" ]; then
    step "translating HoloCure.exe (codegen)"
    (cd "$RECOMP" && python3 tools/codegen.py "$GAME/HoloCure.exe" build build/gen \
                   && python3 tools/gen_runner_libyoyo.py build runtime/runner_bind_libyoyo.c)
fi

step "native library (ninja -j$JOBS)"
(cd "$RECOMP" && python3 tools/gen_ninja.py --opt O0 >/dev/null && nice -n 10 ninja -j"$JOBS" arm64)
"$ANDROID_NDK_BIN/llvm-strip" --strip-unneeded -o "$JNILIB/libyoyo.so" "$RECOMP/build/librecomp.so"
echo "packaged as jniLibs/arm64-v8a/libyoyo.so (the runner's Java loads \"yoyo\")"

step "APK (gradle)"
echo "sdk.dir=$ANDROID_SDK" > "$APK/local.properties"
(cd "$APK" && nice -n 10 ./gradlew --no-daemon -q assembleRelease)
cp "$APK/app/build/outputs/apk/release/app-release.apk" "$HERE/out/HoloCure-recomp.apk"
ls -la "$HERE/out/HoloCure-recomp.apk"

if [ "$INSTALL" = 1 ]; then
    step "installing (adb install -r: keeps save data)"
    ADB="$ANDROID_SDK/platform-tools/adb"
    "$ADB" ${SERIAL:+-s "$SERIAL"} install -r "$HERE/out/HoloCure-recomp.apk"
fi
step "done: out/HoloCure-recomp.apk"
