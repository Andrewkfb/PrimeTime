#!/bin/sh
# Use the project's local Android tools when present; otherwise respect the caller's installation.
set -eu
project_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ -z "${JAVA_HOME:-}" ]; then
    for candidate in "$project_root"/.tools/jdk17/*/Contents/Home; do
        if [ -x "$candidate/bin/java" ]; then export JAVA_HOME="$candidate"; break; fi
    done
fi
if [ -z "${ANDROID_HOME:-}" ] && [ -d "$project_root/.tools/android-sdk" ]; then
    export ANDROID_HOME="$project_root/.tools/android-sdk"
fi
export GRADLE_USER_HOME="${GRADLE_USER_HOME:-$project_root/.tools/gradle-home}"
export ANDROID_USER_HOME="${ANDROID_USER_HOME:-$project_root/.tools/android-user}"
if [ "$#" -eq 0 ]; then set -- :core:test :app:assembleDebug :probe:assembleDebug :app:lintDebug :probe:lintDebug; fi
if [ -x "$project_root/.tools/gradle-8.11.1/bin/gradle" ]; then
    exec "$project_root/.tools/gradle-8.11.1/bin/gradle" -p "$project_root/Apps/PrimeTimeAndroid" "$@"
fi
exec "$project_root/Apps/PrimeTimeAndroid/gradlew" -p "$project_root/Apps/PrimeTimeAndroid" "$@"
