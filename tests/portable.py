"""Offline coverage for portable catalogs. Uses synthetic Lightroom tables only."""
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import catalog


class PortableCatalog(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.dest = self.root / "Packages"
        self.dest.mkdir()
        name = "Shoot #1 & café"
        self.source = self.root / name
        self.source.mkdir()
        self.file = self.source / (name + ".lrcat")
        uid, digest = "A1234567-1234-1234-1234-123456789ABC", "d" * 32
        self.uid = uid
        with sqlite3.connect(self.file) as db:
            db.execute("CREATE TABLE Adobe_images (id_local, rootFile, fileFormat)")
            db.execute("CREATE TABLE AgLibraryFile (id_local, id_global)")
            db.execute("INSERT INTO Adobe_images VALUES (7,1,'RAW')")
            db.execute("INSERT INTO AgLibraryFile VALUES (1,?)", (uid,))
        cache = self.source / (name + " Previews.lrdata")
        self.preview = cache / uid[0] / uid[:4] / (uid + "-" + digest + "_2560")
        self.preview.parent.mkdir(parents=True)
        self.preview.write_bytes(b"\xff\xd8sample")
        self.index = cache / "previews.db"
        with sqlite3.connect(self.index) as db:
            db.execute("CREATE TABLE ImageCacheEntry (imageId,uuid,digest)")
            db.execute("CREATE TABLE PyramidLevel (uuid,digest,longDimension,fileSize)")
            db.execute("INSERT INTO ImageCacheEntry VALUES (7,?,?)", (uid,digest))
            db.execute("INSERT INTO PyramidLevel VALUES (?,?,2560,8)", (uid,digest))
        self.data = self.file.with_suffix(".lrcat-data")
        self.data.mkdir()
        (self.data / "000001.sst").write_bytes(b"mask")
        self.token = catalog.inspect(self.file)[0]["token"]

    def pack(self):
        return catalog.package(self.file, self.dest, self.token)

    def test_only_catalog_assets_and_smart_previews(self):
        (self.source / "private.arw").write_bytes(b"original")
        (self.source / "unrelated.txt").write_text("ignore")
        smart = self.source / (self.file.stem + " Smart Previews.lrdata") / "A" / "A123"
        smart.mkdir(parents=True)
        (smart / (self.uid + ".dng")).write_bytes(b"proxy")
        info, _ = catalog.inspect(self.file)
        self.token = info["token"]
        self.assertEqual((info["photos"], info["smart"], info["minimum"]), (1,1,2560))
        with zipfile.ZipFile(self.pack()["path"]) as archive:
            self.assertEqual(len(archive.namelist()), 5)
            self.assertEqual(archive.read(self.preview.relative_to(self.root).as_posix()), b"\xff\xd8sample")
            self.assertEqual(archive.read(self.file.relative_to(self.root).as_posix()), self.file.read_bytes())
            self.assertNotIn(b"original", [archive.read(n) for n in archive.namelist()])

    def test_no_replace(self):
        path = Path(self.pack()["path"])
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.pack()
        self.assertEqual(before, path.read_bytes())

    def test_locked_and_uncommitted(self):
        for suffix in (".lock", "-wal", "-journal"):
            marker = Path(str(self.file) + suffix)
            marker.write_bytes(b"busy")
            with self.assertRaisesRegex(ValueError, "Close"):
                self.pack()
            marker.unlink()
        self.pack()

    def test_missing_and_partial_previews(self):
        self.preview.unlink()
        with self.assertRaisesRegex(ValueError, "Missing preview"):
            self.pack()
        self.preview.write_bytes(b"partial")
        with self.assertRaisesRegex(ValueError, "Incomplete preview"):
            self.pack()

    def test_unrelated_cache(self):
        with sqlite3.connect(self.index) as db:
            db.execute("UPDATE ImageCacheEntry SET imageId=41")
        with self.assertRaisesRegex(ValueError, "0 of 1"):
            self.pack()

    def test_changed_after_review(self):
        self.preview.write_bytes(b"\xff\xd8edited")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.pack()

    def test_linked_data_rejected(self):
        (self.data / "000002.sst").symlink_to(self.file)
        with self.assertRaisesRegex(ValueError, "links"):
            self.pack()

    def test_interrupted_publish_and_retry(self):
        with patch.object(catalog.os, "link", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.pack()
        self.assertEqual(list(self.dest.iterdir()), [])
        self.pack()

    def test_verification_failure(self):
        with patch.object(catalog.hashlib, "file_digest") as bad:
            bad.return_value.digest.return_value = b"incorrect"
            with self.assertRaisesRegex(ValueError, "verification failed"):
                self.pack()
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_previews_db_wal_rejected_during_package(self):
        orig_file_digest = catalog.hashlib.file_digest
        wal = Path(str(self.index) + "-wal")

        def create_wal_mid_verify(*args, **kwargs):
            wal.write_bytes(b"uncommitted wal data")
            return orig_file_digest(*args, **kwargs)

        with patch.object(catalog.hashlib, "file_digest", side_effect=create_wal_mid_verify):
            with self.assertRaisesRegex(ValueError, "Close"):
                self.pack()
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_empty_smart_preview_rejected(self):
        smart = self.source / (self.file.stem + " Smart Previews.lrdata") / "A" / "A123"
        smart.mkdir(parents=True)
        (smart / (self.uid + ".dng")).write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Not a standalone|Incomplete|non-empty|Export|Smart Preview"):
            catalog.inspect(self.file)

    def test_orphan_video_row_left_join_rejected(self):
        with sqlite3.connect(self.file) as db:
            db.execute("INSERT INTO Adobe_images VALUES (99, 999, 'VIDEO')")
        with self.assertRaisesRegex(ValueError, "photos only"):
            catalog.inspect(self.file)

    def test_unreadable_lrcat_data_dir_raises(self):
        sub = self.data / "private"
        sub.mkdir()
        (sub / "000002.sst").write_bytes(b"x")
        sub.chmod(0o000)
        try:
            with self.assertRaises(PermissionError):
                catalog.inspect(self.file)
        finally:
            sub.chmod(0o700)


if __name__ == "__main__":
    unittest.main()
