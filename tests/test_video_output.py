import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tele_view.config import load_config
from tele_view.video import SHORTS_FORMAT, _make_telegram_friendly, _probe, _ydl_opts


class ShortsConfigTests(unittest.TestCase):
    def test_shorts_format_and_config(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "BOT_TOKEN": "test", "DATA_DIR": tmp
        }, clear=True):
            cfg = load_config()
            self.assertFalse(cfg.youtube_shorts_preview)
            opts = _ydl_opts(cfg, Path(tmp), "https://www.youtube.com/shorts/abcdefghijk")
            self.assertEqual(opts["format"], SHORTS_FORMAT)
            self.assertTrue(opts["format"].startswith("b[ext=mp4][vcodec^=avc1][acodec^=mp4a]"))
            self.assertNotIn("cookiefile", opts)
            self.assertNotIn("proxy", opts)
            self.assertEqual(_ydl_opts(cfg, Path(tmp), "https://www.instagram.com/reel/abc/")["format"], "bv*+ba/b")
            os.environ["YOUTUBE_SHORTS_PREVIEW"] = "1"
            self.assertTrue(load_config().youtube_shorts_preview)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg unavailable")
class VideoOutputTests(unittest.TestCase):
    def test_real_mp4_remux_and_transcode(self):
        cfg = SimpleNamespace(max_upload_bytes=49*1024*1024, max_video_seconds=600,
                              max_download_mb=128, ffmpeg_threads=1, ffmpeg_timeout=30)
        with tempfile.TemporaryDirectory() as tmp:
            for codec, ext in (("libx264", "mp4"), ("mpeg4", "avi")):
                src = Path(tmp) / f"input-{codec}.{ext}"
                # Generate our own video+audio, not a platform download.
                subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                                "-f", "lavfi", "-i", "color=c=blue:s=180x320:r=10",
                                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                                "-t", "1", "-threads", "1", "-c:v", codec, "-c:a", "aac", str(src)],
                               capture_output=True, check=True, timeout=30)
                out = _make_telegram_friendly(src, cfg)
                info = _probe(out)
                codecs = {s["codec_type"]: s["codec_name"] for s in info["streams"]}
                self.assertEqual(codecs.get("video"), "h264")
                self.assertEqual(codecs.get("audio"), "aac")
                self.assertGreater(out.stat().st_size, 0)
                self.assertEqual(out.suffix, ".mp4")
                self.assertLessEqual(out.stat().st_size, cfg.max_upload_bytes)
