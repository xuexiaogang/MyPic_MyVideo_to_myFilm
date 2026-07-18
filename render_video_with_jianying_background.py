#!/usr/bin/env python3
"""Place a video over a rendered Jianying/CapCut draft background.

The foreground is centered over a background rendered from
``draft_content.json``.  The output canvas defaults to 1920x1080.  A foreground
larger than the canvas is scaled down proportionally to fit; smaller inputs are
not enlarged.  The output duration always follows the foreground video.  If
the draft is shorter, its timeline is looped by default.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

import render_jianying_like as jianying


VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}


@dataclass
class VideoInfo:
    duration: float
    has_audio: bool
    width: int
    height: int


def resolve_path(root: Path, path: Path) -> Path:
    return path if path.is_absolute() else root / path


def default_output_path(root: Path, video: Path) -> Path:
    output_dir = root / ("输出" if (root / "输出").is_dir() else "output")
    return output_dir / f"{video.stem}_draft_background.mp4"


def run_json(cmd: List[str]) -> dict:
    result = subprocess.run(cmd, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return json.loads(result.stdout)


def ffprobe_video(path: Path) -> VideoInfo:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe not found in PATH")
    data = run_json(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,duration,width,height:stream_side_data=rotation",
            "-of",
            "json",
            str(path),
        ]
    )
    duration = 0.0
    try:
        duration = float(data.get("format", {}).get("duration") or 0.0)
    except (TypeError, ValueError):
        pass
    has_video = False
    has_audio = False
    width = 0
    height = 0
    for stream in data.get("streams", []) or []:
        kind = stream.get("codec_type")
        has_video = has_video or kind == "video"
        has_audio = has_audio or kind == "audio"
        if kind == "video" and width <= 0:
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            rotation = 0
            for side_data in stream.get("side_data_list", []) or []:
                try:
                    rotation = int(side_data.get("rotation") or 0)
                except (TypeError, ValueError):
                    pass
            if abs(rotation) % 180 == 90:
                width, height = height, width
            if duration <= 0:
                try:
                    duration = float(stream.get("duration") or 0.0)
                except (TypeError, ValueError):
                    pass
    if not has_video:
        raise RuntimeError(f"Input has no video stream: {path}")
    if duration <= 0:
        raise RuntimeError(f"Could not determine input video duration: {path}")
    if width <= 0 or height <= 0:
        raise RuntimeError(f"Could not determine input video dimensions: {path}")
    return VideoInfo(duration=duration, has_audio=has_audio, width=width, height=height)


def even(value: float, minimum: int = 2) -> int:
    return max(minimum, int(value) // 2 * 2)


def fit_within(source_width: int, source_height: int, width: int, height: int) -> tuple[int, int]:
    """Return an even-sized, aspect-preserving fit without upscaling."""
    scale = min(1.0, width / source_width, height / source_height)
    if scale >= 1.0:
        return source_width, source_height
    return even(source_width * scale), even(source_height * scale)


def foreground_filter(fps: int, source_width: int, source_height: int, width: int, height: int) -> str:
    target_width, target_height = fit_within(source_width, source_height, width, height)
    filters = [f"fps={fps}"]
    if (target_width, target_height) != (source_width, source_height):
        filters.append(f"scale={target_width}:{target_height}:flags=lanczos")
    filters.extend(["setsar=1", "setpts=PTS-STARTPTS"])
    return ",".join(filters)


class DraftBackgroundFrames:
    """Map an arbitrary output timeline onto a finite draft renderer."""

    def __init__(self, renderer: jianying.Renderer, mode: str) -> None:
        self.renderer = renderer
        self.mode = mode
        self.draft_frames = max(1, math.ceil(renderer.duration_s * renderer.fps))
        self._held_frame = None

    def render_frame(self, output_frame: int):
        if self.mode == "loop":
            draft_frame = output_frame % self.draft_frames
            return self.renderer.render_frame(draft_frame)
        if output_frame < self.draft_frames:
            return self.renderer.render_frame(output_frame)
        if self._held_frame is None:
            self._held_frame = self.renderer.render_frame(self.draft_frames - 1)
        return self._held_frame


def prepare_background_renderer(
    root: Path,
    draft_source: Path,
    media_dirs: Sequence[Path],
    draft_selector: str,
    width: int,
    height: int,
    fps: int,
    clip_fade: float,
    first_photo_hold_extra: float,
    seed: int,
) -> tuple[jianying.Renderer, Path, int]:
    source_path, draft = jianying.choose_draft(draft_source, draft_selector)
    draft_dir = jianying.draft_project_dir(draft_source, source_path)
    materials = jianying.material_maps(draft)
    segments = jianying.parse_segments(draft, materials)
    # Drafts used as backgrounds should not add UI-like overlays such as the
    # template's Wi-Fi/battery stickers on top of the generated video.
    segments = [segment for segment in segments if segment.track_type != "sticker"]
    if not segments:
        raise RuntimeError("Selected draft has no renderable video segments")

    resolver = jianying.AssetResolver(
        root,
        draft_dir,
        media_dirs,
        search_project_root=False,
    )
    # Resolve only assets explicitly referenced by the draft.  Do not scan the
    # media directory and assign its photos to draft segments in filename order.
    jianying.resolve_segment_sources(segments, resolver, [], allow_fallback=False)
    extra_us = jianying.extend_first_photo_hold(segments, first_photo_hold_extra)
    if extra_us > 0:
        draft = dict(draft)
        base_duration = int(draft.get("duration") or max((s.end_us for s in segments), default=0))
        draft["duration"] = base_duration + extra_us

    missing = [s for s in segments if s.track_type == "video" and not (s.resolved_path or s.fallback_path)]
    if missing:
        print(f"warning: unresolved draft video/photo segments: {len(missing)}", file=sys.stderr)

    renderer = jianying.Renderer(
        draft=draft,
        segments=segments,
        output_size=(width, height),
        fps=fps,
        clip_fade=max(0.0, clip_fade),
        seed=seed,
    )
    return renderer, source_path, len(segments)


def encode_composite(
    background: DraftBackgroundFrames,
    video: Path,
    info: VideoInfo,
    output: Path,
    width: int,
    height: int,
    fps: int,
    crf: int,
    preset: str,
    audio: bool,
    audio_bitrate: str,
    overwrite: bool,
) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH")
    output.parent.mkdir(parents=True, exist_ok=True)

    fg_filter = foreground_filter(fps, info.width, info.height, width, height)
    filter_complex = (
        f"[0:v]setpts=PTS-STARTPTS[bg];"
        f"[1:v]{fg_filter}[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2:eof_action=repeat:repeatlast=1:shortest=0,"
        f"fps={fps},format=yuv420p[vout]"
    )
    cmd = [
        ffmpeg,
        "-y" if overwrite else "-n",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-i",
        str(video),
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
    ]
    if audio and info.has_audio:
        cmd.extend(["-map", "1:a:0", "-c:a", "aac", "-b:a", audio_bitrate])
    else:
        cmd.append("-an")
    cmd.extend(
        [
            "-t",
            f"{info.duration:.6f}",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )

    total_frames = max(1, math.ceil(info.duration * fps))
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        last_pct = -1
        for frame_no in range(total_frames):
            frame = background.render_frame(frame_no)
            proc.stdin.write(frame.tobytes())
            pct = int((frame_no + 1) * 100 / total_frames)
            if pct != last_pct and (pct % 5 == 0 or pct == 100):
                print(f"render {pct:3d}% ({frame_no + 1}/{total_frames})", file=sys.stderr)
                last_pct = pct
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
    code = proc.wait()
    if code != 0:
        raise RuntimeError(f"ffmpeg exited with code {code}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Center a video over a Jianying/CapCut draft background on a 1920x1080 canvas."
    )
    parser.add_argument("video", type=Path, help="Foreground/input video")
    parser.add_argument("draft_source", nargs="?", type=Path, help="Draft directory or draft_content.json")
    parser.add_argument(
        "--media-dir",
        type=Path,
        action="append",
        default=None,
        help="Directory used only to resolve assets explicitly referenced by the draft; repeatable",
    )
    parser.add_argument("--output", type=Path, default=None, help="Output MP4 path")
    parser.add_argument("--draft", default="longest", help="'longest', draft index, id, or subdraft path fragment")
    parser.add_argument("--background-mode", choices=["loop", "hold"], default="loop", help="Loop the draft or hold its last frame when it is shorter than the video")
    parser.add_argument("--width", type=int, default=1920, help="Output canvas width")
    parser.add_argument("--height", type=int, default=1080, help="Output canvas height")
    parser.add_argument("--fps", type=int, default=30, help="Output frame rate")
    parser.add_argument("--clip-fade", type=float, default=0.22, help="Approximate draft clip fade seconds")
    parser.add_argument("--first-photo-hold-extra", type=float, default=0.0, help="Extra hold seconds for the first draft photo")
    parser.add_argument("--audio", action=argparse.BooleanOptionalAction, default=True, help="Keep the input video's audio")
    parser.add_argument("--audio-bitrate", default="192k", help="AAC output audio bitrate")
    parser.add_argument("--crf", type=int, default=20, help="x264 quality; lower is better")
    parser.add_argument("--preset", default="medium", help="x264 encoding preset")
    parser.add_argument("--overwrite", action=argparse.BooleanOptionalAction, default=True, help="Overwrite output")
    parser.add_argument("--seed", type=int, default=20260602, help="Draft synthetic-background seed")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = Path.cwd()
    video = resolve_path(root, args.video)
    if not video.is_file():
        raise RuntimeError(f"Input video not found: {video}")
    if video.suffix.lower() not in VIDEO_EXTS:
        print(f"warning: unusual input video extension: {video.suffix}", file=sys.stderr)

    raw_draft_source = args.draft_source or jianying.default_draft_source(root)
    draft_source = resolve_path(root, raw_draft_source)
    media_dirs = (
        [resolve_path(root, p) for p in args.media_dir]
        if args.media_dir
        else jianying.default_media_dirs(root)
    )
    output = resolve_path(root, args.output) if args.output else default_output_path(root, video)
    if output.resolve() == video.resolve():
        raise RuntimeError("Output path must be different from input video path")

    info = ffprobe_video(video)
    if info.width % 2 or info.height % 2:
        raise RuntimeError(
            f"Input dimensions must be even for H.264 yuv420p without scaling: {info.width}x{info.height}"
        )
    if args.width < 2 or args.height < 2:
        raise RuntimeError(f"Output dimensions must be positive: {args.width}x{args.height}")
    width = even(args.width)
    height = even(args.height)
    foreground_width, foreground_height = fit_within(info.width, info.height, width, height)
    fps = max(1, args.fps)
    renderer, selected_draft, segment_count = prepare_background_renderer(
        root=root,
        draft_source=draft_source,
        media_dirs=media_dirs,
        draft_selector=args.draft,
        width=width,
        height=height,
        fps=fps,
        clip_fade=args.clip_fade,
        first_photo_hold_extra=max(0.0, args.first_photo_hold_extra),
        seed=args.seed,
    )

    print(f"video: {video}")
    print(f"duration: {info.duration:.3f}s")
    if (foreground_width, foreground_height) == (info.width, info.height):
        print(f"foreground: {info.width}x{info.height}, unscaled")
    else:
        print(
            f"foreground: {info.width}x{info.height} -> "
            f"{foreground_width}x{foreground_height}, scaled to fit"
        )
    print(f"draft: {selected_draft}")
    print(f"draft duration: {renderer.duration_s:.3f}s, segments: {segment_count}")
    print(f"output: {output}")
    print(f"canvas: {width}x{height}, {fps}fps")
    print(f"background mode: {args.background_mode}")
    print(f"audio: {'input audio' if args.audio and info.has_audio else 'none'}")

    encode_composite(
        background=DraftBackgroundFrames(renderer, args.background_mode),
        video=video,
        info=info,
        output=output,
        width=width,
        height=height,
        fps=fps,
        crf=args.crf,
        preset=args.preset,
        audio=args.audio,
        audio_bitrate=args.audio_bitrate,
        overwrite=args.overwrite,
    )
    print(f"wrote {output}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print(f"command failed with exit code {exc.returncode}", file=sys.stderr)
        raise SystemExit(exc.returncode)
