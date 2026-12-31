# Re;HoloCure

An unofficial Android (arm64) port of the Windows version of **HoloCure**, made by recompilation. **Beta** version - not fully tested.

The APK contains **no game data**. On first launch you give it your own copy of the game (Windows build: **5/7/2025**), and it unpacks the files into app storage.

| Launcher | Title screen |
|---|---|
| ![Launcher](screenshots/launcher.jpg) | ![Title screen](screenshots/title.jpg) |
| **Language select** | **Gameplay** |
| ![Language select](screenshots/language.jpg) | ![Gameplay](screenshots/gameplay.jpg) |

## Building

Requirements (Linux):

- Python 3 with `pefile` and `capstone` (`pip install pefile capstone`), plus `ninja`
- Android SDK with NDK `26.1.10909125`, build-tools and platform-tools
- JDK 17+
- From your GameMaker install (runtime `2023.800.0.410`):
  `yyc/android/arm64-v8a/lib/libyoyo.a` → `third_party/gamemaker-runtime-2023.800.0.410/`
- From the HoloCure Windows zip: the files listed in `game/put_game_files_here.txt` → `game/`
- A signing key. Create one, then describe it in `apk/keystore.properties`:

  ```sh
  keytool -genkeypair -keystore apk/app/release.keystore -storetype PKCS12 \
          -alias release -keyalg RSA -keysize 4096 -validity 10000
  ```
  ```properties
  storeFile=release.keystore
  storePassword=...
  keyAlias=release
  keyPassword=...
  ```

Build:

```sh
export ANDROID_SDK=/path/to/android-sdk
./build.sh                 # -> out/HoloCure-recomp.apk
./build.sh --install       # also adb install -r to the connected phone
./build.sh --regen         # re-translate HoloCure.exe first (~10 min)
./build.sh -j 4            # compile jobs (default 3, ~1.7 GB RAM each)
```

First build takes a while.

## Using

1. Install `HoloCure-recomp.apk` on an arm64 Android phone (Android 7.0+).
2. Download Windows version of HoloCure (build 5/7/2025) from itch.io.
3. Open Re;HoloCure, tap **Install** and pick the zip. No need to unpack it.
4. Tap **Play**. To replace the game files later, use **Reinstall**.

## Disclaimer

This is an unofficial fan project, not affiliated with or endorsed by Kay Yu, COVER Corporation or YoYo Games. I do not own HoloCure, hololive, GameMaker or any related names, characters, art, music or code. All rights belong to their respective owners.
