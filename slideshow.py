#!/usr/bin/env python3
"""Photo Slideshow Maker — turn a folder of photos into an MP4 slideshow.

Features
--------
* Ken Burns effects (zoom in/out, pans, diagonal) that vary per photo
* Varied ``xfade`` transitions between slides
* Optional opening / closing title cards (Unicode text, including Hebrew,
  shaped correctly when ffmpeg is built with libfribidi/libharfbuzz)
* Optional background music (looped, trimmed and faded to fit)
* Optional short video clips mixed in with the photos
* Configurable duration per photo, resolution, frame rate and fit mode

Requirements: Python 3.10+ and ffmpeg/ffprobe on PATH. No other dependencies.

Example
-------
    python3 slideshow.py ~/Pictures/trip -o trip.mp4 \
        --opening-text "Our Trip" --music song.mp3 --duration 4
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass
from pathlib import Path

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif",
                    ".tif", ".tiff", ".avif", ".heic", ".heif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}

EFFECTS = ["zoom-in", "zoom-out", "pan-left", "pan-right",
           "pan-up", "pan-down", "diagonal", "zoom-in"]

# Transitions supported by ffmpeg's xfade filter (a curated, good-looking set).
TRANSITIONS = ["fade", "slideleft", "slideright", "slideup", "slidedown",
               "wipeleft", "wiperight", "circleopen", "circleclose",
               "dissolve", "smoothleft", "smoothright", "smoothup",
               "smoothdown", "diagtl", "diagbr", "pixelize", "radial"]

RESOLUTION_PRESETS = {
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "4k": (3840, 2160),
    "vertical": (1080, 1920),   # reels / shorts / stories
    "square": (1080, 1080),
}

# DejaVu first: it covers Hebrew *and* punctuation (some Hebrew-only fonts
# render "!" as a tofu box, and drawtext has no font fallback).
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansHebrew-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


@dataclass
class Segment:
    """One piece of the final video (photo, video clip or title card)."""
    kind: str            # "image" | "video" | "title"
    duration: float
    path: Path | None = None
    text: str = ""
    effect: str = "zoom-in"
    label: str = ""


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def natural_key(path: Path) -> list:
    """Sort key so photo2.jpg comes before photo10.jpg."""
    return [int(t) if t.isdigit() else t.lower()
            for t in re.split(r"(\d+)", path.name)]


def parse_resolution(value: str) -> tuple[int, int]:
    value = value.strip().lower()
    if value in RESOLUTION_PRESETS:
        return RESOLUTION_PRESETS[value]
    match = re.fullmatch(r"(\d+)x(\d+)", value)
    if not match:
        presets = ", ".join(sorted(RESOLUTION_PRESETS))
        raise argparse.ArgumentTypeError(
            f"resolution must look like 1920x1080 or be one of: {presets}")
    width, height = int(match.group(1)), int(match.group(2))
    if width % 2 or height % 2:
        raise argparse.ArgumentTypeError("width and height must be even numbers")
    return width, height


def transition_offsets(durations: list[float], transition: float) -> list[float]:
    """xfade offsets: when each transition (starting at slide 2) begins."""
    offsets, elapsed = [], 0.0
    for i, duration in enumerate(durations[:-1]):
        elapsed += duration
        offsets.append(elapsed - transition * (i + 1))
    return offsets


def wrap_text(text: str, width: int, fontsize: int) -> str:
    """Wrap title text to roughly fit the frame width."""
    chars = max(8, int(width / (fontsize * 0.55)))
    lines: list[str] = []
    for paragraph in text.split("\n"):
        lines.extend(textwrap.wrap(paragraph, chars) or [""])
    return "\n".join(lines)


def find_font(explicit: str | None) -> str | None:
    if explicit:
        if not Path(explicit).is_file():
            raise SystemExit(f"font file not found: {explicit}")
        return explicit
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    fc_match = shutil.which("fc-match")
    if fc_match:
        result = subprocess.run([fc_match, "-f", "%{file}", ":lang=he"],
                                capture_output=True, text=True)
        if result.returncode == 0 and Path(result.stdout.strip()).is_file():
            return result.stdout.strip()
    return None


def escape_filter_path(path: str) -> str:
    return path.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def run(cmd: list[str], what: str) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-8:])
        raise RuntimeError(f"ffmpeg failed while {what}:\n{tail}")


def probe_duration(path: Path) -> float | None:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Segment rendering
# --------------------------------------------------------------------------- #

def fit_filter(width: int, height: int, fit: str) -> str:
    """Scale/crop one input frame to exactly width x height."""
    if fit == "cover":
        return (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height}")
    if fit == "contain":
        return (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black")
    # blur: blurred, darkened copy of the photo fills the background
    return (
        "split=2[bg][fg];"
        f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},gblur=sigma=40,eq=brightness=-0.12[bgb];"
        f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fgs];"
        "[bgb][fgs]overlay=(W-w)/2:(H-h)/2"
    )


def ken_burns(effect: str, frames: int, width: int, height: int,
              fps: int, amount: float) -> str:
    """zoompan expression for one Ken Burns move. Input is 2x output size."""
    last = max(frames - 1, 1)
    progress = f"on/{last}"
    zoomed = 1.0 + amount
    center_x = "iw/2-(iw/zoom/2)"
    center_y = "ih/2-(ih/zoom/2)"
    moves = {
        "zoom-in":  (f"1+{amount}*{progress}", center_x, center_y),
        "zoom-out": (f"{zoomed}-{amount}*{progress}", center_x, center_y),
        "pan-right": (str(zoomed), f"(iw-iw/zoom)*{progress}", center_y),
        "pan-left":  (str(zoomed), f"(iw-iw/zoom)*(1-{progress})", center_y),
        "pan-down":  (str(zoomed), center_x, f"(ih-ih/zoom)*{progress}"),
        "pan-up":    (str(zoomed), center_x, f"(ih-ih/zoom)*(1-{progress})"),
        "diagonal":  (f"1+{amount}*{progress}",
                      f"(iw-iw/zoom)*{progress}",
                      f"(ih-ih/zoom)*{progress}"),
    }
    z, x, y = moves.get(effect, moves["zoom-in"])
    return (f"zoompan=z='{z}':x='{x}':y='{y}'"
            f":d={frames}:s={width}x{height}:fps={fps}")


def drawtext(textfile: Path, font: str | None, fontsize: int,
             y: str, color: str = "white") -> str:
    parts = []
    if font:
        parts.append(f"fontfile='{escape_filter_path(font)}'")
    parts += [
        f"textfile='{escape_filter_path(str(textfile))}'",
        f"fontsize={fontsize}",
        f"fontcolor={color}",
        "borderw=2",
        "bordercolor=black@0.55",
        "line_spacing=12",
        "text_align=center",
        "x=(w-text_w)/2",
        f"y={y}",
    ]
    return "drawtext=" + ":".join(parts)


def render_segment(seg: Segment, out: Path, args, tmp: Path, index: int) -> None:
    width, height = args.resolution
    fps = args.fps
    encode = ["-an", "-c:v", "libx264", "-preset", args.preset,
              "-crf", str(args.crf), "-pix_fmt", "yuv420p",
              "-r", str(fps), str(out)]

    if seg.kind == "title":
        fontsize = max(28, width // 18)
        textfile = tmp / f"title-{index}.txt"
        textfile.write_text(wrap_text(seg.text, width, fontsize),
                            encoding="utf-8")
        fade_out_start = max(seg.duration - 0.5, 0)
        vf = (drawtext(textfile, args.font, fontsize, "(h-text_h)/2")
              + f",fade=t=in:st=0:d=0.5,fade=t=out:st={fade_out_start}:d=0.5"
              + ",format=yuv420p")
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", f"color=c={args.title_bg}:s={width}x{height}:r={fps}",
             "-t", str(seg.duration), "-vf", vf, *encode],
            f"rendering title card {seg.label!r}")
        return

    assert seg.path is not None
    caption = ""
    if args.captions and seg.kind == "image":
        textfile = tmp / f"caption-{index}.txt"
        textfile.write_text(seg.path.stem.replace("_", " ").replace("-", " "),
                            encoding="utf-8")
        caption = "," + drawtext(textfile, args.font, max(20, width // 36),
                                 "h-text_h-36")

    if seg.kind == "video":
        vf = (fit_filter(width, height, args.fit)
              + f",fps={fps},tpad=stop_mode=clone:stop_duration={seg.duration}"
              + caption + ",format=yuv420p")
        run(["ffmpeg", "-y", "-v", "error",
             "-ss", str(args.video_start), "-i", str(seg.path),
             "-t", str(seg.duration), "-vf", vf, *encode],
            f"rendering video clip {seg.path.name}")
        return

    # Photo: work at 2x size before zoompan to keep the move smooth.
    big_w, big_h = width * 2, height * 2
    base = fit_filter(big_w, big_h, args.fit)
    if seg.effect == "none":
        vf = base + f",scale={width}:{height}" + caption + ",format=yuv420p"
        run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(seg.path),
             "-t", str(seg.duration), "-vf", vf, *encode],
            f"rendering photo {seg.path.name}")
    else:
        frames = max(2, round(seg.duration * fps))
        vf = (base + "," + ken_burns(seg.effect, frames, width, height,
                                     fps, args.zoom_amount)
              + caption + ",format=yuv420p")
        run(["ffmpeg", "-y", "-v", "error", "-i", str(seg.path),
             "-vf", vf, "-frames:v", str(frames), *encode],
            f"rendering photo {seg.path.name}")


# --------------------------------------------------------------------------- #
# Final assembly
# --------------------------------------------------------------------------- #

def assemble(segment_files: list[Path], segments: list[Segment],
             args, total: float) -> None:
    width, height = args.resolution
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for file in segment_files:
        cmd += ["-i", str(file)]
    music_index = len(segment_files)
    if args.music:
        cmd += ["-stream_loop", "-1", "-i", str(args.music)]
    else:
        cmd += ["-f", "lavfi", "-i",
                "anullsrc=channel_layout=stereo:sample_rate=44100"]

    filters = [f"[{i}:v]settb=AVTB,fps={args.fps},format=yuv420p[v{i}]"
               for i in range(len(segment_files))]
    if len(segment_files) == 1:
        filters.append("[v0]null[vout]")
    elif args.transition_duration <= 0:
        joined = "".join(f"[v{i}]" for i in range(len(segment_files)))
        filters.append(f"{joined}concat=n={len(segment_files)}:v=1:a=0[vout]")
    else:
        offsets = transition_offsets([s.duration for s in segments],
                                     args.transition_duration)
        current = "v0"
        for i, offset in enumerate(offsets, start=1):
            name = args.transitions[(i - 1) % len(args.transitions)]
            label = "vout" if i == len(offsets) else f"x{i}"
            filters.append(
                f"[{current}][v{i}]xfade=transition={name}"
                f":duration={args.transition_duration}:offset={offset:.3f}"
                f"[{label}]")
            current = label

    fade_out = min(2.0, total / 2)
    audio = (f"[{music_index}:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,"
             f"volume={args.music_volume},"
             f"afade=t=in:st=0:d={min(1.0, total / 2):.3f},"
             f"afade=t=out:st={max(total - fade_out, 0):.3f}:d={fade_out:.3f}"
             "[aout]")
    filters.append(audio)

    cmd += ["-filter_complex", ";".join(filters),
            "-map", "[vout]", "-map", "[aout]",
            "-t", f"{total:.3f}",
            "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf),
            "-pix_fmt", "yuv420p", "-r", str(args.fps),
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", str(args.output)]
    run(cmd, "assembling the final video")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="slideshow.py",
        description="Turn a folder of photos into an MP4 slideshow "
                    "with Ken Burns effects and transitions.")
    parser.add_argument("input", type=Path,
                        help="folder containing photos (and optional videos)")
    parser.add_argument("-o", "--output", type=Path, default=Path("slideshow.mp4"),
                        help="output MP4 file (default: slideshow.mp4)")
    parser.add_argument("--config", type=Path,
                        help="JSON file with default options (see examples/)")
    parser.add_argument("--duration", type=float, default=3.5,
                        help="seconds per photo (default: 3.5)")
    parser.add_argument("--video-duration", type=float, default=5.0,
                        help="max seconds per video clip (default: 5)")
    parser.add_argument("--video-start", type=float, default=0.0,
                        help="start each video clip at this second (default: 0)")
    parser.add_argument("--no-videos", action="store_true",
                        help="ignore video files in the folder")
    parser.add_argument("--resolution", type=parse_resolution,
                        default=(1920, 1080),
                        help="1920x1080, 720p, 1080p, 4k, vertical or square "
                             "(default: 1080p)")
    parser.add_argument("--fps", type=int, default=30, help="frame rate (default: 30)")
    parser.add_argument("--fit", choices=["cover", "blur", "contain"],
                        default="cover",
                        help="how photos fill the frame (default: cover)")
    parser.add_argument("--effect", default="varied",
                        help="varied, random, none, or one of: "
                             + ", ".join(sorted(set(EFFECTS))))
    parser.add_argument("--zoom-amount", type=float, default=0.15,
                        help="Ken Burns zoom/pan amount (default: 0.15)")
    parser.add_argument("--transition", default="varied",
                        help="varied, random, none, a single xfade name, or a "
                             "comma-separated list (default: varied)")
    parser.add_argument("--transition-duration", type=float, default=0.8,
                        help="seconds per transition (default: 0.8)")
    parser.add_argument("--opening-text", default="",
                        help="text for an opening title card")
    parser.add_argument("--closing-text", default="",
                        help="text for a closing title card")
    parser.add_argument("--title-duration", type=float, default=3.0,
                        help="seconds per title card (default: 3)")
    parser.add_argument("--title-bg", default="0x1a1a2e",
                        help="title card background color (default: 0x1a1a2e)")
    parser.add_argument("--font", default=None,
                        help="path to a .ttf font for titles/captions "
                             "(auto-detected, Hebrew-capable if available)")
    parser.add_argument("--captions", action="store_true",
                        help="show each photo's file name as a caption")
    parser.add_argument("--music", type=Path, default=None,
                        help="background music file (looped and faded to fit)")
    parser.add_argument("--music-volume", type=float, default=0.9,
                        help="music volume 0.0-1.0 (default: 0.9)")
    parser.add_argument("--recursive", action="store_true",
                        help="also look in sub-folders")
    parser.add_argument("--shuffle", action="store_true",
                        help="shuffle the order of the media")
    parser.add_argument("--seed", type=int, default=42,
                        help="random seed for shuffle/random choices (default: 42)")
    parser.add_argument("--crf", type=int, default=20,
                        help="video quality, lower is better (default: 20)")
    parser.add_argument("--preset", default="medium",
                        help="x264 preset: ultrafast..veryslow (default: medium)")
    parser.add_argument("--skip-broken", action="store_true",
                        help="skip files ffmpeg cannot read instead of stopping")
    parser.add_argument("--keep-temp", action="store_true",
                        help="keep the temporary segment files (for debugging)")
    parser.add_argument("--list", action="store_true",
                        help="only list the media that would be used, then exit")
    return parser


def apply_config(parser: argparse.ArgumentParser, argv: list[str]) -> None:
    """Load --config JSON values as parser defaults (CLI still wins)."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config", type=Path)
    known, _ = pre.parse_known_args(argv)
    if not known.config:
        return
    if not known.config.is_file():
        raise SystemExit(f"config file not found: {known.config}")
    data = json.loads(known.config.read_text(encoding="utf-8"))
    valid = {action.dest for action in parser._actions}
    defaults = {}
    for key, value in data.items():
        dest = key.replace("-", "_")
        if dest not in valid:
            raise SystemExit(f"unknown option in config file: {key}")
        if dest == "resolution" and isinstance(value, str):
            value = parse_resolution(value)
        if dest in {"output", "music"} and value:
            value = Path(value)
        defaults[dest] = value
    parser.set_defaults(**defaults)


def collect_media(args) -> list[Path]:
    if not args.input.is_dir():
        raise SystemExit(f"input folder not found: {args.input}")
    files = args.input.rglob("*") if args.recursive else args.input.iterdir()
    media = []
    for path in files:
        if not path.is_file() or path.name.startswith("."):
            continue
        suffix = path.suffix.lower()
        if suffix in IMAGE_EXTENSIONS:
            media.append(path)
        elif suffix in VIDEO_EXTENSIONS and not args.no_videos:
            media.append(path)
    media.sort(key=natural_key)
    if args.shuffle:
        random.Random(args.seed).shuffle(media)
    return media


def choose_effects(args, count: int) -> list[str]:
    if args.effect == "varied":
        return [EFFECTS[i % len(EFFECTS)] for i in range(count)]
    if args.effect == "random":
        rng = random.Random(args.seed)
        return [rng.choice(EFFECTS) for _ in range(count)]
    if args.effect == "none" or args.effect in EFFECTS:
        return [args.effect] * count
    raise SystemExit(f"unknown --effect: {args.effect}")


def choose_transitions(args) -> list[str]:
    value = args.transition.strip().lower()
    if value in {"none", ""}:
        args.transition_duration = 0
        return ["fade"]
    if value == "varied":
        return TRANSITIONS
    if value == "random":
        rng = random.Random(args.seed)
        return [rng.choice(TRANSITIONS) for _ in range(64)]
    names = [name.strip() for name in value.split(",") if name.strip()]
    unknown = [name for name in names if name not in TRANSITIONS]
    if unknown:
        raise SystemExit("unknown transition(s): " + ", ".join(unknown)
                         + "\navailable: " + ", ".join(TRANSITIONS))
    return names


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    apply_config(parser, argv)
    args = parser.parse_args(argv)

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"{tool} not found on PATH — please install ffmpeg.")
    if args.music and not args.music.is_file():
        raise SystemExit(f"music file not found: {args.music}")
    args.font = find_font(args.font)
    args.transitions = choose_transitions(args)

    media = collect_media(args)
    if not media:
        raise SystemExit(f"no photos or videos found in {args.input}")
    if args.list:
        for path in media:
            print(path)
        print(f"{len(media)} file(s)")
        return 0

    effects = choose_effects(args, len(media))
    segments: list[Segment] = []
    if args.opening_text:
        segments.append(Segment("title", args.title_duration,
                                text=args.opening_text, label="opening"))
    for path, effect in zip(media, effects):
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            actual = probe_duration(path)
            available = max((actual or args.video_duration) - args.video_start, 0.1)
            duration = min(args.video_duration, available)
            segments.append(Segment("video", duration, path=path, label=path.name))
        else:
            segments.append(Segment("image", args.duration, path=path,
                                    effect=effect, label=path.name))
    if args.closing_text:
        segments.append(Segment("title", args.title_duration,
                                text=args.closing_text, label="closing"))

    # A transition must be shorter than the shortest slide.
    shortest = min(seg.duration for seg in segments)
    if args.transition_duration >= shortest:
        args.transition_duration = max(shortest / 2, 0.1)
        print(f"note: transition shortened to {args.transition_duration:.2f}s "
              "to fit the shortest slide")

    total = (sum(seg.duration for seg in segments)
             - args.transition_duration * (len(segments) - 1))
    width, height = args.resolution
    print(f"{len(segments)} slide(s), {width}x{height} @ {args.fps}fps, "
          f"about {total:.1f} seconds")

    tmp_context = tempfile.TemporaryDirectory(prefix="slideshow-")
    tmp = Path(tmp_context.name)
    try:
        segment_files: list[Path] = []
        kept: list[Segment] = []
        for index, seg in enumerate(segments, start=1):
            print(f"[{index}/{len(segments)}] {seg.label} ({seg.kind})")
            out = tmp / f"segment-{index:04d}.mp4"
            try:
                render_segment(seg, out, args, tmp, index)
            except RuntimeError:
                if not args.skip_broken or seg.kind == "title":
                    raise
                print(f"  skipped (ffmpeg could not read it): {seg.label}")
                continue
            segment_files.append(out)
            kept.append(seg)
        if not segment_files:
            raise SystemExit("nothing could be rendered")
        if len(kept) != len(segments):
            total = (sum(seg.duration for seg in kept)
                     - args.transition_duration * (len(kept) - 1))
        print("Assembling final video...")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        assemble(segment_files, kept, args, total)
    finally:
        if args.keep_temp:
            print(f"temporary files kept in {tmp}")
        else:
            tmp_context.cleanup()

    size_mb = args.output.stat().st_size / (1024 * 1024)
    print(f"Done: {args.output} ({size_mb:.1f} MB, about {total:.1f} seconds)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
