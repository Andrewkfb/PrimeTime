"""Port of `Sync/Eligibility.swift`: media problems that affect tuning and scheduling, and how to fix them."""
from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum

from primetime.providers.library_provider import ProviderStream
from primetime.sync.video_groups import deleting_path_extension, path_extension


class MediaProblem(StrEnum):
    """Media problems that affect tuning and scheduling. Ordered by declaration (Swift `Comparable`)."""

    #: Unsupported container, such as a file outside MP4, M4V and MKV.
    container = "container"
    #: Video isn't H.264 or HEVC, or there's no video stream.
    video = "video"
    #: Retained for cached assessments until the next library sync.
    videoTag = "videoTag"
    #: The first audio track uses an unsupported codec.
    audio = "audio"
    #: The provider no longer has the file.
    missing = "missing"
    #: The `moov` atom comes after `mdat`. A warning only: the item stays on channels.
    faststart = "faststart"
    #: The tuner needs a known runtime to seek and schedule file boundaries.
    runtime = "runtime"

    @property
    def blocks_playback(self) -> bool:
        """Every problem except `faststart` keeps the item off channels."""
        return self is not MediaProblem.faststart

    @property
    def summary(self) -> str:
        return _SUMMARIES[self]

    @property
    def order(self) -> int:
        return _ORDER[self]

    @classmethod
    def in_order(cls, problems: Iterable[MediaProblem]) -> list[MediaProblem]:
        """Swift `problems.sorted()`."""
        return sorted(problems, key=lambda problem: _ORDER[problem])

    @classmethod
    def parse(cls, raw: str) -> MediaProblem | None:
        """Swift `MediaProblem(rawValue:)`."""
        try:
            return cls(raw)
        except ValueError:
            return None


_ORDER = {problem: index for index, problem in enumerate(MediaProblem)}
_SUMMARIES = {
    MediaProblem.container: "Unsupported video container",
    MediaProblem.video: "Video codec isn't H.264 or HEVC",
    MediaProblem.videoTag: "HEVC is tagged hev1 instead of hvc1",
    MediaProblem.audio: "Unsupported audio codec",
    MediaProblem.missing: "File is missing from Jellyfin",
    MediaProblem.faststart: "Slow to start: the moov atom is at the end of the file",
    MediaProblem.runtime: "Jellyfin reports no usable runtime",
}


class Eligibility:
    extensions = frozenset({"mp4", "m4v"})
    video_codecs = frozenset({"h264", "hevc"})
    audio_codecs = frozenset({"aac", "ac3", "eac3", "dts", "opus", "flac", "mp3", "vorbis"})

    @staticmethod
    def mp4_path(path: str | None) -> bool:
        return path_extension(path or "").lower() in Eligibility.extensions

    @staticmethod
    def default_stream(type: str, streams: list[ProviderStream]) -> ProviderStream | None:  # noqa: A002 - Swift name
        """Swift `defaultStream(_:in:)`."""
        matching = [stream for stream in streams if stream.type == type]
        return next((stream for stream in matching if stream.isDefault), matching[0] if matching else None)

    @staticmethod
    def problems(path: str | None, container: str | None, streams: list[ProviderStream], missing: bool,
                 faststart: bool | None, runtime_ticks: int | None = None) -> list[MediaProblem]:
        """Problems found from the file name and stream info. `faststart` is the probe's result, if known."""
        problems: list[MediaProblem] = []
        ext = path_extension(path or "").lower()
        container_ok = True if container is None else any(c in container.lower() for c in ("mp4", "m4v", "mov"))
        matroska = ext == "mkv" and (True if container is None else container.lower() in ("mkv", "matroska"))
        if not matroska and (ext not in Eligibility.extensions or not container_ok):
            problems.append(MediaProblem.container)
        video = next((stream for stream in streams if stream.type == "Video"), None)
        if ((video.codec if video is not None else None) or "").lower() not in Eligibility.video_codecs:
            problems.append(MediaProblem.video)
        audio = next((stream for stream in streams if stream.type == "Audio"), None)
        if audio is not None and (audio.codec or "").lower() not in Eligibility.audio_codecs:
            problems.append(MediaProblem.audio)
        if missing:
            problems.append(MediaProblem.missing)
        if faststart is False and ext in Eligibility.extensions:
            problems.append(MediaProblem.faststart)
        if (runtime_ticks or 0) < 10_000_000:
            problems.append(MediaProblem.runtime)
        return problems

    @staticmethod
    def fix_command(path: str, problems: list[MediaProblem], streams: list[ProviderStream]) -> str | None:
        """A copyable ffmpeg command that fixes the item, or None when there's nothing to run (a missing file needs
        restoring or removing instead)."""
        problem_set = set(problems)
        if MediaProblem.missing in problem_set or MediaProblem.runtime in problem_set or not problem_set:
            return None
        input_path = Eligibility.shell_quoted(path)
        base = deleting_path_extension(path)
        output_path = base + ".fixed.mp4" if path_extension(path).lower() == "mp4" else base + ".mp4"
        output = Eligibility.shell_quoted(output_path)
        audio_args = "-c:a eac3 -b:a 640k" if MediaProblem.audio in problem_set else "-c:a copy"
        default_video = Eligibility.default_stream("Video", streams)
        is_hevc = default_video is not None and (default_video.codec or "").lower() == "hevc"
        if MediaProblem.video in problem_set:
            video_args = "-c:v libx264 -crf 18 -preset slow -pix_fmt yuv420p"
        else:
            video_args = "-c:v copy -tag:v hvc1" if is_hevc else "-c:v copy"
        if problem_set == {MediaProblem.faststart}:
            return f"ffmpeg -i {input_path} -map 0 -c copy -movflags +faststart {output}"
        return f"ffmpeg -i {input_path} -map 0:v:0 -map 0:a? {video_args} {audio_args} -movflags +faststart {output}"

    @staticmethod
    def advice(problems: list[MediaProblem]) -> str:
        """Swift `advice(for:)`."""
        problem_set = set(problems)
        if MediaProblem.missing in problem_set:
            return "Restore the file in Jellyfin's library folder, or remove it from the channels that use it."
        if MediaProblem.runtime in problem_set:
            return "Refresh this item's media information in Jellyfin, then sync PrimeTime."
        if MediaProblem.video in problem_set:
            return "Re-encode the video to H.264 (CRF 18) in an MP4."
        if MediaProblem.audio in problem_set:
            return "Keep the video and convert the audio to EAC3 640k."
        if MediaProblem.container in problem_set or MediaProblem.videoTag in problem_set:
            return "Remux into an MP4 without re-encoding."
        if MediaProblem.faststart in problem_set:
            return "Move the moov atom to the front without re-encoding."
        return ""

    @staticmethod
    def shell_quoted(value: str) -> str:
        return "'" + value.replace("'", "'\\''") + "'"
