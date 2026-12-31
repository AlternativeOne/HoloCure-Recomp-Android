#!/usr/bin/env python3
"""Materialise a command-line-buildable Android project from the GameMaker runner template.

    python3 tools/make_apk_project.py OUT_DIR

Template: $GAMEMAKER_RUNTIME (runtime-2023.800.0.410 dir), else GameMaker's default cache.
Release signing reads OUT_DIR/keystore.properties (storeFile, storePassword, keyAlias,
keyPassword); create it yourself and never commit it.
"""
import os, re, shutil, subprocess, sys
from pathlib import Path

RT   = Path(os.environ.get("GAMEMAKER_RUNTIME") or
            Path.home()/".local/share/GameMakerStudio2-Beta/Cache/runtimes/runtime-2023.800.0.410")
TPL  = RT/"android/runner/ProjectFiles"
PKG  = "com.holocure.recomp"
OLD_PKG = "YYAndroidPackageDomain.YYAndroidPackageCompany.YYAndroidPackageProduct"

SUBS = {
    "YYAndroidPackageName": PKG,
    "YYAndroidCompileSDKVersion": "34",
    "YYAndroidMinSDKVersion": "24",          # matches our NDK target
    "YYAndroidTargetSDKVersion": "34",
    "YYAndroidBuildToolsVersion": 'buildToolsVersion "35.0.0"',
    "YYAndroidJavaMaxHeapSize": 'dexOptions { javaMaxHeapSize "4g" }',
    "YYAndroidProGuardMinifyEnabled": "false",   # never shrink: JNI entry points are found by name
    "YYAndroidProGuardShrinkResources": "false",
    "YYAndroidMajorVersion": "1",
    "YYAndroidMinorVersion": "0",
    "YYAndroidBuildVersion": "1",
    "YYAndroidInstallLocation": "auto",
    # whole-attribute injection point, not a value
    "YYAndroidIsGame": 'android:isGame="true"',
}

# Read signing secrets from keystore.properties instead of literals in build.gradle.
SIGNING_TPL = re.compile(r"signingConfigs\s*\{\s*release\s*\{.*?\}\s*\}", re.S)
SIGNING = """signingConfigs {
        release {
            // credentials live in keystore.properties next to settings.gradle (never commit it)
            def ks = new Properties()
            rootProject.file("keystore.properties").withInputStream { ks.load(it) }
            storeFile file(ks['storeFile'])
            storePassword ks['storePassword']
            keyAlias ks['keyAlias']
            keyPassword ks['keyPassword']
        }
    }"""

def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if not TPL.is_dir():
        sys.exit(f"GameMaker Android template not found at {TPL} (set GAMEMAKER_RUNTIME)")
    out = Path(sys.argv[1])
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    # ---- copy template, renaming the placeholder package path
    shutil.copytree(TPL, out/"app", dirs_exist_ok=True)
    jroot = out/"app/src/main/java"
    old = jroot/"YYAndroidPackageDomain/YYAndroidPackageCompany/YYAndroidPackageProduct"
    new = jroot/Path(*PKG.split("."))
    if old.is_dir():
        new.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), str(new))
        shutil.rmtree(jroot/"YYAndroidPackageDomain", ignore_errors=True)

    # ---- substitute placeholders everywhere text-ish
    n_files = 0
    for p in out.rglob("*"):
        if not p.is_file() or p.suffix not in (".java",".xml",".gradle",".pro",".properties"):
            continue
        try:
            s = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        o = s
        if p.name == "build.gradle":
            s = SIGNING_TPL.sub(lambda m: SIGNING, s, count=1)
        s = s.replace(OLD_PKG, PKG)
        for k, v in SUBS.items():
            s = s.replace("${%s}" % k, v)
        # any placeholder we did not define is an optional injection point
        s = re.sub(r"\$\{YY[A-Za-z_]*\}", "", s)
        if s != o:
            p.write_text(s, encoding="utf-8")
            n_files += 1

    # ---- settings + root gradle so this is a standalone build
    (out/"settings.gradle").write_text("include ':app'\n")
    (out/"build.gradle").write_text(
        "buildscript {\n"
        "  repositories { google(); mavenCentral() }\n"
        "  dependencies { classpath 'com.android.tools.build:gradle:7.4.2' }\n"
        "}\n"
        "allprojects { repositories { google(); mavenCentral() } }\n")
    (out/"gradle.properties").write_text(
        "org.gradle.jvmargs=-Xmx3g\n"
        "android.useAndroidX=true\n"
        "android.enableJetifier=true\n"
        "org.gradle.parallel=false\n"
        "org.gradle.daemon=false\n")

    print(f"  project      {out}")
    print(f"  package      {PKG}")
    print(f"  files edited {n_files}")
    print(f"  java sources {len(list((out/'app/src/main/java').rglob('*.java')))}")

if __name__ == "__main__":
    main()
