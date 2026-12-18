import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tele_view.config import load_config
from tele_view.video import SHORTS_FORMAT, VideoError, _checked_duration, _downloaded_source, _ffmpeg, _make_telegram_friendly, _probe, _ydl_opts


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
            self.assertTrue(opts["format"].endswith("/bv*+ba/b"))
            self.assertNotIn("max_filesize", opts)
            self.assertNotIn("cookiefile", opts)
            self.assertNotIn("proxy", opts)
            self.assertEqual(_ydl_opts(cfg, Path(tmp), "https://www.instagram.com/reel/abc/")["format"], "bv*+ba/b")
            os.environ["YOUTUBE_SHORTS_PREVIEW"] = "1"
            self.assertTrue(load_config().youtube_shorts_preview)


class ContentLimitTests(unittest.TestCase):
    def test_ffmpeg_has_no_total_timeout(self):
        with patch("tele_view.video.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run:
            _ffmpeg(["-version"], SimpleNamespace(ffmpeg_threads=1, ffmpeg_timeout=0))
        self.assertIsNone(run.call_args.kwargs["timeout"])

    def test_large_input_transcodes_and_long_video_rejected(self):
        cfg = SimpleNamespace(max_upload_bytes=49*1024*1024, max_video_seconds=600,
                              max_download_mb=0, ffmpeg_threads=1, ffmpeg_timeout=0, min_free_mb=128)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "large.mp4"
            # Sparse file tests input-size logic without allocating 129 MiB.
            with src.open("wb") as f:
                f.truncate(129 * 1024 * 1024)
            info = {"format": {"duration": "600"}, "streams": [
                {"codec_type": "video", "codec_name": "h264"},
                {"codec_type": "audio", "codec_name": "aac"},
            ]}
            def encode(args, cfg):
                Path(args[-1]).write_bytes(b"fixture")
            with patch("tele_view.video._probe", return_value=info), \
                 patch("tele_view.video._ffmpeg", side_effect=encode) as ffmpeg, \
                 patch("tele_view.video.shutil.disk_usage", return_value=SimpleNamespace(free=1024**3)):
                out = _make_telegram_friendly(src, cfg)
                self.assertEqual(out.read_bytes(), b"fixture")
                self.assertIn("libx264", ffmpeg.call_args.args[0])
                info["format"]["duration"] = "600.1"
                with self.assertRaises(VideoError) as caught:
                    _make_telegram_friendly(src, cfg)
                self.assertEqual(caught.exception.code, "duration_limit")

    def test_disk_reserve_is_not_a_file_size_cap(self):
        cfg = SimpleNamespace(max_upload_bytes=49*1024*1024, max_video_seconds=600,
                              max_download_mb=0, ffmpeg_threads=1, ffmpeg_timeout=0, min_free_mb=512)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "video.mp4"
            src.write_bytes(b"fixture")
            info = {"format": {"duration": "30"}, "streams": [{"codec_type": "video", "codec_name": "h264"}]}
            with patch("tele_view.video._probe", return_value=info), \
                 patch("tele_view.video.shutil.disk_usage", return_value=SimpleNamespace(free=100*1024**2)):
                with self.assertRaises(VideoError) as caught:
                    _make_telegram_friendly(src, cfg)
                self.assertEqual(caught.exception.code, "disk_space")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg unavailable")
class VideoOutputTests(unittest.TestCase):
    def test_real_mp4_remux_and_transcode(self):
        cfg = SimpleNamespace(max_upload_bytes=49*1024*1024, max_video_seconds=600,
                              max_download_mb=0, ffmpeg_threads=1, ffmpeg_timeout=0, min_free_mb=128)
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


    def test_real_hevc_remux_and_audio_conversion(self):
        encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                                  text=True, check=True, timeout=10).stdout
        if "libx265" not in encoders or "libopus" not in encoders:
            self.skipTest("HEVC/Opus encoders unavailable")
        cfg = SimpleNamespace(max_upload_bytes=49*1024*1024, max_video_seconds=600,
                              max_download_mb=0, ffmpeg_threads=1, ffmpeg_timeout=0, min_free_mb=128)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "hevc.mkv"
            subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "color=c=blue:s=180x320:r=10",
                            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                            "-t", "1", "-threads", "1", "-c:v", "libx265",
                            "-x265-params", "pools=none:frame-threads=1:log-level=error",
                            "-c:a", "libopus", str(src)],
                           capture_output=True, check=True, timeout=30)
            out = _make_telegram_friendly(src, cfg)
            streams = _probe(out)["streams"]
            codecs = {s["codec_type"]: s["codec_name"] for s in streams}
            self.assertEqual(codecs, {"video": "hevc", "audio": "aac"})
            self.assertEqual(next(s["codec_tag_string"] for s in streams if s["codec_type"] == "video"), "hvc1")


class RegressionTests(unittest.TestCase):
    def test_unknown_container_duration_uses_stream_time(self):
        cfg = SimpleNamespace(max_video_seconds=600)
        info = {"format": {"duration": "N/A"}, "streams": [
            {"codec_type": "video", "duration_ts": 90000, "time_base": "1/3000"},
        ]}
        self.assertEqual(_checked_duration(info, cfg), 30)
        info["streams"][0]["duration_ts"] = 1800300
        with self.assertRaises(VideoError) as caught:
            _checked_duration(info, cfg)
        self.assertEqual(caught.exception.code, "duration_limit")
        info["streams"] = []
        with self.assertRaises(VideoError) as caught:
            _checked_duration(info, cfg)
        self.assertEqual(caught.exception.code, "unknown_duration")

    def test_recover_single_completed_file_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            final = directory / "movie.mp4"
            final.write_bytes(b"fixture")
            (directory / "cover.jpg").write_bytes(b"image")
            (directory / "other.mp4.part").write_bytes(b"partial")
            self.assertEqual(_downloaded_source({}, directory), final)
            self.assertEqual(_downloaded_source({"requested_downloads": [{"filepath": str(directory / "stale.webm")}]}, directory), final)
            (directory / "second.webm").write_bytes(b"second")
            with self.assertRaises(VideoError):
                _downloaded_source({}, directory)
            self.assertEqual(_downloaded_source({"filepath": str(final)}, directory), final)

    def test_hevc_and_non_aac_use_video_copy(self):
        cfg = SimpleNamespace(max_upload_bytes=49*1024*1024, max_video_seconds=600,
                              max_download_mb=0, ffmpeg_threads=1, ffmpeg_timeout=0, min_free_mb=128)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "input.mp4"
            src.write_bytes(b"fixture")
            info = {"format": {"duration": "30"}, "streams": [
                {"codec_type": "video", "codec_name": "hevc"}, {"codec_type": "audio", "codec_name": "opus"}]}
            def encode(args, cfg):
                Path(args[-1]).write_bytes(b"fixture")
            with patch("tele_view.video._probe", return_value=info), \
                 patch("tele_view.video._ffmpeg", side_effect=encode) as ffmpeg, \
                 patch("tele_view.video.shutil.disk_usage", return_value=SimpleNamespace(free=1024**3)):
                _make_telegram_friendly(src, cfg)
                args = ffmpeg.call_args.args[0]
                self.assertEqual(args[args.index("-c:v") + 1], "copy")
                self.assertEqual(args[args.index("-c:a") + 1], "aac")
                self.assertEqual(args[args.index("-tag:v") + 1], "hvc1")

    def test_failed_remux_falls_back_to_transcode(self):
        cfg = SimpleNamespace(max_upload_bytes=49*1024*1024, max_video_seconds=600,
                              max_download_mb=0, ffmpeg_threads=1, ffmpeg_timeout=0, min_free_mb=128)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "input.mp4"
            src.write_bytes(b"fixture")
            info = {"format": {"duration": "30"}, "streams": [{"codec_type": "video", "codec_name": "h264"}]}
            def encode(args, cfg):
                if "copy" in args:
                    Path(args[-1]).write_bytes(b"partial")
                    raise VideoError("failed remux")
                Path(args[-1]).write_bytes(b"complete")
            with patch("tele_view.video._probe", return_value=info), \
                 patch("tele_view.video._ffmpeg", side_effect=encode) as ffmpeg, \
                 patch("tele_view.video.shutil.disk_usage", return_value=SimpleNamespace(free=1024**3)):
                out = _make_telegram_friendly(src, cfg)
                self.assertEqual(out.read_bytes(), b"complete")
                self.assertEqual(ffmpeg.call_count, 2)
                self.assertIn("libx264", ffmpeg.call_args.args[0])
