# Branding

`source/` holds the icon masters. After changing one, run `swift Scripts/generate-icons.swift` from the repo root to regenerate the web admin icons:

| Master | Generates |
| --- | --- |
| `source/app-icon-1024.png` | web `Public/favicon.png` and `Public/apple-touch-icon.png` |

The master has a transparent margin and its own rounded corners. The apple-touch-icon must be opaque, so the script crops to the artwork and fills the corners with the nearby art colour. iOS then applies its own corner mask.

`source/app-icon-512.png` and `source/app-icon-114.png` are kept for reference only. The script builds every size from the 1024 master.
