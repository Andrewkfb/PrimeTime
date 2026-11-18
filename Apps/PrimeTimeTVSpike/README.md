# Manual Apple TV handoff probe

Retained test app for M0: plays direct Jellyfin MP4s back to back, including a mid-file start, to judge visible and audible handoff gaps. Open `PrimeTimeTVSpike.xcodeproj`, configure the probe privately, and run its scheme on the intended Apple TV. No `check-*.sh` script runs this physical-TV app; simulator compilation does not accept handoffs.

For generated-media checks of the production player on macOS, see `../../Tests/PlaybackProbes/README.md`.
