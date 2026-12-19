"""Tests for slideshow.py.

Unit tests always run. The integration test renders a real slideshow from
synthetic photos and verifies it with ffprobe; it is skipped when ffmpeg
is not installed.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import slideshow  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class TestHelpers(unittest.TestCase):
    def test_natural_sort(self):
        names = [Path("photo10.jpg"), Path("photo2.jpg"), Path("photo1.jpg")]
        ordered = [p.name for p in sorted(names, key=slideshow.natural_key)]
        self.assertEqual(ordered, ["photo1.jpg", "photo2.jpg", "photo10.jpg"])

    def test_parse_resolution(self):
        self.assertEqual(slideshow.parse_resolution("1080p"), (1920, 1080))
        self.assertEqual(slideshow.parse_resolution("vertical"), (1080, 1920))
        self.assertEqual(slideshow.parse_resolution("640x480"), (640, 480))
        with self.assertRaises(Exception):
            slideshow.parse_resolution("huge")
        with self.assertRaises(Exception):
            slideshow.parse_resolution("641x480")  # odd width

    def test_transition_offsets(self):
        # 3 slides of 4s, 1s transitions: transitions start at 3s and 6s.
        self.assertEqual(
            slideshow.transition_offsets([4.0, 4.0, 4.0], 1.0), [3.0, 6.0])
        self.assertEqual(slideshow.transition_offsets([5.0], 1.0), [])

    def test_wrap_text_keeps_hebrew(self):
        wrapped = slideshow.wrap_text("מזל טוב שמואל", 1920, 100)
        self.assertIn("מזל", wrapped)


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe not installed")
class TestRender(unittest.TestCase):
    def test_end_to_end_with_titles_music_and_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            photos = root / "photos"
            photos.mkdir()
            # Three synthetic photos with different colors/sizes.
            specs = [("photo1.jpg", "red", "800x600"),
                     ("photo2.jpg", "green", "600x800"),
                     ("photo10.jpg", "blue", "1024x576")]
            for name, color, size in specs:
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                     "-i", f"color=c={color}:s={size}", "-frames:v", "1",
                     str(photos / name)], check=True)
            # One short synthetic video clip and a music tone.
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "testsrc2=s=640x360:r=30:d=2",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 str(photos / "clip.mp4")], check=True)
            music = root / "music.wav"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "sine=frequency=440:duration=3", str(music)],
                check=True)

            output = root / "out.mp4"
            result = slideshow.main([
                str(photos), "-o", str(output),
                "--resolution", "640x360", "--duration", "2",
                "--video-duration", "2", "--transition-duration", "0.5",
                "--opening-text", "מזל טוב!", "--closing-text", "The End",
                "--title-duration", "1.5", "--music", str(music),
                "--preset", "ultrafast",
            ])
            self.assertEqual(result, 0)
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 10_000)

            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries",
                 "stream=codec_type,width,height", "-show_entries",
                 "format=duration", "-of", "json", str(output)],
                capture_output=True, text=True, check=True)
            info = json.loads(probe.stdout)
            video = [s for s in info["streams"] if s["codec_type"] == "video"]
            audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
            self.assertEqual((video[0]["width"], video[0]["height"]), (640, 360))
            self.assertEqual(len(audio), 1)
            # 1.5 title + 3*2 photos + 2 clip + 1.5 title - 5*0.5 transitions
            self.assertAlmostEqual(float(info["format"]["duration"]), 8.5,
                                   delta=0.6)


if __name__ == "__main__":
    unittest.main()
