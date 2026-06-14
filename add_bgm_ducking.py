#!/usr/bin/env python3
"""
Add background music to an MP4 while keeping the original video audio intact.

The background music is automatically ducked by FFmpeg's sidechain compressor:
when the original video's audio is active, the music becomes quieter; when the
original audio is silent, the music returns to the configured volume.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}


@dataclass
class MediaInfo:
    duration: float
    has_audio: bool
    has_video: bool


def resolve_path(root: Path, path: Path) -> Path:
    return path if path.is_absolute() else root / path


def default_output_path(root: Path, video: Path) -> Path:
    output_dir = root / ("输出" if (root / "输出").is_dir() else "output")
    return output_dir / f"{video.stem}_with_bgm.mp4"


def run_json(cmd: List[str]) -> dict:
    result = subprocess.run(cmd, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return json.loads(result.stdout)


def ffprobe_info(path: Path) -> MediaInfo:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe not found in PATH")
    data = run_json(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,duration",
            "-of",
            "json",
            str(path),
        ]
    )
    duration = 0.0
    try:
        duration = float(data.get("format", {}).get("duration") or 0)
    except ValueError:
        duration = 0.0

    has_audio = False
    has_video = False
    for stream in data.get("streams", []) or []:
        codec_type = stream.get("codec_type")
        if codec_type == "audio":
            has_audio = True
        elif codec_type == "video":
            has_video = True
            if duration <= 0:
                try:
                    duration = float(stream.get("duration") or 0)
                except ValueError:
                    pass

    if duration <= 0:
        raise RuntimeError(f"Could not determine media duration: {path}")
    return MediaInfo(duration=duration, has_audio=has_audio, has_video=has_video)


def audio_format(label: str, duration: float, volume: float, pad: bool = False) -> str:
    filters = [
        f"{label}aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
        f"volume={volume:.6f}",
    ]
    if pad:
        filters.append("apad")
    filters.extend([f"atrim=0:{duration:.6f}", "asetpts=PTS-STARTPTS"])
    return ",".join(filters)


def build_filter(
    duration: float,
    has_original_audio: bool,
    music_volume: float,
    duck_threshold: float,
    duck_ratio: float,
    attack_ms: float,
    release_ms: float,
) -> str:
    music = audio_format("[1:a]", duration, music_volume, pad=False)
    if not has_original_audio:
        return f"{music}[aout]"

    original = audio_format("[0:a]", duration, 1.0, pad=True)
    duck = (
        f"[music][orig]sidechaincompress="
        f"threshold={duck_threshold:.6f}:"
        f"ratio={duck_ratio:.6f}:"
        f"attack={attack_ms:.6f}:"
        f"release={release_ms:.6f}:"
        "makeup=1"
        "[ducked]"
    )
    mix = "[orig][ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]"
    return f"{original}[orig];{music}[music];{duck};{mix}"


def add_background_music(
    video: Path,
    music: Path,
    output: Path,
    music_volume: float,
    duck_threshold: float,
    duck_ratio: float,
    attack_ms: float,
    release_ms: float,
    audio_bitrate: str,
    overwrite: bool,
) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH")

    video_info = ffprobe_info(video)
    music_info = ffprobe_info(music)
    if not video_info.has_video:
        raise RuntimeError(f"Input video has no video stream: {video}")
    if not music_info.has_audio:
        raise RuntimeError(f"Background music has no audio stream: {music}")

    output.parent.mkdir(parents=True, exist_ok=True)
    filter_complex = build_filter(
        duration=video_info.duration,
        has_original_audio=video_info.has_audio,
        music_volume=music_volume,
        duck_threshold=duck_threshold,
        duck_ratio=duck_ratio,
        attack_ms=attack_ms,
        release_ms=release_ms,
    )
    cmd = [
        ffmpeg,
        "-y" if overwrite else "-n",
        "-i",
        str(video),
        "-stream_loop",
        "-1",
        "-i",
        str(music),
        "-filter_complex",
        filter_complex,
        "-map",
        "0:v:0",
        "-map",
        "[aout]",
        "-t",
        f"{video_info.duration:.6f}",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        audio_bitrate,
        "-movflags",
        "+faststart",
        str(output),
    ]

    audio_mode = "ducked background music + original audio" if video_info.has_audio else "background music only"
    print(f"video: {video}")
    print(f"music: {music}")
    print(f"output: {output}")
    print(f"duration: {video_info.duration:.2f}s")
    print(f"audio mode: {audio_mode}")
    subprocess.run(cmd, check=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Add MP3 background music to a video, ducking music under original non-silent audio."
    )
    parser.add_argument("video", type=Path, help="Input MP4/video file")
    parser.add_argument("music", type=Path, help="Background music file, usually MP3")
    parser.add_argument("--output", type=Path, default=None, help="Output MP4 path")
    parser.add_argument("--music-volume", type=float, default=0.35, help="Base background music volume")
    parser.add_argument("--duck-threshold", type=float, default=0.03, help="Original-audio level that triggers ducking")
    parser.add_argument("--duck-ratio", type=float, default=12.0, help="Higher values reduce music more when video audio is active")
    parser.add_argument("--attack", type=float, default=20.0, help="Ducking attack time in milliseconds")
    parser.add_argument("--release", type=float, default=650.0, help="Ducking release time in milliseconds")
    parser.add_argument("--audio-bitrate", default="192k", help="AAC output audio bitrate")
    parser.add_argument("--overwrite", action=argparse.BooleanOptionalAction, default=True, help="Overwrite output")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = Path.cwd()
    video = resolve_path(root, args.video)
    music = resolve_path(root, args.music)
    output = resolve_path(root, args.output) if args.output else default_output_path(root, video)

    if not video.exists() or not video.is_file():
        raise RuntimeError(f"Input video not found: {video}")
    if video.suffix.lower() not in VIDEO_EXTS:
        print(f"warning: input video extension is unusual: {video.suffix}", file=sys.stderr)
    if not music.exists() or not music.is_file():
        raise RuntimeError(f"Background music not found: {music}")
    if music.suffix.lower() not in AUDIO_EXTS:
        print(f"warning: music extension is unusual: {music.suffix}", file=sys.stderr)
    if output.resolve() == video.resolve():
        raise RuntimeError("Output path must be different from input video path")

    add_background_music(
        video=video,
        music=music,
        output=output,
        music_volume=max(0.0, args.music_volume),
        duck_threshold=max(0.000001, args.duck_threshold),
        duck_ratio=max(1.0, args.duck_ratio),
        attack_ms=max(0.0, args.attack),
        release_ms=max(1.0, args.release),
        audio_bitrate=args.audio_bitrate,
        overwrite=args.overwrite,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print(f"command failed with exit code {exc.returncode}", file=sys.stderr)
        raise SystemExit(exc.returncode)
