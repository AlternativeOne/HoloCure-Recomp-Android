"""Locate the Android NDK's LLVM bin directory.

Order: $ANDROID_NDK_BIN (the bin dir), then an SDK with ndk/<NDK_VERSION> from
$ANDROID_SDK / $ANDROID_HOME / $ANDROID_SDK_ROOT, then ~/Android/Sdk.
"""
import os
from pathlib import Path

NDK_VERSION = "26.1.10909125"


def ndk_bin() -> Path:
    env = os.environ.get("ANDROID_NDK_BIN")
    if env:
        return Path(env)
    sdk = next((os.environ[v] for v in ("ANDROID_SDK", "ANDROID_HOME", "ANDROID_SDK_ROOT")
                if os.environ.get(v)), None)
    sdk = Path(sdk) if sdk else Path.home() / "Android" / "Sdk"
    return sdk / "ndk" / NDK_VERSION / "toolchains" / "llvm" / "prebuilt" / "linux-x86_64" / "bin"
