import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tele_view.cache import Cache
from tele_view.config import env_int, load_config
from tele_view.limits import reject_info


class ResourceTests(unittest.TestCase):
    def test_bounds(self):
        with patch.dict(os.environ, {"MAX_PENDING_JOBS": "0"}):
            with self.assertRaises(SystemExit):
                env_int("MAX_PENDING_JOBS", 8, 1, 64)
        with patch.dict(os.environ, {"FFMPEG_THREADS": "abc"}):
            with self.assertRaises(SystemExit):
                env_int("FFMPEG_THREADS", 1, 1, 8)

    def test_optional_allowlist_and_defaults(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "BOT_TOKEN": "not-real", "DATA_DIR": tmp, "ALLOWED_CHAT_IDS": "", "MAX_JOBS": "1"
        }, clear=True):
            config = load_config()
            self.assertFalse(config.allowed_chat_ids)
            self.assertEqual(config.max_jobs, 1)
            self.assertEqual(config.cache_ttl_seconds, 0)
            self.assertEqual(config.max_pending_jobs, 8)
            self.assertEqual(config.max_download_mb, 0)
            self.assertEqual(config.ffmpeg_timeout, 0)
            self.assertEqual(config.max_video_seconds, 900)
            self.assertEqual(config.max_per_chat_pending, 2)
            self.assertIsNone(reject_info({"duration": 30, "filesize": 100}, config))
            self.assertIsNotNone(reject_info({"duration": 900.1}, config))
            self.assertIsNone(reject_info({"duration": 900, "filesize": 129 * 1024 * 1024}, config))
            self.assertIsNone(reject_info({"duration": 900, "filesize_approx": 1024 * 1024 * 1024}, config))
            self.assertIsNone(reject_info({"duration": 900, "live_status": "was_live"}, config))
            self.assertIsNotNone(reject_info({"live_status": "is_upcoming"}, config))
            self.assertIsNotNone(reject_info({"live_status": "is_live"}, config))
            self.assertIsNotNone(reject_info({"is_live": True}, config))
            self.assertIsNone(reject_info({}, config))

    def test_optional_local_cap_can_still_be_enabled(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "BOT_TOKEN": "not-real", "DATA_DIR": tmp, "MAX_DOWNLOAD_MB": "128", "FFMPEG_TIMEOUT": "180"
        }, clear=True):
            cfg = load_config()
            self.assertEqual(cfg.ffmpeg_timeout, 180)
            self.assertEqual(reject_info({"filesize": 129 * 1024 * 1024}, cfg), "TeleView_limit: download_size")

    def test_cache_prunes_expired_and_can_disable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.db"
            c = Cache(path, ttl_seconds=1)
            c.put("a", "video", "id")
            self.assertEqual(c.get("a")[1], "id")
            c._db.execute("UPDATE cache SET created=0")
            c._db.commit()
            self.assertIsNone(c.get("a"))
            c._db.close()
            before = path.read_bytes()
            with patch("tele_view.cache.sqlite3.connect") as connect:
                off = Cache(path, ttl_seconds=0)
                self.assertIsNone(off._db)
                off.put("b", "video", "id")
                self.assertIsNone(off.get("b"))
                connect.assert_not_called()
            self.assertEqual(before, path.read_bytes())

    def test_default_cache_never_creates_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new.sqlite3"
            with patch("tele_view.cache.sqlite3.connect") as connect:
                cache = Cache(path)
                cache.put("url", "video", "telegram-id", "caption")
                self.assertIsNone(cache.get("url"))
                connect.assert_not_called()
            self.assertFalse(path.exists())



if __name__ == "__main__":
    unittest.main()
