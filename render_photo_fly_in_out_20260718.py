#!/usr/bin/env python3
"""
Render images from any folder as flying collage cards.

The visual style uses a warm light canvas, white framed photos, overlapping
layers, soft shadows/glow, and cards flying in from screen edges before flying
out again.
"""

from __future__ import annotations

import argparse
import math
import random
import shutil
import subprocess
import sys
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

try:
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    np = None


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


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


def default_photo_dir(root: Path) -> Path:
    for name in ("photos", "images", "照片"):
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
    digits = "".join(ch if ch.isdigit() else " " for ch in path.stem).split()
    return (int(digits[0]) if digits else 10**12, path.name.lower())


def media_sort_key(path: Path, mode: str) -> object:
    if mode == "numeric":
        return numeric_sort_key(path)
    if mode == "mtime":
        return (path.stat().st_mtime, path.name.lower())
    return path.name.lower()


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def smoothstep(x: float) -> float:
    x = clamp(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def ease_out_back(x: float) -> float:
    x = clamp(x, 0.0, 1.0)
    c1 = 1.70158
    c3 = c1 + 1.0
    return 1.0 + c3 * (x - 1.0) ** 3 + c1 * (x - 1.0) ** 2


def ease_in_cubic(x: float) -> float:
    x = clamp(x, 0.0, 1.0)
    return x * x * x


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def mix_point(a: Tuple[float, float], b: Tuple[float, float], t: float) -> Tuple[float, float]:
    return (lerp(a[0], b[0], t), lerp(a[1], b[1], t))


@dataclass
class Card:
    path: Path
    image: Image.Image
    start: float
    duration: float
    enter: float
    exit: float
    target: Tuple[float, float]
    start_pos: Tuple[float, float]
    end_pos: Tuple[float, float]
    base_scale: float
    start_scale: float
    end_scale: float
    rotation: float
    start_rotation: float
    end_rotation: float
    z: int

    @property
    def end(self) -> float:
        return self.start + self.duration


class FlyCollageRenderer:
    def __init__(
        self,
        photos: Sequence[Path],
        width: int,
        height: int,
        fps: int,
        card_duration: float,
        stagger: float,
        seed: int,
    ) -> None:
        self.photos = list(photos)
        self.width = width
        self.height = height
        self.fps = fps
        self.card_duration = card_duration
        self.stagger = stagger
        self.rng = random.Random(seed)
        self.cards = self._build_cards()
        self.duration = 1.0 if not self.cards else self.cards[-1].start + card_duration + 1.0
        self.transform_cache: OrderedDict[Tuple[int, int, int], Image.Image] = OrderedDict()
        self.transform_cache_limit = 180
        self.sparkles = [
            (self.rng.random(), self.rng.random(), self.rng.uniform(0.45, 1.4), self.rng.uniform(0, math.tau))
            for _ in range(70)
        ]
        self._bg_grid = None
        if np is not None:
            bg_w = min(width, 960)
            bg_h = max(2, int(bg_w * height / width))
            yy, xx = np.mgrid[0:bg_h, 0:bg_w]
            xx = xx.astype("float32") / max(1, bg_w - 1)
            yy = yy.astype("float32") / max(1, bg_h - 1)
            self._bg_grid = (xx, yy)

    def _load_photo_card(self, path: Path, card_w: int, card_h: int, border: int) -> Image.Image:
        img = Image.open(path)
        img = ImageOps.exif_transpose(img).convert("RGB")
        iw, ih = img.size
        scale = max(card_w / iw, card_h / ih)
        resized = img.resize((max(1, round(iw * scale)), max(1, round(ih * scale))), Image.Resampling.LANCZOS)
        left = max(0, (resized.width - card_w) // 2)
        top = max(0, (resized.height - card_h) // 2)
        crop = resized.crop((left, top, left + card_w, top + card_h)).convert("RGBA")

        framed = ImageOps.expand(crop, border=border, fill=(255, 255, 252, 255))
        glow_pad = max(18, border * 4)
        canvas = Image.new("RGBA", (framed.width + glow_pad * 2, framed.height + glow_pad * 2), (0, 0, 0, 0))
        shadow = Image.new("RGBA", framed.size, (0, 0, 0, 85)).filter(ImageFilter.GaussianBlur(radius=glow_pad * 0.45))
        glow = Image.new("RGBA", framed.size, (255, 245, 226, 120)).filter(ImageFilter.GaussianBlur(radius=glow_pad * 0.28))
        canvas.alpha_composite(shadow, (glow_pad + border // 2, glow_pad + border))
        canvas.alpha_composite(glow, (glow_pad, glow_pad))
        canvas.alpha_composite(framed, (glow_pad, glow_pad))
        return canvas

    def _target_slots(self) -> List[Tuple[float, float, float]]:
        w, h = self.width, self.height
        return [
            (0.22 * w, 0.28 * h, 0.58),
            (0.52 * w, 0.31 * h, 0.72),
            (0.81 * w, 0.32 * h, 0.62),
            (0.20 * w, 0.63 * h, 0.80),
            (0.50 * w, 0.61 * h, 0.66),
            (0.78 * w, 0.65 * h, 0.72),
            (0.06 * w, 0.50 * h, 0.54),
            (0.93 * w, 0.54 * h, 0.56),
            (0.38 * w, 0.82 * h, 0.55),
            (0.64 * w, 0.12 * h, 0.48),
        ]

    def _edge_point(self, side: int, overshoot: float) -> Tuple[float, float]:
        w, h = self.width, self.height
        if side == 0:
            return (-overshoot, self.rng.uniform(0.1 * h, 0.9 * h))
        if side == 1:
            return (w + overshoot, self.rng.uniform(0.1 * h, 0.9 * h))
        if side == 2:
            return (self.rng.uniform(0.1 * w, 0.9 * w), -overshoot)
        return (self.rng.uniform(0.1 * w, 0.9 * w), h + overshoot)

    def _build_cards(self) -> List[Card]:
        slots = self._target_slots()
        cards: List[Card] = []
        border = max(8, self.width // 120)
        for i, path in enumerate(self.photos):
            slot_x, slot_y, slot_scale = slots[i % len(slots)]
            phase = i // len(slots)
            jitter_x = self.rng.uniform(-0.05, 0.05) * self.width
            jitter_y = self.rng.uniform(-0.05, 0.05) * self.height
            target = (
                clamp(slot_x + jitter_x + (phase % 2) * self.width * 0.04, -0.05 * self.width, 1.05 * self.width),
                clamp(slot_y + jitter_y, -0.04 * self.height, 1.04 * self.height),
            )

            try:
                with Image.open(path) as probe:
                    probe = ImageOps.exif_transpose(probe)
                    aspect = probe.width / max(1, probe.height)
            except Exception:
                aspect = 4 / 3
            card_w = int(self.width * self.rng.uniform(0.22, 0.34) * slot_scale / 0.62)
            if aspect < 0.8:
                card_h = int(card_w * 1.22)
            elif aspect > 1.55:
                card_h = int(card_w * 0.60)
            else:
                card_h = int(card_w * 0.75)
            card_w = max(220, min(int(self.width * 0.45), card_w))
            card_h = max(160, min(int(self.height * 0.48), card_h))
            try:
                image = self._load_photo_card(path, card_w, card_h, border)
            except Exception as exc:
                print(f"warning: skip unreadable image {path}: {exc}", file=sys.stderr)
                continue

            in_side = i % 4
            out_side = (in_side + 1 + (i % 2)) % 4
            overshoot = max(image.width, image.height) * 0.85 + self.width * 0.05
            rotation = self.rng.uniform(-3.0, 3.0)
            cards.append(
                Card(
                    path=path,
                    image=image,
                    start=i * self.stagger,
                    duration=self.card_duration,
                    enter=min(1.15, self.card_duration * 0.26),
                    exit=min(1.05, self.card_duration * 0.24),
                    target=target,
                    start_pos=self._edge_point(in_side, overshoot),
                    end_pos=self._edge_point(out_side, overshoot),
                    base_scale=self.rng.uniform(0.96, 1.08),
                    start_scale=self.rng.uniform(0.72, 0.88),
                    end_scale=self.rng.uniform(0.75, 0.9),
                    rotation=rotation,
                    start_rotation=rotation + self.rng.uniform(-12, 12),
                    end_rotation=rotation + self.rng.uniform(-14, 14),
                    z=i % 12,
                )
            )
        return cards

    def background(self, t: float) -> Image.Image:
        w, h = self.width, self.height
        if self._bg_grid is not None and np is not None:
            xx, yy = self._bg_grid
            wave = 0.5 + 0.5 * np.sin((xx * 1.4 + yy * 1.1 + t * 0.04) * math.tau)
            vignette = np.maximum(0.0, 1.0 - np.hypot(xx - 0.52, yy - 0.48) * 0.85)
            r = np.clip(232 + 18 * vignette + 8 * wave, 0, 255)
            g = np.clip(222 + 13 * vignette + 6 * wave, 0, 255)
            b = np.clip(207 + 8 * vignette + 4 * wave, 0, 255)
            bg = Image.fromarray(np.dstack((r, g, b)).astype("uint8"), "RGB").resize((w, h), Image.Resampling.BICUBIC)
        else:
            bg = Image.new("RGB", (w, h), (235, 225, 211))

        layer = bg.convert("RGBA")
        draw = ImageDraw.Draw(layer, "RGBA")
        for sx, sy, speed, phase in self.sparkles:
            x = int(((sx + t * 0.012 * speed) % 1.0) * w)
            y = int((sy + math.sin(t * 0.8 * speed + phase) * 0.025) * h)
            pulse = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * 2.6 * speed + phase))
            r = max(1, int(w / 420 * pulse))
            alpha = int(70 * pulse)
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 248, alpha))
        return layer

    def card_state(self, card: Card, t: float) -> Optional[Tuple[Tuple[float, float], float, float, float]]:
        local = t - card.start
        if local < 0 or local > card.duration:
            return None

        if local < card.enter:
            p = ease_out_back(local / card.enter)
            pos = mix_point(card.start_pos, card.target, p)
            scale = lerp(card.start_scale, card.base_scale, clamp(p, 0, 1))
            rot = lerp(card.start_rotation, card.rotation, clamp(p, 0, 1))
            alpha = smoothstep(local / 0.35)
        elif local > card.duration - card.exit:
            p = ease_in_cubic((local - (card.duration - card.exit)) / card.exit)
            pos = mix_point(card.target, card.end_pos, p)
            scale = lerp(card.base_scale, card.end_scale, p)
            rot = lerp(card.rotation, card.end_rotation, p)
            alpha = smoothstep((card.duration - local) / 0.42)
        else:
            breathe = math.sin((local - card.enter) * 1.7) * 0.018
            drift = (math.sin(local * 0.75 + card.z) * self.width * 0.008, math.cos(local * 0.68 + card.z) * self.height * 0.008)
            pos = (card.target[0] + drift[0], card.target[1] + drift[1])
            scale = card.base_scale + breathe
            rot = card.rotation + math.sin(local * 0.8) * 0.5
            alpha = 1.0
        return pos, scale, rot, alpha

    def paste_card(self, frame: Image.Image, card: Card, state: Tuple[Tuple[float, float], float, float, float], ghost: float = 0.0) -> None:
        (x, y), scale, rotation, alpha = state
        if ghost:
            alpha *= ghost
        if alpha <= 0.01:
            return
        layer = self.transformed_card(card.image, scale, rotation)
        if alpha < 0.995:
            layer = layer.copy()
            a = layer.getchannel("A")
            layer.putalpha(ImageEnhance.Brightness(a).enhance(alpha))
        frame.alpha_composite(layer, (int(x - layer.width / 2), int(y - layer.height / 2)))

    def transformed_card(self, image: Image.Image, scale: float, rotation: float) -> Image.Image:
        q_scale = max(1, int(round(scale * 50)))
        q_rot = int(round(rotation * 2))
        key = (id(image), q_scale, q_rot)
        cached = self.transform_cache.get(key)
        if cached is not None:
            self.transform_cache.move_to_end(key)
            return cached

        scale = q_scale / 50.0
        rotation = q_rot / 2.0
        scaled_w = max(2, int(image.width * scale))
        scaled_h = max(2, int(image.height * scale))
        layer = image.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
        if abs(rotation) > 0.01:
            layer = layer.rotate(rotation, expand=True, resample=Image.Resampling.BICUBIC)
        self.transform_cache[key] = layer
        self.transform_cache.move_to_end(key)
        while len(self.transform_cache) > self.transform_cache_limit:
            self.transform_cache.popitem(last=False)
        return layer

    def render_frame(self, frame_no: int) -> Image.Image:
        t = frame_no / self.fps
        frame = self.background(t)
        active = []
        for card in self.cards:
            state = self.card_state(card, t)
            if state is not None:
                active.append((card.z, card.start, card, state))
        active.sort(key=lambda item: (item[0], item[1]))

        for _, _, card, state in active:
            local = t - card.start
            if local < card.enter or local > card.duration - card.exit:
                prev_t = max(card.start, t - 2 / self.fps)
                prev_state = self.card_state(card, prev_t)
                if prev_state is not None:
                    self.paste_card(frame, card, prev_state, ghost=0.20)
            self.paste_card(frame, card, state)
        return frame.convert("RGB")


def photo_files(
    directory: Path,
    extensions: set[str],
    recursive: bool,
    include_hidden: bool,
    sort_mode: str,
    shuffle: bool,
    limit: int,
    seed: int,
) -> List[Path]:
    pattern = "**/*" if recursive else "*"
    files = []
    for p in directory.glob(pattern):
        if not p.is_file() or p.suffix.lower() not in extensions:
            continue
        if not include_hidden and is_hidden_relative(p, directory):
            continue
        files.append(p)
    files.sort(key=lambda p: media_sort_key(p, sort_mode))
    if shuffle:
        random.Random(seed).shuffle(files)
    if limit > 0:
        files = files[:limit]
    return files


def encode(renderer: FlyCollageRenderer, output: Path, crf: int, preset: str) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found. Please install ffmpeg first.")
    output.parent.mkdir(parents=True, exist_ok=True)
    total = max(1, math.ceil(renderer.duration * renderer.fps))
    cmd = [
        ffmpeg,
        "-y",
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
        "-an",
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
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        last = -1
        for i in range(total):
            frame = renderer.render_frame(i)
            proc.stdin.write(frame.tobytes())
            pct = int((i + 1) * 100 / total)
            if pct != last and (pct % 5 == 0 or pct == 100):
                print(f"render {pct:3d}% ({i + 1}/{total})", file=sys.stderr)
                last = pct
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
    code = proc.wait()
    if code != 0:
        raise RuntimeError(f"ffmpeg exited with code {code}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Make all photos fly in and out as a layered collage video.")
    parser.add_argument("photos", nargs="?", type=Path, help="Folder containing images")
    parser.add_argument("--photo-dir", type=Path, default=None, help="Folder containing images, kept for compatibility")
    parser.add_argument("--output", type=Path, default=None, help="Output mp4 path")
    parser.add_argument("--extensions", default=",".join(sorted(IMAGE_EXTS)), help="Comma-separated image extensions")
    parser.add_argument("--recursive", action=argparse.BooleanOptionalAction, default=False, help="Scan images recursively")
    parser.add_argument("--include-hidden", action="store_true", help="Include hidden files and macOS ._ files")
    parser.add_argument("--sort", choices=["name", "numeric", "mtime"], default="name", help="Input image order")
    parser.add_argument("--shuffle", action="store_true", help="Shuffle input images after sorting")
    parser.add_argument("--limit", type=int, default=0, help="Render at most N images, 0 means all")
    parser.add_argument("--width", type=int, default=1920, help="Output width")
    parser.add_argument("--height", type=int, default=1080, help="Output height")
    parser.add_argument("--scale", type=float, default=1.0, help="Scale output size, e.g. 0.5 for preview")
    parser.add_argument("--fps", type=int, default=30, help="Output frame rate")
    parser.add_argument("--card-duration", type=float, default=5.4, help="Seconds each photo card stays active")
    parser.add_argument("--stagger", type=float, default=0.55, help="Seconds between consecutive photo launches")
    parser.add_argument("--seed", type=int, default=20260602, help="Deterministic layout seed")
    parser.add_argument("--crf", type=int, default=20, help="x264 quality, lower is better")
    parser.add_argument("--preset", default="medium", help="x264 preset")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = Path.cwd()
    input_arg = args.photo_dir or args.photos
    photo_dir = resolve_path(root, input_arg) if input_arg else default_photo_dir(root)
    output = resolve_path(root, args.output) if args.output else default_output_path(root, "photo_fly_collage.mp4")
    extensions = parse_extensions(args.extensions, IMAGE_EXTS)
    photos = photo_files(
        directory=photo_dir,
        extensions=extensions,
        recursive=args.recursive,
        include_hidden=args.include_hidden,
        sort_mode=args.sort,
        shuffle=args.shuffle,
        limit=max(0, args.limit),
        seed=args.seed,
    )
    if not photos:
        raise RuntimeError(f"No images found in {photo_dir}")

    width = max(2, int(args.width * args.scale) // 2 * 2)
    height = max(2, int(args.height * args.scale) // 2 * 2)
    renderer = FlyCollageRenderer(
        photos=photos,
        width=width,
        height=height,
        fps=max(1, args.fps),
        card_duration=max(1.2, args.card_duration),
        stagger=max(0.1, args.stagger),
        seed=args.seed,
    )
    if not renderer.cards:
        raise RuntimeError(f"No readable images found in {photo_dir}")
    print(f"input: {photo_dir}")
    print(f"images: {len(renderer.cards)}")
    print(f"video: {width}x{height}, {args.fps}fps, {renderer.duration:.2f}s")
    encode(renderer, output, crf=args.crf, preset=args.preset)
    print(f"wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
