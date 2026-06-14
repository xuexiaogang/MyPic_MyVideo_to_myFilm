#!/usr/bin/env python3
"""
Render a Jianying/CapCut draft approximation from configurable local media.

The renderer accepts either a draft directory or a draft_content.json file. It
looks for plaintext timelines in the selected JSON and in subdrafts, resolves
media paths against one or more local media folders, and renders a close visual
approximation with Pillow + FFmpeg.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import shutil
import subprocess
import sys
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

try:
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover - optional speed path
    np = None


US = 1_000_000
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg"}


def parse_extensions(value: str, default: Sequence[str]) -> set[str]:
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


def default_output_path(root: Path, filename: str) -> Path:
    output_dir = root / ("输出" if (root / "输出").is_dir() else "output")
    return output_dir / filename


def default_draft_source(root: Path) -> Path:
    for name in ("draft", "capcut_draft", "jianying_draft", "workflow"):
        candidate = root / name
        if candidate.exists():
            return candidate
    direct = root / "draft_content.json"
    if direct.exists():
        return direct
    return root


def default_media_dirs(root: Path) -> List[Path]:
    names = ("media", "assets", "素材", "photo", "photos", "image", "images", "照片")
    found = [root / name for name in names if (root / name).is_dir()]
    return found or [root]


def is_hidden_relative(path: Path, root: Path) -> bool:
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    return any(part.startswith(".") for part in parts)


def us_to_s(value: Optional[float]) -> float:
    return float(value or 0) / US


def load_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def smoothstep(x: float) -> float:
    x = clamp(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def safe_int(v: float) -> int:
    return int(round(v))


def natural_filename_key(path: Path) -> Tuple[Tuple[Tuple[int, object], ...], str]:
    parts: List[Tuple[int, object]] = []
    for chunk in re.split(r"(\d+)", path.name.lower()):
        if not chunk:
            continue
        if chunk.isdigit():
            parts.append((0, int(chunk)))
        else:
            parts.append((1, chunk))
    return tuple(parts), str(path.parent)


@dataclass
class Material:
    id: str
    kind: str
    name: str
    path: str
    width: int = 0
    height: int = 0
    duration_us: int = 0


@dataclass
class RenderSegment:
    track_type: str
    render_index: int
    start_us: int
    duration_us: int
    source_start_us: int
    source_duration_us: int
    speed: float
    material_id: str
    clip: Dict[str, Any]
    keyframes: List[Dict[str, Any]]
    material: Optional[Material] = None
    resolved_path: Optional[Path] = None
    fallback_path: Optional[Path] = None

    @property
    def end_us(self) -> int:
        return self.start_us + self.duration_us


class LruImageCache:
    def __init__(self, max_items: int = 80) -> None:
        self.max_items = max_items
        self._cache: OrderedDict[Any, Image.Image] = OrderedDict()

    def get(self, key: Any) -> Optional[Image.Image]:
        item = self._cache.get(key)
        if item is not None:
            self._cache.move_to_end(key)
        return item

    def put(self, key: Any, image: Image.Image) -> Image.Image:
        self._cache[key] = image
        self._cache.move_to_end(key)
        while len(self._cache) > self.max_items:
            self._cache.popitem(last=False)
        return image


class VideoAsset:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._cv2 = None
        self._cap = None
        self._ok = False
        try:
            import cv2  # type: ignore

            self._cv2 = cv2
            self._cap = cv2.VideoCapture(str(path))
            self._ok = bool(self._cap and self._cap.isOpened())
        except Exception:
            self._ok = False

    def frame_at(self, seconds: float) -> Optional[Image.Image]:
        if not self._ok or self._cap is None or self._cv2 is None:
            return None
        self._cap.set(self._cv2.CAP_PROP_POS_MSEC, max(0.0, seconds) * 1000.0)
        ok, frame = self._cap.read()
        if not ok or frame is None:
            self._cap.set(self._cv2.CAP_PROP_POS_MSEC, 0.0)
            ok, frame = self._cap.read()
        if not ok or frame is None:
            return None
        rgb = self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2RGB)
        return Image.fromarray(rgb).convert("RGBA")


class AssetResolver:
    def __init__(
        self,
        root: Path,
        draft_dir: Path,
        media_dirs: Sequence[Path],
        search_project_root: bool = True,
    ) -> None:
        self.root = root
        self.draft_dir = draft_dir
        self.media_dirs = list(media_dirs) or [root]
        self.media_dir = self.media_dirs[0]
        self.search_project_root = search_project_root
        self.by_name: Dict[str, Path] = {}
        search_dirs: List[Path] = []
        bases = [*self.media_dirs, draft_dir]
        if search_project_root:
            bases.append(root)
        for base in bases:
            if base not in search_dirs:
                search_dirs.append(base)
        for base in search_dirs:
            if not base.exists():
                continue
            for p in base.rglob("*"):
                if p.is_file() and not p.name.startswith("."):
                    self.by_name.setdefault(p.name, p)

    def in_media_dirs(self, path: Path) -> bool:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        for base in self.media_dirs:
            try:
                resolved.relative_to(base.resolve())
                return True
            except (OSError, ValueError):
                pass
        return False

    def resolve_media(self, raw_path: str, name: str = "") -> Optional[Path]:
        candidates: List[Path] = []
        keys = []
        if raw_path:
            raw = Path(raw_path)
            keys.extend([raw, Path(raw.name)])
        if name:
            keys.append(Path(name))

        for key in keys:
            if key.is_absolute() and self.in_media_dirs(key):
                candidates.append(key)
            for base in self.media_dirs:
                candidates.append(base / key)
                candidates.append(base / key.name)

        seen: set[Path] = set()
        for p in candidates:
            if p in seen:
                continue
            seen.add(p)
            try:
                if p.exists() and p.is_file() and not p.name.startswith("._"):
                    return p
            except OSError:
                pass
        return None

    def resolve(self, raw_path: str, name: str = "") -> Optional[Path]:
        candidates: List[Path] = []
        if raw_path:
            p = Path(raw_path)
            candidates.append(p)
            if not p.is_absolute():
                candidates.append(self.draft_dir / p)
                if self.search_project_root:
                    candidates.append(self.root / p)
                for base in self.media_dirs:
                    candidates.append(base / p)
            for base in self.media_dirs:
                candidates.append(base / p.name)
            candidates.append(self.draft_dir / p.name)
            if self.search_project_root:
                candidates.append(self.root / p.name)
        if name:
            for base in self.media_dirs:
                candidates.append(base / name)
            candidates.append(self.draft_dir / name)
            if self.search_project_root:
                candidates.append(self.root / name)
        for p in candidates:
            try:
                if p.exists() and p.is_file() and not p.name.startswith("._"):
                    return p
            except OSError:
                pass
        for key in [Path(raw_path).name if raw_path else "", name]:
            if key and key in self.by_name:
                return self.by_name[key]
        return None


def extract_plaintext_drafts(path: Path, data: Dict[str, Any]) -> List[Tuple[Path, Dict[str, Any]]]:
    drafts: List[Tuple[Path, Dict[str, Any]]] = []
    if data.get("tracks"):
        drafts.append((path, data))
    for item in data.get("materials", {}).get("drafts", []) or []:
        embedded = item.get("draft")
        if isinstance(embedded, dict) and embedded.get("tracks"):
            drafts.append((path, embedded))
    return drafts


def collect_embedded_drafts(draft_source: Path) -> List[Tuple[Path, Dict[str, Any]]]:
    json_paths: List[Path] = []
    if draft_source.is_file():
        json_paths.append(draft_source)
    elif draft_source.is_dir():
        direct = draft_source / "draft_content.json"
        if direct.exists():
            json_paths.append(direct)
        json_paths.extend(sorted(draft_source.glob("subdraft/*/draft_content.json")))
    else:
        raise RuntimeError(f"Draft source does not exist: {draft_source}")

    drafts: List[Tuple[Path, Dict[str, Any]]] = []
    seen_paths: set[Path] = set()
    for path in json_paths:
        if path in seen_paths:
            continue
        seen_paths.add(path)
        try:
            data = load_json(path)
        except Exception as exc:
            print(f"skip unreadable draft {path}: {exc}", file=sys.stderr)
            continue
        drafts.extend(extract_plaintext_drafts(path, data))
    return drafts


def choose_draft(draft_source: Path, name_or_index: str = "longest") -> Tuple[Path, Dict[str, Any]]:
    drafts = collect_embedded_drafts(draft_source)
    if not drafts:
        raise RuntimeError(f"No plaintext timelines found under {draft_source}")

    if name_or_index != "longest":
        try:
            idx = int(name_or_index)
            return drafts[idx]
        except (ValueError, IndexError):
            pass
        for path, draft in drafts:
            if name_or_index in str(path) or name_or_index == str(draft.get("id", "")):
                return path, draft
        raise RuntimeError(f"Draft selector {name_or_index!r} did not match any embedded draft")

    return max(drafts, key=lambda item: int(item[1].get("duration") or 0))


def print_draft_list(drafts: Sequence[Tuple[Path, Dict[str, Any]]]) -> None:
    if not drafts:
        print("No plaintext drafts found.")
        return
    for idx, (path, draft) in enumerate(drafts):
        duration = us_to_s(int(draft.get("duration") or 0))
        tracks = len(draft.get("tracks", []) or [])
        draft_id = str(draft.get("id") or "")
        suffix = f", id={draft_id}" if draft_id else ""
        print(f"{idx}: {duration:.2f}s, tracks={tracks}{suffix}, source={path}")


def material_maps(draft: Dict[str, Any]) -> Dict[str, Material]:
    out: Dict[str, Material] = {}
    mats = draft.get("materials", {}) or {}

    def add(kind: str, item: Dict[str, Any]) -> None:
        mid = str(item.get("id") or "")
        if not mid:
            return
        out[mid] = Material(
            id=mid,
            kind=str(item.get("type") or kind),
            name=str(item.get("material_name") or item.get("name") or ""),
            path=str(item.get("path") or item.get("media_path") or ""),
            width=int(item.get("width") or 0),
            height=int(item.get("height") or 0),
            duration_us=int(item.get("duration") or 0),
        )

    for key, kind in [("videos", "video"), ("audios", "audio"), ("stickers", "sticker")]:
        for item in mats.get(key, []) or []:
            if isinstance(item, dict):
                add(kind, item)
    return out


def parse_segments(draft: Dict[str, Any], materials: Dict[str, Material]) -> List[RenderSegment]:
    segments: List[RenderSegment] = []
    for track_order, track in enumerate(draft.get("tracks", []) or []):
        ttype = str(track.get("type") or "")
        if ttype not in {"video", "sticker"}:
            continue
        for seg_order, seg in enumerate(track.get("segments", []) or []):
            tr = seg.get("target_timerange") or {}
            sr = seg.get("source_timerange") or {}
            mid = str(seg.get("material_id") or "")
            duration = int(tr.get("duration") or 0)
            if duration <= 0:
                continue
            render_index = int(seg.get("track_render_index") or seg.get("render_index") or track_order * 1000 + seg_order)
            segments.append(
                RenderSegment(
                    track_type=ttype,
                    render_index=render_index,
                    start_us=int(tr.get("start") or 0),
                    duration_us=duration,
                    source_start_us=int(sr.get("start") or 0),
                    source_duration_us=int(sr.get("duration") or duration),
                    speed=float(seg.get("speed") or 1.0),
                    material_id=mid,
                    clip=seg.get("clip") or {},
                    keyframes=seg.get("common_keyframes") or [],
                    material=materials.get(mid),
                )
            )
    return sorted(segments, key=lambda s: (s.render_index, s.start_us))


def media_photos(resolver: AssetResolver) -> List[Path]:
    photos: List[Path] = []
    for base in resolver.media_dirs:
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS and not is_hidden_relative(p, base):
                photos.append(p)
    return sorted(dict.fromkeys(photos), key=natural_filename_key)


def is_photo_segment(seg: RenderSegment) -> bool:
    if seg.track_type != "video":
        return False
    mat = seg.material
    if mat is None:
        return False
    mat_kind = mat.kind.lower()
    raw_suffix = Path(mat.path).suffix.lower()
    return mat_kind in {"photo", "image"} or raw_suffix in IMAGE_EXTS


def keyframe_values(seg: RenderSegment, prop: str) -> List[Tuple[int, float]]:
    for group in seg.keyframes:
        if group.get("property_type") != prop:
            continue
        values: List[Tuple[int, float]] = []
        for keyframe in sorted(group.get("keyframe_list") or [], key=lambda k: int(k.get("time_offset") or 0)):
            raw_values = keyframe.get("values") or []
            if not raw_values:
                continue
            values.append((int(keyframe.get("time_offset") or 0), float(raw_values[0])))
        return values
    return []


def photo_presentation_time_us(seg: RenderSegment) -> Optional[int]:
    position_x_frames = keyframe_values(seg, "KFTypePositionX")
    if not position_x_frames:
        x = float(((seg.clip or {}).get("transform") or {}).get("x") or 0.0)
        return seg.start_us if abs(x) <= 0.25 else None

    centered_offsets = [offset for offset, x in position_x_frames if abs(x) <= 0.25]
    if centered_offsets:
        return seg.start_us + min(centered_offsets)
    return None


def presented_photo_segments(segments: Sequence[RenderSegment]) -> List[Tuple[int, RenderSegment]]:
    presented: List[Tuple[int, RenderSegment]] = []
    for seg in segments:
        if not is_photo_segment(seg):
            continue
        presentation_time = photo_presentation_time_us(seg)
        if presentation_time is not None:
            presented.append((presentation_time, seg))
    return sorted(presented, key=lambda item: (item[0], item[1].start_us, item[1].render_index))


def hold_keyframe_value(group: Dict[str, Any], local_us: int) -> List[float]:
    frames = sorted(group.get("keyframe_list") or [], key=lambda k: int(k.get("time_offset") or 0))
    if not frames:
        return []
    first_values = frames[0].get("values") or [0.0]
    default = float(first_values[0])
    value = keyframe_value(
        RenderSegment("", 0, 0, 0, 0, 0, 1.0, "", {}, [group]),
        str(group.get("property_type") or ""),
        local_us,
        default,
    )
    return [value]


def extend_segment_hold(seg: RenderSegment, center_offset_us: int, extra_us: int) -> None:
    hold_until_us = center_offset_us + extra_us
    for group in seg.keyframes:
        keyframes = group.get("keyframe_list") or []
        if not keyframes:
            continue
        hold_values = hold_keyframe_value(group, center_offset_us)
        for keyframe in keyframes:
            offset = int(keyframe.get("time_offset") or 0)
            if offset > center_offset_us:
                keyframe["time_offset"] = offset + extra_us
        if hold_values and not any(int(k.get("time_offset") or 0) == hold_until_us for k in keyframes):
            keyframes.append({"time_offset": hold_until_us, "values": hold_values})
        group["keyframe_list"] = sorted(keyframes, key=lambda k: int(k.get("time_offset") or 0))
    seg.duration_us += extra_us
    seg.source_duration_us += extra_us


def extend_first_photo_hold(segments: List[RenderSegment], extra_seconds: float) -> int:
    extra_us = int(max(0.0, extra_seconds) * US)
    if extra_us <= 0:
        return 0
    presented = presented_photo_segments(segments)
    if not presented:
        return 0

    first_presentation_time, first_seg = presented[0]
    center_offset_us = first_presentation_time - first_seg.start_us
    extend_segment_hold(first_seg, center_offset_us, extra_us)

    for seg in segments:
        if not is_photo_segment(seg) or seg is first_seg:
            continue
        presentation_time = photo_presentation_time_us(seg)
        if presentation_time is not None:
            if presentation_time > first_presentation_time:
                seg.start_us += extra_us
        elif seg.start_us > first_presentation_time:
            seg.start_us += extra_us
    return extra_us


def apply_filename_photo_sequence(segments: List[RenderSegment], photos: Sequence[Path]) -> int:
    if not photos:
        return 0

    presented = presented_photo_segments(segments)
    skipped: List[RenderSegment] = []
    for seg in segments:
        if not is_photo_segment(seg):
            continue
        if photo_presentation_time_us(seg) is None:
            skipped.append(seg)

    assigned: List[Tuple[int, Path]] = []
    for count, (presentation_time, seg) in enumerate(presented):
        photo = photos[count % len(photos)]
        seg.resolved_path = photo
        seg.fallback_path = None
        assigned.append((presentation_time, photo))

    for seg in skipped:
        if assigned:
            midpoint = seg.start_us + seg.duration_us // 2
            _, photo = min(assigned, key=lambda item: abs(item[0] - midpoint))
        else:
            photo = photos[0]
        seg.resolved_path = photo
        seg.fallback_path = None

    return len(presented)


def photos_from_key_value(draft_dir: Path, resolver: AssetResolver) -> List[Path]:
    kv_path = draft_dir / "key_value.json"
    ranked: List[Tuple[int, Path]] = []
    if kv_path.exists():
        try:
            data = load_json(kv_path)
            for value in data.values():
                if not isinstance(value, dict):
                    continue
                name = str(value.get("materialName") or "")
                if Path(name).suffix.lower() not in IMAGE_EXTS:
                    continue
                p = resolver.resolve_media("", name)
                if p:
                    try:
                        rank = int(value.get("rank") or 9999)
                    except ValueError:
                        rank = 9999
                    ranked.append((rank, p))
        except Exception:
            pass
    if ranked:
        seen: set[Path] = set()
        ordered: List[Path] = []
        for _, p in sorted(ranked, key=lambda x: x[0]):
            if p not in seen:
                ordered.append(p)
                seen.add(p)
        for p in media_photos(resolver):
            if p not in seen:
                ordered.append(p)
                seen.add(p)
        return ordered
    return media_photos(resolver)


def resolve_segment_sources(
    segments: List[RenderSegment],
    resolver: AssetResolver,
    fallback_photos: Sequence[Path],
    allow_fallback: bool,
) -> None:
    fallback_idx = 0
    by_timeline = sorted(segments, key=lambda s: (s.start_us, s.render_index))
    for seg in by_timeline:
        mat = seg.material
        if mat:
            mat_kind = mat.kind.lower()
            raw_suffix = Path(mat.path).suffix.lower()
            if mat_kind in {"photo", "image"} or raw_suffix in IMAGE_EXTS:
                seg.resolved_path = resolver.resolve_media(mat.path, mat.name)
            else:
                seg.resolved_path = resolver.resolve(mat.path, mat.name)
        if allow_fallback and seg.resolved_path is None and fallback_photos and seg.track_type == "video":
            mat_kind = (mat.kind if mat else "").lower()
            raw = (mat.path if mat else "").lower()
            name = (mat.name if mat else "").lower()
            missing_photo_like = (
                mat_kind in {"photo", "image"}
                or Path(raw).suffix.lower() in IMAGE_EXTS
                or "water_mark" in raw
                or not name
            )
            if missing_photo_like:
                seg.fallback_path = fallback_photos[fallback_idx % len(fallback_photos)]
                fallback_idx += 1


def keyframe_value(seg: RenderSegment, prop: str, local_us: int, default: float) -> float:
    for group in seg.keyframes:
        if group.get("property_type") != prop:
            continue
        frames = sorted(group.get("keyframe_list") or [], key=lambda k: int(k.get("time_offset") or 0))
        if not frames:
            return default
        if local_us <= int(frames[0].get("time_offset") or 0):
            return float((frames[0].get("values") or [default])[0])
        for prev, nxt in zip(frames, frames[1:]):
            t0 = int(prev.get("time_offset") or 0)
            t1 = int(nxt.get("time_offset") or t0)
            if t0 <= local_us <= t1:
                v0 = float((prev.get("values") or [default])[0])
                v1 = float((nxt.get("values") or [default])[0])
                if t1 == t0:
                    return v1
                return lerp(v0, v1, (local_us - t0) / (t1 - t0))
        return float((frames[-1].get("values") or [default])[0])
    return default


class Renderer:
    def __init__(
        self,
        draft: Dict[str, Any],
        segments: List[RenderSegment],
        output_size: Tuple[int, int],
        fps: int,
        clip_fade: float,
        seed: int,
        final_photo: Optional[Path] = None,
        final_photo_at_s: Optional[float] = None,
        final_photo_fade: float = 0.25,
        blessing_image: Optional[Path] = None,
        blessing_width_ratio: float = 0.72,
        blessing_height_ratio: float = 0.32,
        blessing_opacity: float = 1.0,
    ) -> None:
        self.draft = draft
        self.segments = segments
        self.width, self.height = output_size
        self.fps = fps
        self.clip_fade = clip_fade
        self.final_photo = final_photo
        self.final_photo_at_s = final_photo_at_s
        self.final_photo_fade = max(0.0, final_photo_fade)
        self.blessing_image = blessing_image
        self.blessing_width_ratio = clamp(blessing_width_ratio, 0.05, 1.0)
        self.blessing_height_ratio = clamp(blessing_height_ratio, 0.05, 1.0)
        self.blessing_opacity = clamp(blessing_opacity, 0.0, 1.0)
        self.duration_s = us_to_s(int(draft.get("duration") or max((s.end_us for s in segments), default=0)))
        self.image_cache = LruImageCache()
        self.resize_cache = LruImageCache(max_items=160)
        self.video_assets: Dict[Path, VideoAsset] = {}
        self.rng = random.Random(seed)
        self.bg_width = min(self.width, 960)
        self.bg_height = max(2, int(self.bg_width * self.height / max(1, self.width)))
        if self.bg_height > 540:
            self.bg_height = 540
            self.bg_width = max(2, int(self.bg_height * self.width / max(1, self.height)))
        self._bg_grid = None
        if np is not None:
            yy, xx = np.mgrid[0 : self.bg_height, 0 : self.bg_width]
            xx = xx.astype("float32") / max(1, self.bg_width - 1)
            yy = yy.astype("float32") / max(1, self.bg_height - 1)
            radial = np.maximum(0.0, 1.0 - np.hypot(xx - 0.58, yy - 0.44) * 1.25)
            self._bg_grid = (xx, yy, radial)
        self.sparkles = [
            (
                self.rng.random(),
                self.rng.random(),
                self.rng.uniform(0.35, 1.4),
                self.rng.uniform(0.8, 2.3),
                self.rng.uniform(0, math.tau),
            )
            for _ in range(140)
        ]

    def load_still(self, path: Path) -> Optional[Image.Image]:
        key = ("still", path)
        cached = self.image_cache.get(key)
        if cached is not None:
            return cached
        try:
            img = Image.open(path)
            img = ImageOps.exif_transpose(img).convert("RGBA")
            max_dim = max(self.width, self.height) * 2
            if max(img.size) > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            return self.image_cache.put(key, img)
        except Exception as exc:
            print(f"warning: cannot load image {path}: {exc}", file=sys.stderr)
            return None

    def load_video_frame(self, path: Path, seconds: float) -> Optional[Image.Image]:
        asset = self.video_assets.get(path)
        if asset is None:
            asset = VideoAsset(path)
            self.video_assets[path] = asset
        return asset.frame_at(seconds)

    def golden_background(self, t: float) -> Image.Image:
        key = ("bg", int(t * self.fps), self.width, self.height)
        cached = self.resize_cache.get(key)
        if cached is not None:
            return cached.copy()

        w, h = self.width, self.height
        phase = t * 0.35
        if self._bg_grid is not None and np is not None:
            xx, yy, radial = self._bg_grid
            glow = 0.5 + 0.5 * np.sin((xx * 2.2 + yy * 1.4 + phase) * math.tau)
            r = np.clip(72 + 116 * radial + 35 * glow, 0, 255)
            g = np.clip(42 + 82 * radial + 28 * glow, 0, 255)
            b = np.clip(16 + 20 * radial + 10 * glow, 0, 255)
            arr = np.dstack((r, g, b)).astype("uint8")
            base = Image.fromarray(arr, "RGB")
        else:
            base = Image.new("RGB", (self.bg_width, self.bg_height), (84, 53, 18))
            px = base.load()
            for yy_i in range(self.bg_height):
                yy = yy_i / max(1, self.bg_height - 1)
                for xx_i in range(self.bg_width):
                    xx = xx_i / max(1, self.bg_width - 1)
                    glow = 0.5 + 0.5 * math.sin((xx * 2.2 + yy * 1.4 + phase) * math.tau)
                    radial = max(0.0, 1.0 - math.hypot(xx - 0.58, yy - 0.44) * 1.25)
                    r = int(72 + 116 * radial + 35 * glow)
                    g = int(42 + 82 * radial + 28 * glow)
                    b = int(16 + 20 * radial + 10 * glow)
                    px[xx_i, yy_i] = (int(clamp(r, 0, 255)), int(clamp(g, 0, 255)), int(clamp(b, 0, 255)))
        if base.size != (w, h):
            base = base.resize((w, h), Image.Resampling.BICUBIC)
        bg = base.convert("RGBA")
        draw = ImageDraw.Draw(bg, "RGBA")
        for sx, sy, speed, size, phase0 in self.sparkles:
            x = int(((sx + t * 0.018 * speed) % 1.0) * w)
            y = int(((sy + math.sin(t * 0.55 * speed + phase0) * 0.03) % 1.0) * h)
            pulse = 0.4 + 0.6 * (0.5 + 0.5 * math.sin(t * 3.0 * speed + phase0))
            alpha = int(95 * pulse)
            r = max(1, int(size * (1.0 + pulse) * w / 900))
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 220, 110, alpha))
        return self.resize_cache.put(key, bg).copy()

    def segment_image(self, seg: RenderSegment, local_us: int) -> Optional[Image.Image]:
        mat = seg.material
        path = seg.resolved_path or seg.fallback_path
        if seg.track_type == "sticker":
            return self.synthetic_sticker(mat.name if mat else "")
        if path is None:
            return None
        suffix = path.suffix.lower()
        if suffix in VIDEO_EXTS:
            sec = us_to_s(seg.source_start_us) + us_to_s(local_us) * max(seg.speed, 0.001)
            return self.load_video_frame(path, sec)
        return self.load_still(path)

    def synthetic_sticker(self, name: str) -> Image.Image:
        key = ("sticker", name)
        cached = self.image_cache.get(key)
        if cached is not None:
            return cached
        img = Image.new("RGBA", (360, 160), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")
        if "wifi" in name.lower():
            cx, cy = 180, 110
            for r, a in [(110, 150), (78, 175), (46, 210)]:
                box = (cx - r, cy - r, cx + r, cy + r)
                draw.arc(box, 205, 335, fill=(255, 255, 255, a), width=10)
            draw.ellipse((cx - 10, cy + 8, cx + 10, cy + 28), fill=(255, 255, 255, 230))
        else:
            x0, y0, x1, y1 = 58, 52, 286, 112
            draw.rounded_rectangle((x0, y0, x1, y1), radius=14, outline=(255, 255, 255, 225), width=8)
            draw.rounded_rectangle((x1 + 8, y0 + 17, x1 + 28, y1 - 17), radius=5, fill=(255, 255, 255, 210))
            fill_w = int((x1 - x0 - 24) * 0.72)
            draw.rounded_rectangle((x0 + 12, y0 + 12, x0 + 12 + fill_w, y1 - 12), radius=8, fill=(255, 255, 255, 175))
        return self.image_cache.put(key, img)

    def transform_values(self, seg: RenderSegment, local_us: int) -> Tuple[float, float, float, float, float, float]:
        clip = seg.clip or {}
        transform = clip.get("transform") or {}
        scale = clip.get("scale") or {}
        x = float(transform.get("x") or 0.0)
        y = float(transform.get("y") or 0.0)
        sx = float(scale.get("x") or 1.0)
        sy = float(scale.get("y") or sx)
        rotation = float(clip.get("rotation") or 0.0)
        alpha = float(clip.get("alpha") if clip.get("alpha") is not None else 1.0)

        x = keyframe_value(seg, "KFTypePositionX", local_us, x)
        y = keyframe_value(seg, "KFTypePositionY", local_us, y)
        sx = keyframe_value(seg, "KFTypeScaleX", local_us, sx)
        sy = keyframe_value(seg, "KFTypeScaleY", local_us, sy)
        rotation = keyframe_value(seg, "KFTypeRotation", local_us, rotation)

        fade_us = int(self.clip_fade * US)
        if fade_us > 0 and seg.duration_us > fade_us:
            alpha *= smoothstep(local_us / fade_us)
            alpha *= smoothstep((seg.duration_us - local_us) / fade_us)
        return x, y, sx, sy, rotation, clamp(alpha, 0.0, 1.0)

    def fit_layer(self, img: Image.Image, seg: RenderSegment, sx: float, sy: float) -> Image.Image:
        iw, ih = img.size
        if iw <= 0 or ih <= 0:
            return img
        if seg.render_index == 0 and sx >= 0.95 and sy >= 0.95:
            factor = max(self.width / iw, self.height / ih) * max(sx, sy)
            nw, nh = safe_int(iw * factor), safe_int(ih * factor)
        else:
            nw = safe_int(self.width * abs(sx))
            nh = safe_int(nw * ih / iw * (abs(sy) / max(abs(sx), 0.0001)))
        nw, nh = max(2, nw), max(2, nh)
        nw = max(2, int(round(nw / 8.0)) * 8)
        nh = max(2, int(round(nh / 8.0)) * 8)
        key = ("resize", id(img), nw, nh)
        cached = self.resize_cache.get(key)
        if cached is not None:
            return cached
        return self.resize_cache.put(key, img.resize((nw, nh), Image.Resampling.LANCZOS))

    def decorate_photo(self, img: Image.Image, seg: RenderSegment) -> Image.Image:
        if seg.render_index == 0 or seg.track_type == "sticker":
            return img
        key = ("decor", id(img), seg.render_index)
        cached = self.resize_cache.get(key)
        if cached is not None:
            return cached
        border = max(3, self.width // 360)
        shadow = max(10, self.width // 120)
        bordered = ImageOps.expand(img, border=border, fill=(255, 250, 232, 255))
        canvas = Image.new("RGBA", (bordered.width + shadow * 2, bordered.height + shadow * 2), (0, 0, 0, 0))
        sh = Image.new("RGBA", bordered.size, (0, 0, 0, 115)).filter(ImageFilter.GaussianBlur(radius=shadow / 2))
        canvas.alpha_composite(sh, (shadow, shadow))
        canvas.alpha_composite(bordered, (shadow, shadow))
        return self.resize_cache.put(key, canvas)

    def fit_image_contain(self, img: Image.Image, max_w: int, max_h: int) -> Image.Image:
        iw, ih = img.size
        if iw <= 0 or ih <= 0:
            return img
        factor = min(max_w / iw, max_h / ih)
        nw = max(2, safe_int(iw * factor))
        nh = max(2, safe_int(ih * factor))
        key = ("contain", id(img), nw, nh)
        cached = self.resize_cache.get(key)
        if cached is not None:
            return cached
        return self.resize_cache.put(key, img.resize((nw, nh), Image.Resampling.LANCZOS))

    def fit_image_cover(self, img: Image.Image, out_w: int, out_h: int) -> Image.Image:
        iw, ih = img.size
        if iw <= 0 or ih <= 0:
            return img
        factor = max(out_w / iw, out_h / ih)
        nw = max(out_w, safe_int(iw * factor))
        nh = max(out_h, safe_int(ih * factor))
        key = ("cover", id(img), out_w, out_h, nw, nh)
        cached = self.resize_cache.get(key)
        if cached is not None:
            return cached
        resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
        left = max(0, (nw - out_w) // 2)
        top = max(0, (nh - out_h) // 2)
        return self.resize_cache.put(key, resized.crop((left, top, left + out_w, top + out_h)))

    def final_photo_frame(self) -> Image.Image:
        key = (
            "final_photo_frame",
            self.final_photo,
            self.blessing_image,
            self.width,
            self.height,
            self.blessing_width_ratio,
            self.blessing_height_ratio,
            self.blessing_opacity,
        )
        cached = self.resize_cache.get(key)
        if cached is not None:
            return cached.copy()
        if self.final_photo is None:
            return self.golden_background(0.0)
        img = self.load_still(self.final_photo)
        if img is None:
            return self.golden_background(0.0)

        bg = self.fit_image_cover(img, self.width, self.height).filter(
            ImageFilter.GaussianBlur(radius=max(10, self.width // 90))
        )
        bg = ImageEnhance.Brightness(bg).enhance(0.58).convert("RGBA")

        photo = self.fit_image_contain(img, int(self.width * 0.92), int(self.height * 0.9))
        border = max(6, self.width // 180)
        shadow = max(18, self.width // 70)
        framed = ImageOps.expand(photo, border=border, fill=(255, 250, 232, 255))
        layer = Image.new("RGBA", (framed.width + shadow * 2, framed.height + shadow * 2), (0, 0, 0, 0))
        sh = Image.new("RGBA", framed.size, (0, 0, 0, 130)).filter(ImageFilter.GaussianBlur(radius=shadow / 2))
        layer.alpha_composite(sh, (shadow, shadow))
        layer.alpha_composite(framed, (shadow, shadow))

        left = safe_int((self.width - layer.width) / 2)
        top = safe_int((self.height - layer.height) / 2)
        bg.alpha_composite(layer, (left, top))
        self.paste_blessing_image(bg)
        return self.resize_cache.put(key, bg).copy()

    def paste_blessing_image(self, canvas: Image.Image) -> None:
        if self.blessing_image is None or self.blessing_opacity <= 0:
            return
        img = self.load_still(self.blessing_image)
        if img is None:
            return
        max_w = int(self.width * self.blessing_width_ratio)
        max_h = int(self.height * self.blessing_height_ratio)
        layer = self.fit_image_contain(img, max_w, max_h).copy()
        if self.blessing_opacity < 0.995:
            alpha = layer.getchannel("A")
            layer.putalpha(ImageEnhance.Brightness(alpha).enhance(self.blessing_opacity))
        left = safe_int((self.width - layer.width) / 2)
        top = safe_int((self.height - layer.height) / 2)
        canvas.alpha_composite(layer, (left, top))

    def paste_segment(self, canvas: Image.Image, seg: RenderSegment, t_us: int) -> None:
        local_us = t_us - seg.start_us
        if local_us < 0 or local_us >= seg.duration_us:
            return
        img = self.segment_image(seg, local_us)
        if img is None:
            return
        x, y, sx, sy, rotation, alpha = self.transform_values(seg, local_us)
        layer = self.fit_layer(img, seg, sx, sy)
        if rotation:
            layer = layer.rotate(-rotation, expand=True, resample=Image.Resampling.BICUBIC)
        layer = self.decorate_photo(layer, seg)
        if alpha < 0.995:
            a = layer.getchannel("A")
            layer.putalpha(ImageEnhance.Brightness(a).enhance(alpha))

        cx = self.width / 2.0 + x * self.width / 2.0
        cy = self.height / 2.0 - y * self.height / 2.0
        left = safe_int(cx - layer.width / 2.0)
        top = safe_int(cy - layer.height / 2.0)
        canvas.alpha_composite(layer, (left, top))

    def render_timeline_frame(self, t: float, t_us: int) -> Image.Image:
        frame = self.golden_background(t)
        active = [s for s in self.segments if s.start_us <= t_us < s.end_us]
        active.sort(key=lambda s: s.render_index)
        for seg in active:
            self.paste_segment(frame, seg, t_us)
        return frame.convert("RGB")

    def render_frame(self, frame_no: int) -> Image.Image:
        t = frame_no / self.fps
        t_us = int(t * US)
        if self.final_photo is not None and self.final_photo_at_s is not None and t >= self.final_photo_at_s:
            final_frame = self.final_photo_frame().convert("RGB")
            if self.final_photo_fade > 0 and t < self.final_photo_at_s + self.final_photo_fade:
                base_frame = self.render_timeline_frame(t, t_us)
                alpha = smoothstep((t - self.final_photo_at_s) / self.final_photo_fade)
                return Image.blend(base_frame, final_frame, alpha)
            return final_frame
        return self.render_timeline_frame(t, t_us)


def find_audio(draft: Dict[str, Any], materials: Dict[str, Material], resolver: AssetResolver) -> Optional[Path]:
    audio_ids = {
        str(seg.get("material_id") or "")
        for track in draft.get("tracks", []) or []
        if track.get("type") == "audio"
        for seg in track.get("segments", []) or []
    }
    for mid in audio_ids:
        mat = materials.get(mid)
        if mat:
            p = resolver.resolve(mat.path, mat.name)
            if p and p.suffix.lower() in AUDIO_EXTS:
                return p
    return None


def encode_video(
    renderer: Renderer,
    output: Path,
    audio: Optional[Path],
    crf: int,
    preset: str,
    audio_bitrate: str,
    overwrite: bool,
) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH")
    output.parent.mkdir(parents=True, exist_ok=True)
    total_frames = max(1, math.ceil(renderer.duration_s * renderer.fps))
    base_cmd = [
        ffmpeg,
        "-y" if overwrite else "-n",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{renderer.width}x{renderer.height}",
        "-r",
        str(renderer.fps),
        "-i",
        "-",
    ]
    if audio:
        base_cmd += ["-stream_loop", "-1", "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0", "-shortest"]
    else:
        base_cmd += ["-an"]
    cmd = base_cmd + [
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
    ]
    if audio:
        cmd.extend(["-c:a", "aac", "-b:a", audio_bitrate])
    cmd.extend(["-movflags", "+faststart", str(output)])
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        last_pct = -1
        for i in range(total_frames):
            frame = renderer.render_frame(i)
            proc.stdin.write(frame.tobytes())
            pct = int((i + 1) * 100 / total_frames)
            if pct != last_pct and (pct % 5 == 0 or pct == 100):
                print(f"render {pct:3d}% ({i + 1}/{total_frames})", file=sys.stderr)
                last_pct = pct
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
    code = proc.wait()
    if code != 0:
        raise RuntimeError(f"ffmpeg exited with code {code}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Render a Jianying/CapCut draft approximation from local media.")
    parser.add_argument("draft_source", nargs="?", type=Path, help="Draft directory or draft_content.json")
    parser.add_argument("--draft-dir", type=Path, default=None, help="Draft directory, kept for compatibility")
    parser.add_argument("--media-dir", type=Path, action="append", default=None, help="Media search directory, repeatable")
    parser.add_argument("--output", type=Path, default=None, help="Output mp4 path")
    parser.add_argument("--draft", default="longest", help="'longest', embedded draft index, id, or subdraft path fragment")
    parser.add_argument("--list-drafts", action="store_true", help="List selectable plaintext drafts and exit")
    parser.add_argument("--fps", type=int, default=30, help="Output frame rate")
    parser.add_argument("--width", type=int, default=1920, help="Output width")
    parser.add_argument("--height", type=int, default=1080, help="Output height")
    parser.add_argument("--scale", type=float, default=1.0, help="Scale output size, useful for preview")
    parser.add_argument("--max-seconds", type=float, default=0.0, help="Render only the first N seconds for preview")
    parser.add_argument("--duration", type=float, default=0.0, help="Set total output duration in seconds")
    parser.add_argument(
        "--play-seconds",
        "--switch-to-final-at",
        dest="play_seconds",
        type=float,
        default=None,
        help="Play the draft timeline for N seconds, then switch to --final-photo until the output ends",
    )
    parser.add_argument("--final-photo", type=Path, default=None, help="Image shown after --play-seconds")
    parser.add_argument("--final-photo-fade", type=float, default=0.25, help="Fade seconds when switching to --final-photo")
    parser.add_argument("--blessing-image", type=Path, default=None, help="Transparent image centered over --final-photo until the end")
    parser.add_argument("--blessing-width-ratio", type=float, default=0.72, help="Max blessing image width as a fraction of video width")
    parser.add_argument("--blessing-height-ratio", type=float, default=0.32, help="Max blessing image height as a fraction of video height")
    parser.add_argument("--blessing-opacity", type=float, default=1.0, help="Blessing image opacity from 0 to 1")
    parser.add_argument("--first-photo-hold-extra", type=float, default=1.0, help="Extra hold seconds for the first centered photo")
    parser.add_argument("--clip-fade", type=float, default=0.22, help="Approximate per-clip fade in/out seconds")
    parser.add_argument("--fallback-media", action=argparse.BooleanOptionalAction, default=True, help="Substitute missing template photos from media directories")
    parser.add_argument("--audio", action=argparse.BooleanOptionalAction, default=True, help="Render with draft or explicit audio")
    parser.add_argument("--audio-file", type=Path, default=None, help="Audio file to use instead of draft audio")
    parser.add_argument("--crf", type=int, default=20, help="x264 CRF quality")
    parser.add_argument("--preset", default="medium", help="x264 preset")
    parser.add_argument("--audio-bitrate", default="192k", help="AAC audio bitrate")
    parser.add_argument("--overwrite", action=argparse.BooleanOptionalAction, default=True, help="Overwrite output")
    parser.add_argument("--seed", type=int, default=20260602, help="Seed for synthetic glitter background")
    return parser.parse_args()


def draft_project_dir(requested_source: Path, selected_path: Path) -> Path:
    if requested_source.is_dir():
        return requested_source
    if selected_path.name == "draft_content.json" and selected_path.parent.parent.name == "subdraft":
        return selected_path.parent.parent.parent
    return selected_path.parent


def resolve_final_photo(root: Path, requested: Path, resolver: AssetResolver) -> Path:
    direct = resolve_path(root, requested)
    if direct.exists() and direct.is_file():
        resolved = direct
    else:
        found = resolver.resolve_media(str(requested), requested.name)
        if found is None:
            raise RuntimeError(f"Final photo not found: {requested}")
        resolved = found
    if resolved.suffix.lower() not in IMAGE_EXTS:
        raise RuntimeError(f"Final photo must be an image file: {resolved}")
    return resolved


def resolve_blessing_image(root: Path, requested: Path, resolver: AssetResolver) -> Path:
    direct = resolve_path(root, requested)
    if direct.exists() and direct.is_file():
        resolved = direct
    else:
        found = resolver.resolve_media(str(requested), requested.name)
        if found is None:
            raise RuntimeError(f"Blessing image not found: {requested}")
        resolved = found
    if resolved.suffix.lower() not in IMAGE_EXTS:
        raise RuntimeError(f"Blessing image must be an image file: {resolved}")
    return resolved


def main() -> int:
    args = parse_args()
    root = Path.cwd()
    raw_draft_source = args.draft_dir or args.draft_source
    draft_source = resolve_path(root, raw_draft_source) if raw_draft_source else default_draft_source(root)
    media_dirs = [resolve_path(root, p) for p in args.media_dir] if args.media_dir else default_media_dirs(root)
    output = resolve_path(root, args.output) if args.output else default_output_path(root, "capcut_draft_render.mp4")

    if args.list_drafts:
        print_draft_list(collect_embedded_drafts(draft_source))
        return 0

    source_path, draft = choose_draft(draft_source, args.draft)
    draft_dir = draft_project_dir(draft_source, source_path)
    materials = material_maps(draft)
    segments = parse_segments(draft, materials)
    if not segments:
        raise RuntimeError("Selected draft has no renderable video/sticker segments")

    resolver = AssetResolver(root, draft_dir, media_dirs, search_project_root=args.media_dir is None)
    filename_photos = media_photos(resolver)
    resolve_segment_sources(segments, resolver, filename_photos, allow_fallback=args.fallback_media)
    first_photo_extra_us = extend_first_photo_hold(segments, args.first_photo_hold_extra)
    sequenced_photo_segments = apply_filename_photo_sequence(segments, filename_photos) if args.fallback_media else 0

    width = max(2, int(args.width * args.scale) // 2 * 2)
    height = max(2, int(args.height * args.scale) // 2 * 2)
    output_duration = args.duration if args.duration > 0 else args.max_seconds
    if output_duration > 0:
        draft = dict(draft)
        draft["duration"] = int(output_duration * US)
    elif first_photo_extra_us > 0:
        draft = dict(draft)
        draft["duration"] = int(draft.get("duration") or max((s.end_us for s in segments), default=0)) + first_photo_extra_us

    final_photo: Optional[Path] = None
    final_photo_at_s: Optional[float] = None
    blessing_image: Optional[Path] = None
    if args.final_photo is not None:
        if args.play_seconds is None:
            raise RuntimeError("--final-photo requires --play-seconds N (or --switch-to-final-at N)")
        final_photo = resolve_final_photo(root, args.final_photo, resolver)
        final_photo_at_s = max(0.0, args.play_seconds)
    elif args.play_seconds is not None:
        raise RuntimeError("--play-seconds requires --final-photo")
    if args.blessing_image is not None:
        if final_photo is None:
            raise RuntimeError("--blessing-image requires --final-photo and --play-seconds")
        blessing_image = resolve_blessing_image(root, args.blessing_image, resolver)

    if args.audio_file:
        audio = resolve_path(root, args.audio_file)
    elif args.audio:
        audio = find_audio(draft, materials, resolver)
    else:
        audio = None
    missing = [s for s in segments if s.track_type == "video" and s.resolved_path is None and s.fallback_path is None]
    substituted = [s for s in segments if s.fallback_path is not None]
    print(f"draft source: {draft_source}")
    print(f"selected draft: {source_path}")
    print("media dirs:")
    for media_dir in media_dirs:
        print(f"  {media_dir}")
    print(f"duration: {us_to_s(int(draft.get('duration') or 0)):.2f}s, segments: {len(segments)}")
    print(f"resolved media: {len(segments) - len(missing)} / {len(segments)}")
    if sequenced_photo_segments:
        print(f"photo sequence: filename order, {len(filename_photos)} images -> {sequenced_photo_segments} photo segments")
    if first_photo_extra_us > 0:
        print(f"first photo extra hold: {us_to_s(first_photo_extra_us):.2f}s")
    if substituted:
        print(f"substituted missing template photos: {len(substituted)}")
    if final_photo is not None and final_photo_at_s is not None:
        print(f"final photo: {final_photo}")
        print(f"switch to final photo at: {final_photo_at_s:.2f}s")
        if blessing_image is not None:
            print(f"blessing image: {blessing_image}")
        if final_photo_at_s >= us_to_s(int(draft.get("duration") or 0)):
            print("warning: final photo switch time is at or after the output duration", file=sys.stderr)
    if audio:
        print(f"audio: {audio}")
    else:
        print("audio: none")

    renderer = Renderer(
        draft=draft,
        segments=segments,
        output_size=(width, height),
        fps=max(1, args.fps),
        clip_fade=max(0.0, args.clip_fade),
        seed=args.seed,
        final_photo=final_photo,
        final_photo_at_s=final_photo_at_s,
        final_photo_fade=max(0.0, args.final_photo_fade),
        blessing_image=blessing_image,
        blessing_width_ratio=args.blessing_width_ratio,
        blessing_height_ratio=args.blessing_height_ratio,
        blessing_opacity=args.blessing_opacity,
    )
    encode_video(
        renderer=renderer,
        output=output,
        audio=audio if args.audio else None,
        crf=args.crf,
        preset=args.preset,
        audio_bitrate=args.audio_bitrate,
        overwrite=args.overwrite,
    )
    print(f"wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
