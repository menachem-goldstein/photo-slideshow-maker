# Photo Slideshow Maker

Turn a folder of photos into a polished MP4 slideshow — with smooth
Ken Burns zoom/pan effects, varied transitions, optional title cards
(including Hebrew text), optional background music, and support for mixing
short video clips in with the photos.

It is a single Python file with **no dependencies** beyond Python 3.10+
and [ffmpeg](https://ffmpeg.org/).

> **בעברית:** כלי חינמי ופתוח ליצירת סרטוני תמונות עם אפקטים. שמים תמונות
> בתיקייה, מריצים פקודה אחת, ומקבלים סרטון MP4 עם זום ופאן על כל תמונה,
> מעברים מגוונים, כותרות בעברית או באנגלית, ומוזיקת רקע. מתאים למצגות
> בר־מצווה, ימי הולדת, טיולים ואירועים משפחתיים.

## Features

- **Ken Burns effects** — zoom in, zoom out, pans in every direction and
  diagonal moves, varying automatically from photo to photo
  (`--effect varied|random|none|<name>`)
- **Varied transitions** — fade, slides, wipes, circle open/close,
  dissolve, pixelize and more, via ffmpeg's `xfade`
  (`--transition varied|random|none|fade,slideleft,...`)
- **Title cards** — opening and closing text on a colored background,
  with fade in/out. Unicode text works, including right-to-left Hebrew
  (shaped correctly when ffmpeg is built with libfribidi/libharfbuzz,
  as most distro builds are)
- **Background music** — any audio file, looped or trimmed to fit,
  with fade in/out and volume control
- **Video clips** — `.mp4`, `.mov`, `.mkv`, `.webm` files in the folder
  are included as trimmed clips (their own audio is replaced by the music)
- **Fit modes** — `cover` (fill the frame, crop), `blur` (blurred photo
  background, nothing cropped) or `contain` (black bars)
- **Resolutions** — `720p`, `1080p`, `4k`, `vertical` (1080×1920 for
  reels/shorts), `square`, or any `WIDTHxHEIGHT`
- Natural file ordering (`photo2` before `photo10`), optional shuffle,
  recursive folders, per-photo captions from file names, and a JSON
  config file for repeatable settings

## Requirements

- Python 3.10 or newer
- `ffmpeg` and `ffprobe` on your PATH
  (Ubuntu/Debian: `sudo apt install ffmpeg`, macOS: `brew install ffmpeg`)

## Quick start

```bash
git clone https://github.com/menachem-goldstein/photo-slideshow-maker.git
cd photo-slideshow-maker

# A folder of photos -> slideshow.mp4 (1920x1080, 3.5s per photo)
python3 slideshow.py ~/Pictures/trip

# With a title, closing text and music
python3 slideshow.py ~/Pictures/bar-mitzvah -o bar-mitzvah.mp4 \
    --opening-text "שמואל בר מצווה" \
    --closing-text "מזל טוב!" \
    --music klezmer.mp3 \
    --duration 4

# Vertical video for reels / shorts, blurred background so nothing is cropped
python3 slideshow.py ~/Pictures/trip -o reel.mp4 \
    --resolution vertical --fit blur --duration 2.5 \
    --transition-duration 0.5
```

## Options

| Option | Default | Meaning |
|---|---|---|
| `input` | — | Folder with photos (and optional videos) |
| `-o, --output` | `slideshow.mp4` | Output MP4 file |
| `--duration` | `3.5` | Seconds per photo |
| `--video-duration` | `5` | Max seconds per video clip |
| `--video-start` | `0` | Start each video clip at this second |
| `--no-videos` | off | Ignore video files |
| `--resolution` | `1080p` | `720p`, `1080p`, `4k`, `vertical`, `square` or `1920x1080` |
| `--fps` | `30` | Frame rate |
| `--fit` | `cover` | `cover`, `blur` or `contain` |
| `--effect` | `varied` | `varied`, `random`, `none`, `zoom-in`, `zoom-out`, `pan-left`, `pan-right`, `pan-up`, `pan-down`, `diagonal` |
| `--zoom-amount` | `0.15` | How strong the Ken Burns move is |
| `--transition` | `varied` | `varied`, `random`, `none`, one xfade name, or a comma list |
| `--transition-duration` | `0.8` | Seconds per transition |
| `--opening-text` | — | Opening title card text |
| `--closing-text` | — | Closing title card text |
| `--title-duration` | `3` | Seconds per title card |
| `--title-bg` | `0x1a1a2e` | Title background color |
| `--font` | auto | Path to a `.ttf` font for titles/captions |
| `--captions` | off | Show each photo's file name as a caption |
| `--music` | — | Background music file (looped, trimmed, faded) |
| `--music-volume` | `0.9` | Music volume, 0.0–1.0 |
| `--recursive` | off | Include sub-folders |
| `--shuffle` | off | Shuffle media order |
| `--seed` | `42` | Seed for shuffle/random choices |
| `--crf` | `20` | Video quality (lower = better, bigger file) |
| `--preset` | `medium` | x264 speed preset (`ultrafast` … `veryslow`) |
| `--skip-broken` | off | Skip files ffmpeg cannot read |
| `--list` | off | List the media that would be used, then exit |
| `--config` | — | JSON file with default options |

Run `python3 slideshow.py --help` for the full list.

## Config file

For events you repeat (same style every time), save the options once:

```bash
python3 slideshow.py ~/Pictures/event --config examples/config.example.json
```

Command-line options override the config file. See
[`examples/config.example.json`](examples/config.example.json).

## How it works

1. Each photo, video clip and title card is rendered to a short,
   uniform segment (same size, frame rate and pixel format). Photos are
   upscaled 2× before the Ken Burns `zoompan` move, which keeps the
   motion smooth instead of jittery.
2. The segments are joined with `xfade` transitions, and the music
   (or a silent track, for player compatibility) is trimmed and faded
   to the exact total length.
3. The result is H.264 MP4 with AAC audio and `+faststart`, so it plays
   everywhere and streams before it fully downloads.

Total length is roughly
`photos × duration − transitions × transition-duration`, plus title cards.
For a 7-minute video from 144 photos, use about `--duration 3`.

## Notes and limitations

- Video clips keep their picture only; the soundtrack is the music file
  (or silence). This keeps levels predictable for event videos.
- HEIC/AVIF photos work if your ffmpeg build can decode them; otherwise
  convert them to JPEG first, or use `--skip-broken`.
- Very large albums render segment by segment, so memory use stays low,
  but rendering takes time — `--preset fast` or `--resolution 720p`
  speeds things up a lot.

## Tests

```bash
python3 -m unittest discover -s tests
```

The integration test generates three synthetic photos with ffmpeg, renders
a real slideshow with Hebrew titles and music, and verifies the MP4 with
ffprobe. It is skipped automatically if ffmpeg is not installed.

## License

[MIT](LICENSE) © 2026 Menachem Goldstein
