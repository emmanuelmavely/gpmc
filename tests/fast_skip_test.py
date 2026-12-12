import base64
import hashlib
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from gpmc.api import Api
from gpmc.client import Client
from gpmc.db import Storage
from gpmc.hash_cache import HashCache
from gpmc.models import MediaItem
from gpmc.utils import urlsafe_base64


def dedup_key(data: bytes) -> str:
    return urlsafe_base64(base64.b64encode(hashlib.sha1(data).digest()).decode())


def item(media_key: str, key: str, trash: int | None = None) -> MediaItem:
    return MediaItem(
        media_key=media_key,
        file_name=f"{media_key}.jpg",
        dedup_key=key,
        is_canonical=True,
        type=1,
        caption="",
        collection_id="",
        size_bytes=1,
        quota_charged_bytes=0,
        origin="",
        content_version=1,
        utc_timestamp=0,
        server_creation_timestamp=0,
        trash_timestamp=trash,
    )


class TestLibraryCacheSkip(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.media = self.dir / "media"
        self.media.mkdir()
        self.backed_up = self.media / "a.jpg"
        self.backed_up.write_bytes(b"already in google photos")
        self.new = self.media / "b.jpg"
        self.new.write_bytes(b"brand new photo")
        self.trashed = self.media / "c.jpg"
        self.trashed.write_bytes(b"only in the google photos trash")
        with patch("gpmc.client.Client._handle_auth_data", return_value="androidId=1&Email=test@gmail.com"):
            self.client = Client(auth_data="dummy", hash_cache=self.dir / "sha1.json")
        self.client.cache_dir = self.dir
        self.client.db_path = self.dir / "storage.db"
        with Storage(self.client.db_path) as storage:
            storage.update([item("key_a", dedup_key(self.backed_up.read_bytes())), item("key_c", dedup_key(self.trashed.read_bytes()), trash=123)])

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_dry_run_skips_known_files_without_a_network_call(self):
        with patch.object(Client, "update_cache") as sync, patch.object(self.client.api, "find_remote_media_by_hash", return_value=None) as online:
            report = self.client.dry_run(self.media, recursive=True, library_cache=True)
        sync.assert_called_once()
        by_name = {Path(e["path"]).name: e for e in report["entries"]}
        self.assertEqual(by_name["a.jpg"]["media_key"], "key_a")
        self.assertFalse(by_name["b.jpg"]["uploaded"])
        self.assertFalse(by_name["c.jpg"]["uploaded"], "items in the trash are not treated as backed up")
        # Only the two files not in the cache were checked online
        self.assertEqual(online.call_count, 2)

    def test_without_library_cache_every_file_is_checked_online(self):
        with patch.object(Client, "update_cache") as sync, patch.object(self.client.api, "find_remote_media_by_hash", return_value=None) as online:
            self.client.dry_run(self.media, recursive=True)
        sync.assert_not_called()
        self.assertEqual(online.call_count, 3)

    def test_failed_sync_falls_back_to_online_checks(self):
        with patch.object(Client, "update_cache", side_effect=RuntimeError("offline")):
            self.assertEqual(self.client.load_library_index(), 0)
        self.assertIsNone(self.client._library)

    def test_uploads_are_remembered_for_later_files(self):
        self.client.load_library_index(sync=False)
        h = base64.b64encode(hashlib.sha1(b"x").digest()).decode()
        self.assertIsNone(self.client._library_media_key(h))
        self.client._remember_upload(h, "key_x")
        self.assertEqual(self.client._library_media_key(h), "key_x")


class TestHashCacheAutosave(unittest.TestCase):
    def test_new_hashes_reach_disk_without_an_explicit_save(self):
        d = Path(tempfile.mkdtemp())
        try:
            f = d / "a.jpg"
            f.write_bytes(b"data")
            cache = HashCache(d / "cache.json", autosave_interval=0.01)
            time.sleep(0.02)
            cache.put(f, hashlib.sha1(b"data").digest())
            self.assertTrue((d / "cache.json").exists())
            self.assertEqual(HashCache(d / "cache.json").get(f), hashlib.sha1(b"data").digest())
        finally:
            shutil.rmtree(d)


class TestSessionReuse(unittest.TestCase):
    def test_one_open_session_per_thread(self):
        api = Api("androidId=1&Email=test@gmail.com")
        with api._new_session() as first:
            pass
        with api._new_session() as second:
            pass
        self.assertIs(first, second)
        self.assertTrue(first.adapters, "leaving the with block must not close the session")
        other = []
        t = threading.Thread(target=lambda: other.append(api._new_session()))
        t.start()
        t.join()
        self.assertIsNot(other[0], first)


if __name__ == "__main__":
    unittest.main()
