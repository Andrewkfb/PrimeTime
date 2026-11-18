# Manual Android TV handoff probe

Retained Media3 test app for comparing direct MP4/HLS starts and handoffs on Fire TV and Google TV. Build with `Scripts/android.sh :probe:assembleDebug` from the repository root; sideload the resulting probe APK and supply fixture/server addresses in the app. `Scripts/android-fixture.py` and `Scripts/generate-android-fixture.swift` provide the local fixture. No `check-*.sh` script runs this device app.

JVM tests and compiling the probe do not accept remote input, picture/audio or physical device handoffs. Follow the M8 Runbook in Foundry for device evidence.
