# Branding

`source/` holds the icon masters. After changing one, run `swift Scripts/generate-icons.swift` from the repo root to regenerate every platform asset:

| Master | Generates |
| --- | --- |
| `source/tv-icon-1280x768.png` | tvOS App Icon back layers (400×240, 800×480) and App Store icon (1280×768) |
| `source/tv-banner-1280x720.png` | Android TV launcher banner (320×180 dp, mdpi–xxhdpi) and `store/google-play-tv-banner-1280x720.png` |
| `source/app-icon-1024.png` | Android launcher icons (`mipmap-*/ic_launcher.png`), web `Public/favicon.png` and `Public/apple-touch-icon.png`, and `store/google-play-icon-512.png` |

The masters have transparent margins and their own rounded corners. tvOS back layers, the Android TV banner, Play Store art and the apple-touch-icon must be opaque, so the script crops to the artwork and fills the corners with the nearby art colour. Each platform then applies its own corner mask.

`source/app-icon-512.png` and `source/app-icon-114.png` are kept for reference only. The script builds every size from the 1024 master.

Still needed:

- Top Shelf art for tvOS (1920×720 and 2320×720 at @1x and @2x). The current images still show the earlier play-button mark.
- Layered tvOS icon art (2–5 layers, for example background, tiles and playhead) for parallax. Right now the flat art is in the back layer and the front layer is empty.
- Optional Android adaptive-icon foreground and background layers (108 dp).
