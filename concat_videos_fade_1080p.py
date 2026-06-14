#!/usr/bin/env python3
"""
Concatenate video files or folders with fade transitions.

Examples:
    python3 concat_videos_fade_1080p.py clips/
    python3 concat_videos_fade_1080p.py a.mp4 b.mov c.mp4 --sort given

Inputs are normalized to the target canvas and joined with FFmpeg's
xfade/acrossfade filters.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Tuple


VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}


@dataclass
class VideoInfo:
    path: Path
    duration: float
    has_audio: bool


def parse_extensions(value: str, default: Iterable[str]) -> set[str]:
    if not value:
        return {ext.lower() for ext in default}
    exts = set()
    for item in value.split(","):
        ext = item.strip().lower()
        if not ext:
            continue
        exts.add(ext if ext.startswith(".") else f".{ext}")
    return exts or {ext.lower() for ext in default}


def resolve_path(root: Path, path: Path) -> Path:
    return path if path.is_absolute() else root / path


def default_input_dir(root: Path) -> Path:
    for name in ("videos", "clips", "拼接"):
        candidate = root / name
        if candidate.is_dir():
            return candidate
    return root


def default_output_path(root: Path, filename: str) -> Path:
    output_dir = root / ("输出" if (root / "输出").is_dir() else "output")
    return output_dir / filename


def is_hidden_relative(path: Path, root: Path) -> bool:
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    return any(part.startswith(".") for part in parts)


def numeric_sort_key(path: Path) -> Tuple[int, str]:
    match = re.search(r"\d+", path.stem)
    if match:
        return int(match.group()), path.name
    return 10**12, path.name


def natural_sort_key(path: Path) -> list[object]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path.name)]


def video_sort_key(path: Path, mode: str) -> object:
    if mode == "numeric":
        return numeric_sort_key(path)
    if mode == "natural":
        return natural_sort_key(path)
    if mode == "mtime":
        return (path.stat().st_mtime, path.name.lower())
    return path.name.lower()


def run_json(cmd: List[str]) -> dict:
    result = subprocess.run(cmd, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return json.loads(result.stdout)


def ffprobe_info(path: Path) -> VideoInfo:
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
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "video" and duration <= 0:
            try:
                duration = float(stream.get("duration") or 0)
            except ValueError:
                pass
        if stream.get("codec_type") == "audio":
            has_audio = True
    if duration <= 0:
        raise RuntimeError(f"Could not determine duration for {path}")
    return VideoInfo(path=path, duration=duration, has_audio=has_audio)


def list_video_files(directory: Path, extensions: set[str], recursive: bool, include_hidden: bool) -> List[Path]:
    pattern = "**/*" if recursive else "*"
    paths = []
    for p in directory.glob(pattern):
        if not p.is_file() or p.suffix.lower() not in extensions:
            continue
        if not include_hidden and is_hidden_relative(p, directory):
            continue
        paths.append(p)
    return paths


def expand_video_paths(
    inputs: List[Path],
    extensions: set[str],
    recursive: bool,
    include_hidden: bool,
    sort_mode: str,
) -> List[Path]:
    paths: List[Path] = []
    for item in inputs:
        if item.is_dir():
            paths.extend(list_video_files(item, extensions, recursive, include_hidden))
        elif item.is_file() and item.suffix.lower() in extensions:
            if include_hidden or not item.name.startswith("."):
                paths.append(item)
        else:
            raise RuntimeError(f"Input does not exist or is not a supported video: {item}")

    seen: set[Path] = set()
    unique_paths = []
    for path in paths:
        key = path.resolve()
        if key not in seen:
            seen.add(key)
            unique_paths.append(path)
    if sort_mode != "given":
        unique_paths.sort(key=lambda p: video_sort_key(p, sort_mode))
    return unique_paths


def scan_videos(paths: List[Path]) -> List[VideoInfo]:
    if not paths:
        raise RuntimeError("No video files found")
    return [ffprobe_info(p) for p in paths]


def pair_transition_duration(a: VideoInfo, b: VideoInfo, requested: float) -> float:
    # Keep transition safely shorter than either adjacent clip.
    limit = max(0.05, min(a.duration, b.duration) * 0.45)
    return max(0.05, min(requested, limit))


def video_normalize_filter(width: int, height: int, fps: int, fit: str) -> str:
    if fit == "cover":
        size_filter = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}"
        )
    elif fit == "stretch":
        size_filter = f"scale={width}:{height}"
    else:
        size_filter = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
        )
    return f"fps={fps},{size_filter},setsar=1,format=yuv420p,setpts=PTS-STARTPTS"


def build_filter(
    infos: List[VideoInfo],
    width: int,
    height: int,
    fps: int,
    transition: float,
    transition_type: str,
    fit: str,
    include_audio: bool,
) -> Tuple[str, str, Optional[str]]:
    parts: List[str] = []
    transition_durations = [
        pair_transition_duration(infos[i - 1], infos[i], transition) for i in range(1, len(infos))
    ]

    for i, info in enumerate(infos):
        parts.append(f"[{i}:v]{video_normalize_filter(width, height, fps, fit)}[v{i}]")
        if include_audio:
            if info.has_audio:
                parts.append(
                    f"[{i}:a]"
                    f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                    f"asetpts=PTS-STARTPTS"
                    f"[a{i}]"
                )
            else:
                parts.append(
                    f"anullsrc=r=48000:cl=stereo,"
                    f"atrim=0:{info.duration:.6f},asetpts=PTS-STARTPTS"
                    f"[a{i}]"
                )

    if len(infos) == 1:
        return ";".join(parts), "v0", "a0" if include_audio else None

    current_v = "v0"
    current_a = "a0" if include_audio else None
    current_duration = infos[0].duration
    for i in range(1, len(infos)):
        td = transition_durations[i - 1]
        offset = max(0.0, current_duration - td)
        next_v = f"vx{i}"
        parts.append(
            f"[{current_v}][v{i}]"
            f"xfade=transition={transition_type}:duration={td:.6f}:offset={offset:.6f}"
            f"[{next_v}]"
        )
        if include_audio and current_a:
            next_a = f"ax{i}"
            parts.append(
                f"[{current_a}][a{i}]"
                f"acrossfade=d={td:.6f}:c1=tri:c2=tri"
                f"[{next_a}]"
            )
            current_a = next_a
        current_duration = current_duration + infos[i].duration - td
        current_v = next_v
    return ";".join(parts), current_v, current_a


def render(infos: List[VideoInfo], args: argparse.Namespace) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH")
    args.output.parent.mkdir(parents=True, exist_ok=True)

    filter_complex, video_label, audio_label = build_filter(
        infos=infos,
        width=args.width,
        height=args.height,
        fps=args.fps,
        transition=args.transition,
        transition_type=args.transition_type,
        fit=args.fit,
        include_audio=args.audio,
    )

    cmd = [ffmpeg, "-y" if args.overwrite else "-n"]
    for info in infos:
        cmd.extend(["-i", str(info.path)])
    cmd.extend(
        [
            "-filter_complex",
            filter_complex,
            "-map",
            f"[{video_label}]",
        ]
    )
    if audio_label:
        cmd.extend(["-map", f"[{audio_label}]"])
    else:
        cmd.append("-an")
    cmd.extend(["-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf), "-pix_fmt", "yuv420p"])
    if audio_label:
        cmd.extend(["-c:a", "aac", "-b:a", args.audio_bitrate])
    cmd.extend(["-movflags", "+faststart", str(args.output)])

    print("concat order:")
    for index, info in enumerate(infos, 1):
        audio = "audio" if info.has_audio else "silent"
        print(f"  {index}. {info.path.name} ({info.duration:.2f}s, {audio})")
    print(f"output: {args.output}")
    audio_mode = "on" if args.audio else "off"
    print(
        f"target: {args.width}x{args.height}, {args.fps}fps, "
        f"fit={args.fit}, transition={args.transition_type}/{args.transition:.2f}s, audio={audio_mode}"
    )
    subprocess.run(cmd, check=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Join videos with configurable fade transitions into an MP4.")
    parser.add_argument("inputs", nargs="*", type=Path, help="Input video files or directories")
    parser.add_argument("--input-dir", type=Path, default=None, help="Input directory, kept for compatibility")
    parser.add_argument("--output", type=Path, default=None, help="Output MP4 path")
    parser.add_argument("--extensions", default=",".join(sorted(VIDEO_EXTS)), help="Comma-separated video extensions")
    parser.add_argument("--recursive", action=argparse.BooleanOptionalAction, default=False, help="Scan input directories recursively")
    parser.add_argument("--include-hidden", action="store_true", help="Include hidden files and macOS ._ files")
    parser.add_argument(
        "--sort",
        choices=["auto", "given", "name", "numeric", "natural", "mtime"],
        default="auto",
        help="Input order. auto keeps explicit file order and numerically sorts directories",
    )
    parser.add_argument("--transition", type=float, default=1.0, help="Fade transition duration in seconds")
    parser.add_argument("--transition-type", default="fade", help="FFmpeg xfade transition name")
    parser.add_argument("--width", type=int, default=1920, help="Output width")
    parser.add_argument("--height", type=int, default=1080, help="Output height")
    parser.add_argument("--fps", type=int, default=30, help="Output frame rate")
    parser.add_argument("--fit", choices=["contain", "cover", "stretch"], default="contain", help="How clips fit the target canvas")
    parser.add_argument("--crf", type=int, default=20, help="x264 CRF quality, lower is better")
    parser.add_argument("--preset", default="medium", help="x264 preset")
    parser.add_argument("--audio", action=argparse.BooleanOptionalAction, default=True, help="Keep and crossfade audio")
    parser.add_argument("--audio-bitrate", default="192k", help="AAC audio bitrate")
    parser.add_argument("--overwrite", action=argparse.BooleanOptionalAction, default=True, help="Overwrite output")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = Path.cwd()
    raw_inputs = [args.input_dir] if args.input_dir else args.inputs
    if not raw_inputs:
        raw_inputs = [default_input_dir(root)]
    inputs = [resolve_path(root, path) for path in raw_inputs]
    sort_mode = args.sort
    if sort_mode == "auto":
        sort_mode = "given" if args.inputs and not args.input_dir else "numeric"
    args.output = resolve_path(root, args.output) if args.output else default_output_path(root, "merged_fade_1080p.mp4")
    paths = expand_video_paths(
        inputs=inputs,
        extensions=parse_extensions(args.extensions, VIDEO_EXTS),
        recursive=args.recursive,
        include_hidden=args.include_hidden,
        sort_mode=sort_mode,
    )
    infos = scan_videos(paths)
    render(infos, args)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print(f"command failed with exit code {exc.returncode}", file=sys.stderr)
        raise SystemExit(exc.returncode)
