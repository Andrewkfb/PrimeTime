# PrimeTime Android TV / Fire TV playback probe

The Media3 version of the tvOS spike in `Apps/PrimeTimeTVSpike`. It answers the same M0 question on Android hardware: can the player exact-seek into item A, play it, and hand off to a queued item B without a visible gap?

Enter two direct-play HTTP(S) MP4 URLs (A and B) and a start offset in seconds. The probe prepares A with B as the next playlist item. Once A's duration is known it exact-seeks to the offset, then plays. The URLs are not saved anywhere: the fields use `remember`, not saved instance state, and backups are disabled.

| Measurement | Source |
| --- | --- |
| Seek call → completion (READY) | `seekTo` → the player returns to `STATE_READY` |
| Request → first rendered A frame | Play pressed → `onRenderedFirstFrame` after the seek |
| Seek call → first rendered A frame | `seekTo` → the same callback |
| Last A → first B frame (proxy) | `onMediaItemTransition` (AUTO, into B) → B's `onRenderedFirstFrame` |

These are decoder/render callback timestamps, not measurements of the visible gap. The A→B number uses the item transition in place of the last A frame, and it can be slightly negative because both callbacks are posted to the main thread. Watch and listen for gaps on the TV and record them separately. Each line is also logged under the `PrimeTimeProbe` tag. Errors show a generic message and log only the Media3 error code, never the URL.

## Build

You need JDK 17 and the Android SDK (platform 35). Installing Android Studio gets you both.

The Gradle wrapper scripts aren't committed yet. To create them, either open this folder in Android Studio, which reads `gradle/wrapper/gradle-wrapper.properties`, or run this once with a locally installed Gradle:

```bash
gradle wrapper --gradle-version 8.11.1
```

Then build:

```bash
./gradlew assembleDebug
```

The APK is written to `app/build/outputs/apk/debug/app-debug.apk`. The minimum SDK is 25, so the probe runs on Fire OS 6 or later and on any Google TV device.

## Sideload to a Fire TV

1. On the Fire TV, open **Settings → My Fire TV → About** and select the device name seven times to unlock **Developer Options**.
2. In **Settings → My Fire TV → Developer Options**, turn on **ADB Debugging**.
3. Find the device's IP address under **Settings → My Fire TV → About → Network**.
4. Connect from the Mac (`brew install android-platform-tools` provides `adb` if Android Studio isn't installed), then accept the debugging prompt on the TV:

   ```bash
   adb connect 192.168.1.50:5555
   ```

5. Install, or reinstall over an earlier build:

   ```bash
   adb install -r app/build/outputs/apk/debug/app-debug.apk
   ```

6. Launch **PrimeTime Probe** from **Your Apps & Channels**, or from **Settings → Applications → Manage Installed Applications**.

Google TV works the same way. Unlock developer options with **Settings → System → About → Android TV OS build** (select it seven times), then turn on USB or wireless debugging.

### Prefilling the fields

Typing URLs with a remote is slow. As an alternative to the tvOS scheme's environment variables, you can pass the inputs as intent extras. The whole remote command is single-quoted for the device shell, so `&` in the URLs survives:

```bash
adb shell "am start -n com.andrewkfb.primetime.androidspike/.MainActivity --es SPIKE_URL_A 'http://jellyfin.local:8096/Videos/A/stream.mp4?static=true&api_key=…' --es SPIKE_URL_B 'http://jellyfin.local:8096/Videos/B/stream.mp4?static=true&api_key=…' --es SPIKE_OFFSET 30"
```

This puts the URLs, and any API key in them, in your shell history and in the activity's launch intent while the app runs. Use a short-lived or test key.

Follow the timings live:

```bash
adb logcat -s PrimeTimeProbe
```
