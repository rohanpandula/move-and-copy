import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import engine as e

tmp = tempfile.TemporaryDirectory()
root = Path(tmp.name)
Movie = root / "sample.mp4"
Photo = root / "sample.jpg"
for path, options in [
    (Movie, ["-t", "1", "-c:v", "libx264", "-metadata", "creation_time=2026-12-07T01:00:00Z"]),
    (Photo, ["-frames:v", "1"]),
]:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:size=96x96"]
        + options
        + [str(path)],
        check=True,
    )


def quiet(**kw):
    pass


e.emit = quiet
e.EXIFTOOL = e.HERE.parent / "Move & Copy.app/Contents/Resources/ExifTool/exiftool"
original_volume = e.volume
original_servercmd = e.servercmd


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vol = self.base / "card"
        self.vol.mkdir()
        self.v = dict(
            path=str(self.vol),
            name="Test",
            node="test",
            uuid="fixture",
            writable=True,
            dev=self.vol.stat().st_dev,
        )
        self.remote = self.base / "dest"
        self.vid = self.remote / "sorted/2026-12-06/video"
        self.jpg = self.remote / "sorted/2026-12-06/jpg"
        self.inc = self.remote / "incoming"
        for path in [self.vid, self.jpg, self.inc]:
            path.mkdir(parents=True)
        self.photo = self.vol / "DCIM/photo.jpg"
        self.clip = self.vol / "PRIVATE/M4ROOT/CLIP/C0144.MP4"
        self.xml = self.clip.with_name("C0144M01.XML")
        self.thumb = self.vol / "PRIVATE/M4ROOT/THMBNL/C0144T01.JPG"
        for p in [self.photo, self.clip, self.thumb]:
            p.parent.mkdir(parents=True)
        self.photo.write_bytes(Photo.read_bytes())
        self.clip.write_bytes(Movie.read_bytes())
        self.xml.write_bytes(
            b'<NonRealTimeMeta><CreationDate value="2026-12-06T17:00:00-08:00"/><Device modelName="TEST"/></NonRealTimeMeta>'
        )
        self.thumb.write_bytes(Photo.read_bytes())
        self.other = self.vol / "notes.txt"
        self.other.write_text("skip")
        self.addCleanup(patch.stopall)
        patch.object(e, "volume", lambda p: self.v.copy()).start()
        patch.object(
            e,
            "servercmd",
            lambda: [
                sys.executable,
                "-I",
                "-B",
                "-c",
                "import os,runpy;os.chdir("
                + repr(str(self.remote))
                + ");runpy.run_path("
                + repr(str(e.HERE / "library.py"))
                + ',run_name="__main__")',
                e.INBOX, e.SORTED, e.CLIPS,
            ],
        ).start()

    def runjob(self, d, mode="both", move=True, confirm=lambda: None, server=None):
        with server or e.Server() as s:
            return e.transfer(
                d, mode, move, s, self.base / ("receipt" + str(time.time_ns())), confirm, timeout=0
            )

    def preexisting(self):
        (self.jpg / "renamed.jpg").write_bytes(self.photo.read_bytes())

    def sorter(self, damage=False):
        outer = self

        class Sort(e.Server):
            def upload(self, v, f, p, tick):
                h = super().upload(v, f, p, tick)
                if p.startswith(e.INBOX + "/"):
                    dst = outer.jpg / "photo.jpg"
                    (outer.remote / p).rename(dst)
                    if damage:
                        dst.write_bytes(b"changed")
                return h

        return Sort()

    def test_server_labels(self):
        phases = []
        with patch.object(e, "HOST", "demo-nas"), patch.object(e, "PORT", ""):
            self.assertEqual(e.server_name(), "demo-nas")
        with patch.object(e, "HOST", "tester@media.example"), patch.object(e, "PORT", "2222"):
            with patch.object(e, "emit", side_effect=lambda **row: phases.append(row.get("phase"))):
                result = self.runjob(e.scan(self.v), move=False, server=self.sorter())
            with open(result["receipt"]) as receipt:
                self.assertEqual(json.loads(receipt.readline())["server"], "media.example:2222")
            for step in ("Checking videos on", "Waiting for photo sorting on", "Verifying on"):
                self.assertIn(step + " media.example:2222", phases)
            with e.Server() as server, self.assertRaisesRegex(e.Problem, r"^media\.example:2222: "):
                server.call("hash", "missing")

    def test_scan_matches_renamed_photos_and_rechecks(self):
        self.preexisting()
        doc = e.scan(self.v)
        photo = next(g for g in doc["groups"] if g["kind"] == "photo")["files"][0]
        self.assertTrue(photo["exists"])
        self.assertTrue(photo["dest"].endswith("/renamed.jpg"))
        (self.jpg / "renamed.jpg").unlink()
        with self.assertRaisesRegex(e.Problem, "no longer on the server"):
            self.runjob(doc, "photo", True)
        self.assertTrue(self.photo.exists())

    def test_offline_photos_recheck_without_metadata(self):
        with patch.object(e, "Server", side_effect=e.Problem("offline")):
            doc = e.scan(self.v)
        self.assertEqual(doc["photoError"], "offline")
        with patch.object(e, "metadata", side_effect=AssertionError("Unnecessary rescan")):
            self.assertNotIn("photoError", e.check_photos(doc))

    def test_lightroom_handoff_only_after_completion(self):
        with patch.object(e.Path, "home", return_value=self.base), patch.dict(os.environ, MC_PREPARE="1"):
            doc = e.scan(self.v)
            jobs = self.base / "Library/Application Support/Move & Copy/Lightroom/requests"
            result = self.runjob(doc, "photo", False, server=self.sorter())
            job, = jobs.glob("*.json")
            self.assertEqual(list(json.loads(job.read_text())), ["2026-12-06/jpg/photo.jpg"])
            self.assertEqual(result["photos"], ["sorted/2026-12-06/jpg/photo.jpg"])
            self.assertTrue(self.photo.exists())

    def test_lightroom_skips_only_new_photos(self):
        with patch.object(e.Path, "home", return_value=self.base), patch.dict(os.environ, MC_PREPARE="0"):
            self.runjob(e.scan(self.v), "both", False, server=self.sorter())
            state = self.base / "Library/Application Support/Move & Copy/Lightroom"
            marker, = (state / "skip").glob("*")
            self.assertEqual(marker.name, str(self.photo.stat().st_size) + "-" +
                             e.hashlib.sha256(self.photo.read_bytes()).hexdigest())
            self.assertFalse((state / "requests").exists())

    def test_pause_stops_at_boundary(self):
        meter = e.Meter(100, "Copying")
        meter.done = 25
        events = []
        with patch.object(e, "paused", True), patch.object(e, "emit", lambda **row: events.append(row)):
            with patch.object(e.time, "sleep", lambda _: e.set_pause(e.signal.SIGUSR2, None)):
                e.wait_for_resume(meter)
        self.assertEqual(events[0]["phase"], "Paused")
        self.assertEqual(events[0]["fraction"], 0.25)

    def test_ejection_refuses_non_card_and_changed_drive(self):
        with patch.object(e.sys, "argv", ["worker", "eject"]), patch.object(e.subprocess, "run") as run:
            with patch.object(e.sys.stdin, "readline",return_value=json.dumps(self.v)):
                with self.assertRaises(e.Problem):
                    e.main()
            with patch.object(e.sys.stdin, "readline",return_value=json.dumps(dict(self.v, card=True, node="disk4s1"))):
                with self.assertRaises(e.Problem):
                    e.main()
            run.assert_not_called()
            self.v.update(card=True, node="disk4s1")
            with patch.object(e.sys.stdin, "readline",return_value=json.dumps(self.v)):
                e.main()
            self.assertEqual(run.call_args[0][0], ["/usr/sbin/diskutil","eject","disk4s1"])

    def test_full_copy_move(self):
        d = e.scan(self.v)
        self.assertEqual([g["kind"] for g in d["groups"]], ["video", "photo"])
        self.assertEqual(d["groups"][0]["day"], "2026-12-06")
        self.assertEqual(len(d["groups"][0]["files"]), 3)
        self.assertEqual(self.runjob(d, move=False, server=self.sorter())["new"], 4)
        for src in [self.photo, self.clip, self.xml, self.thumb]:
            self.assertTrue(src.exists())
        for src in [self.clip, self.xml, self.thumb]:
            self.assertEqual(src.read_bytes(), (self.vid / src.name).read_bytes())
        self.assertEqual(self.runjob(e.scan(self.v))["existing"], 4)
        self.assertEqual([f for f in self.vol.rglob("*") if f.is_file()], [self.other])

    def test_photo_only(self):
        self.preexisting()
        self.assertEqual(self.runjob(e.scan(self.v), "photo")["removed"], 1)
        self.assertFalse(self.photo.exists())
        self.assertTrue(self.thumb.exists() and self.clip.exists() and self.xml.exists())

    def test_continue_after_video_copy_and_move(self):
        self.preexisting()
        doc = e.scan(self.v)
        with patch.object(e, "metadata", side_effect=AssertionError("Unexpected rescan")):
            copied = self.runjob(doc, "video", False)
            self.assertEqual(copied["new"], 3)
            continued = copied["doc"]
            self.assertTrue(all(f["exists"] for f in continued["groups"][0]["files"]))
            self.assertTrue(self.clip.exists() and self.xml.exists() and self.thumb.exists())
            moved = self.runjob(continued, "video")
            self.assertEqual((moved["existing"], moved["new"], moved["removed"]), (3, 0, 3))
            remaining = moved["doc"]
            self.assertEqual([g["kind"] for g in remaining["groups"]], ["photo"])
            self.assertTrue(self.photo.exists())
            self.assertEqual(self.runjob(remaining, "photo")["doc"]["groups"], [])

    def test_continue_after_photo_move(self):
        self.preexisting()
        remaining = self.runjob(e.scan(self.v), "photo")["doc"]
        self.assertEqual(self.runjob(remaining, "video")["removed"], 3)

    def test_added_companion_blocks_reuse(self):
        doc = self.runjob(e.scan(self.v), "video", False)["doc"]
        self.clip.with_suffix(".xmp").write_text("new companion")
        with self.assertRaisesRegex(e.Problem, "Media on this device changed"):
            self.runjob(doc, "video")
        self.assertTrue(self.clip.exists() and self.xml.exists() and self.thumb.exists())

    def test_destination_changed_since_copy(self):
        doc = self.runjob(e.scan(self.v), "video", False)["doc"]
        (self.vid / self.clip.name).write_bytes(b"changed")
        with self.assertRaisesRegex(e.Problem, "Video changed"):
            self.runjob(doc, "video")
        self.assertTrue(self.clip.exists() and self.xml.exists() and self.thumb.exists())

    def test_retry_without_inventory(self):
        with patch.object(e, "Server", side_effect=e.Problem("offline")):
            doc = e.scan(self.v)
        self.assertEqual(doc["videoError"], "offline")
        with patch.object(e, "metadata", side_effect=AssertionError("Unexpected rescan")):
            self.assertNotIn("videoError", e.check_videos(doc))
            self.assertEqual(self.runjob(doc, "video", False)["new"], 3)

    def test_backfill_old_date(self):
        other = self.remote / "sorted/2026-12-07/video"
        other.mkdir(parents=True)
        shutil.copy2(self.clip, other / self.clip.name)
        result = self.runjob(e.scan(self.v), "video")
        self.assertEqual(result["new"], 2)
        self.assertTrue(self.photo.exists())
        self.assertEqual(len(list(other.iterdir())), 3)
        self.assertEqual(len(list(self.vid.iterdir())), 0)

    def test_changed_source(self):
        d = e.scan(self.v)
        self.xml.write_text("changed")
        with self.assertRaises(e.Problem):
            self.runjob(d)
        self.assertTrue(self.clip.exists() and self.photo.exists())

    def test_collision(self):
        dst = self.vid / self.clip.name
        dst.write_bytes(b"X" * self.clip.stat().st_size)
        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v))
        self.assertEqual(dst.read_bytes()[:1], b"X")
        self.assertTrue(self.clip.exists())

    def test_corrupt_sorter(self):
        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v), server=self.sorter(True))
        self.assertTrue(self.clip.exists() and self.photo.exists())

    def test_stalled_sorter(self):
        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v))
        self.assertTrue(self.clip.exists() and self.photo.exists())

    def test_swap_at_commit(self):
        self.preexisting()

        def swap():
            (self.vid / self.clip.name).write_bytes(b"X")

        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v), confirm=swap)
        self.assertTrue(self.clip.exists() and self.photo.exists())

    def test_unplug(self):
        d = e.scan(self.v)
        with patch.object(e, "volume", return_value=dict(self.v, uuid="Other")):
            with self.assertRaises(e.Problem):
                self.runjob(d)
        self.assertTrue(self.clip.exists())

    def test_cancel(self):
        def reject():
            raise e.Problem("cancel")

        self.preexisting()
        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v), confirm=reject)
        self.assertTrue(self.clip.exists() and self.photo.exists())

    def test_symlink(self):
        (self.vol / "bad.jpg").symlink_to(self.photo)
        self.assertEqual(len(e.scan(self.v)["groups"]), 2)
        self.vid.rmdir()
        self.vid.symlink_to(self.vol)
        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v))
        self.assertTrue(self.clip.exists())

    def test_bad_xml(self):
        self.xml.write_text("BAD")
        d = e.scan(self.v)
        self.assertEqual(len(d["held"]), 1)
        self.assertEqual(len(d["groups"]), 1)

    def test_remove_after_name_swap(self):
        self.preexisting()

        def swap():
            self.clip.rename(self.vol / "saved")
            self.clip.symlink_to(self.other)

        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v), confirm=swap)
        self.assertTrue(self.other.exists() and (self.vol / "saved").exists())

    def test_raw_noclobber(self):
        dest = self.vid / self.clip.name
        dest.write_bytes(b"original")
        f = e.inventory(self.v)["groups"][0]["files"][0]
        with e.Server() as s:
            with self.assertRaises(e.Problem):
                s.upload(self.v, f, str(dest.relative_to(self.remote)), lambda n: None)
        self.assertEqual(dest.read_bytes(), b"original")

    def test_interruption(self):
        with e.Server() as s:
            self.assertEqual(s.call("store", "incoming/a.jpg", 999, 0), "ready")
            s.process.stdin.write(b"incomplete")
        self.assertFalse(list(self.inc.iterdir()))

    def test_ssh_dropped(self):
        self.preexisting()
        s = e.Server()

        def disconnect():
            s.process.kill()
            s.process.wait()

        with self.assertRaises(Exception):
            self.runjob(e.scan(self.v), server=s, confirm=disconnect)
        self.assertTrue(self.clip.exists() and self.photo.exists())

    def test_timezone(self):
        self.assertEqual(
            e.date_for(
                {"QuickTime:CreateDate": "2026:12:07 01:00:00", "QuickTime:TimeZone": "-08:00"}, "video"
            ),
            "2026-12-06",
        )

    def test_invalid_sidecar(self):
        self.xml.write_bytes(b"")
        d = e.scan(self.v)
        self.assertEqual([g["kind"] for g in d["groups"]], ["photo"])

    def test_ambiguous(self):
        self.clip.with_suffix(".WAV").write_bytes(b"keep")
        d = e.scan(self.v)
        self.assertEqual([g["kind"] for g in d["groups"]], ["photo"])

    def test_readonly(self):
        self.v["writable"] = False
        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v), "video")
        self.assertEqual(self.runjob(e.scan(self.v), "video", False)["new"], 3)
        self.assertTrue(self.clip.exists())

    def test_server_config(self):
        with patch.object(e, "HOST", "camera-nas"), patch.object(e, "REMOTE", "/data/FTPDropbox"):
            self.assertEqual(original_servercmd()[-2], "camera-nas")
            with patch.object(e, "HOST", "-V"):
                self.assertRaises(e.Problem, original_servercmd)
            for folder in ["", "relative", "/data/../FTPDropbox", "/"]:
                with patch.object(e, "REMOTE", folder):
                    self.assertRaises(e.Problem, original_servercmd)

    def test_custom_destinations(self):
        with (patch.object(e, "INBOX", "New photos"), patch.object(e, "SORTED", "My library"),
              patch.object(e, "CLIPS", "Camera's [clips]"), patch.object(e, "PORT", "3022"),
              patch.object(e, "HOST", "my-server"), patch.object(e, "REMOTE", "/srv/My library")):
            cmd = original_servercmd()
            self.assertEqual(cmd[-4:-1], ["-p", "3022", "my-server"])
            self.assertEqual(shlex.split(cmd[-1])[-3:], [e.INBOX, e.SORTED, e.CLIPS])
            self.inc.rename(self.remote / e.INBOX)
            (self.remote / "sorted").rename(self.remote / e.SORTED)
            self.jpg = self.remote / e.SORTED / "2026-12-06/jpg"
            self.vid = self.jpg.parent / e.CLIPS
            with e.Server() as server:
                self.assertTrue(server.call("ping"))
            copied = self.runjob(e.scan(self.v), move=False, server=self.sorter())
            self.assertEqual(copied["new"], 4)
            self.assertEqual((self.jpg / self.photo.name).read_bytes(), self.photo.read_bytes())
            for item in (self.clip, self.xml, self.thumb):
                self.assertEqual((self.vid / item.name).read_bytes(), item.read_bytes())
            moved = self.runjob(e.scan(self.v))
            self.assertEqual((moved["removed"], moved["new"]), (4, 0))

    def test_old_thumbnails_are_not_photos(self):
        (self.vid / "thumbnail.jpg").write_bytes(self.photo.read_bytes())
        with patch.object(e, "CLIPS", "movies"):
            result = self.runjob(e.scan(self.v), mode="photo", server=self.sorter())
            self.assertEqual(result["new"], 1)
            self.assertTrue((self.jpg / "photo.jpg").exists())

    def test_settings_validation(self):
        with patch.object(e, "HOST", "nas"), patch.object(e, "REMOTE", "/srv/pictures"):
            for key, value in [("INBOX", "../other"), ("INBOX", "Sorted"), ("CLIPS", "raw"),
                               ("CLIPS", "bad/name"), ("SORTED", ".hidden"), ("PORT", "65536"),
                               ("PORT", "-v"), ("PORT", "0")]:
                with patch.object(e, key, value):
                    self.assertRaises(e.Problem, original_servercmd)

    def test_camera_scope(self):
        extra = self.vol / "outside.jpg"
        extra.write_bytes(Photo.read_bytes())
        self.assertEqual(len(e.scan(self.v)["groups"]), 3)
        with patch.object(e, "CAMERA_ONLY", True):
            self.preexisting()
            doc = e.scan(self.v)
            self.assertEqual(len(doc["groups"]), 2)
            self.assertEqual(self.runjob(doc)["removed"], 4)
            self.assertTrue(extra.exists())

    def test_drive_id(self):
        def fake(verb, node, *args):
            if verb == "list":
                self.assertEqual((node, *args), ("external", "physical"))
                return {"AllDisksAndPartitions": [{"DeviceIdentifier": "disk100", "Partitions": [
                    {"DeviceIdentifier": "disk100s1", "DiskUUID": "BLOCKED-DRIVE"}]}]}
            self.assertNotEqual(node, "disk100")
            return {
                "Internal": False,
                "BusProtocol": "USB",
                "MountPoint": str(node),
                "VolumeUUID": "unrelated",
                "DeviceIdentifier": "disk100s1",
                "VirtualOrPhysical": "Physical",
                "ParentWholeDisk": "disk100",
            }

        with (
            patch.object(e, "EXCLUDED", {"BLOCKED-DRIVE"}),
            patch.object(e, "disk", side_effect=fake),
            patch.object(e.os.path, "ismount", return_value=True),
        ):
            with self.assertRaisesRegex(e.Problem, "Excluded drive"):
                original_volume("/Volumes/different-name")
            info = original_volume("/Volumes/different-name", inspect=True)
            self.assertIn("BLOCKED-DRIVE", info["related"])

    def test_missing_external_device(self):
        def fake(verb, *args):
            if verb == "list":
                return {"AllDisksAndPartitions": []}
            return {"Internal": False, "BusProtocol": "USB", "MountPoint": str(args[0]),
                    "DeviceIdentifier": "disk10s1", "ParentWholeDisk": "disk10"}
        with patch.object(e, "disk", side_effect=fake), patch.object(e.os.path, "ismount", return_value=True):
            for inspect in (True, False):
                with self.assertRaisesRegex(e.Problem, "Not external storage"):
                    original_volume("/Volumes/test", inspect=inspect)

    def test_hardlink(self):
        os.link(self.photo, self.vol / "second.jpg")
        d = e.inventory(self.v)
        self.assertEqual([g["kind"] for g in d["groups"]], ["video"])

    def test_wrong_digest(self):
        with e.Server() as s:
            self.assertEqual(s.call("store", "incoming/wrong.jpg", 1, 1), "ready")
            s.process.stdin.write(b"a" + b"0" * 64 + b"\n")
            s.process.stdin.flush()
            with self.assertRaises(e.Problem):
                s.reply()
        self.assertFalse(list(self.inc.iterdir()))

    def test_metadata_collision(self):
        self.preexisting()
        old = self.vid / self.xml.name
        old.write_bytes(b"preserve")
        with self.assertRaises(e.Problem):
            self.runjob(e.scan(self.v))
        self.assertEqual(old.read_bytes(), b"preserve")
        self.assertTrue(self.clip.exists() and self.photo.exists())

    def test_replace_during_unlink(self):
        self.preexisting()
        original = os.rename

        def swap(a, b, *args, **kwargs):
            fd = kwargs.get("src_dir_fd")
            original(a, "held.jpg", src_dir_fd=fd, dst_dir_fd=fd)
            with os.fdopen(
                os.open(a, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd), "wb"
            ) as dest:
                dest.write(b"replacement")
            return original(a, b, *args, **kwargs)

        d = e.scan(self.v)
        with patch.object(os, "rename", side_effect=swap):
            with self.assertRaisesRegex(e.Problem, "preserved on the device"):
                self.runjob(d, "photo")
        self.assertEqual(next(self.vol.glob("DCIM/MC-Recovery-*/*")).read_bytes(), b"replacement")
        self.assertEqual((self.vol / "DCIM/held.jpg").read_bytes(), Photo.read_bytes())

    def test_protected_clip(self):
        import stat

        os.chflags(self.clip, stat.UF_IMMUTABLE)
        try:
            d = e.scan(self.v)
            with self.assertRaisesRegex(e.Problem, "Protected file"):
                self.runjob(d, "video")
            self.assertTrue(self.xml.exists() and self.thumb.exists() and self.clip.exists())
            self.assertEqual(self.runjob(d, "video", move=False)["new"], 3)
        finally:
            os.chflags(self.clip, 0)

    def test_unwritable_folder(self):
        self.thumb.parent.chmod(0o555)
        try:
            with self.assertRaisesRegex(e.Problem, "Protected file"):
                self.runjob(e.scan(self.v), "video")
            self.assertTrue(self.thumb.exists() and self.xml.exists() and self.clip.exists())
        finally:
            self.thumb.parent.chmod(0o755)

    def test_duplicate_photo_names(self):
        other = self.vol / "extra" / self.photo.name
        other.parent.mkdir()
        shutil.copyfile(self.photo, other)
        with self.assertRaisesRegex(e.Problem, "Another file"):
            self.runjob(e.scan(self.v), "photo")
        self.assertTrue(self.photo.exists() and other.exists())
        self.assertFalse(list(self.inc.iterdir()))

    def test_final_sync(self):
        import stat

        import library

        self.preexisting()
        recorded = []
        real = os.fsync

        def spy(fd):
            recorded.append(os.fstat(fd).st_mode)
            real(fd)

        from contextlib import chdir

        with (
            chdir(self.remote),
            patch.object(library.sys, "platform", "linux"),
            patch.object(library.os, "fsync", side_effect=spy),
        ):
            library.check("sorted/2026-12-06/jpg/renamed.jpg")
        self.assertTrue(any(stat.S_ISREG(m) for m in recorded))
        self.assertTrue(any(stat.S_ISDIR(m) for m in recorded))

    def test_read_only_hash_skips_fsync(self):
        import library

        self.preexisting()
        recorded = []
        from contextlib import chdir

        with (
            chdir(self.remote),
            patch.object(library.sys, "platform", "linux"),
            patch.object(library.os, "fsync", side_effect=lambda fd: recorded.append(fd)),
        ):
            library.check("sorted/2026-12-06/jpg/renamed.jpg", read=True, sync=False)
        self.assertEqual(recorded, [])

    def test_scan_uses_single_server_session(self):
        real_server = e.Server
        count = 0

        def counting_server():
            nonlocal count
            count += 1
            return real_server()

        with patch.object(e, "Server", side_effect=counting_server):
            doc = e.scan(self.v)
        self.assertEqual(count, 1)
        self.assertEqual(len(doc["groups"]), 2)

    def test_size_collision_quick_filter(self):
        orig = self.photo.read_bytes()
        # Create several same-size non-matching JPEGs in sorted/2026-12-06/jpg
        for i in range(4):
            decoy = bytearray(orig)
            decoy[len(decoy) // 2] ^= (i + 1)
            (self.jpg / f"decoy_{i}.jpg").write_bytes(bytes(decoy))

        calls = []
        real_server = e.Server

        class SpyServer(real_server):
            def call(self, *args):
                calls.append(args)
                return super().call(*args)

        with patch.object(e, "Server", SpyServer):
            doc = e.scan(self.v)
        photo = next(g for g in doc["groups"] if g["kind"] == "photo")["files"][0]
        self.assertFalse(photo["exists"])
        quick_calls = [c for c in calls if c[0] == "quick_many"]
        hash_calls = [c for c in calls if c[0] == "hash_many"]
        self.assertTrue(quick_calls)
        self.assertEqual(hash_calls, [])

    def test_index_since_skips_unchanged_dirs(self):
        import library
        from contextlib import chdir

        self.preexisting()
        sz = self.photo.stat().st_size
        # Hot directory (<2s old) is always rescanned to prevent same-tick misses.
        with chdir(self.remote):
            hot_first = library.index_since([sz])
            self.assertIn("sorted/2026-12-06/jpg/renamed.jpg", hot_first["matches"][str(sz)])
            hot_second = library.index_since([sz], hot_first["mtimes"])
            self.assertIn("sorted/2026-12-06/jpg/renamed.jpg", hot_second["matches"][str(sz)])
            # Backdate directory mtime >2s to test cold-directory caching & invalidation.
            old = time.time() - 10
            os.utime(self.jpg, (old, old))
            cold_first = library.index_since([sz])
            self.assertIn("sorted/2026-12-06/jpg/renamed.jpg", cold_first["matches"][str(sz)])
            cold_second = library.index_since([sz], cold_first["mtimes"])
            self.assertEqual(cold_second["matches"], {})
            added = self.jpg / "added.jpg"
            added.write_bytes(self.photo.read_bytes())
            cold_third = library.index_since([sz], cold_second["mtimes"])
            self.assertIn("sorted/2026-12-06/jpg/added.jpg", cold_third["matches"][str(sz)])

    def test_pause_sequential_upload(self):
        # Verify pause triggers between files on a 3-file (<4) sequential copy.
        doc = e.scan(self.v)
        pauses = []
        orig_wait = e.wait_for_resume

        def spy_wait(meter, *args, **kwargs):
            pauses.append(meter.file_index)
            orig_wait(meter, *args, **kwargs)

        with patch.object(e, "wait_for_resume", side_effect=spy_wait):
            copied = self.runjob(doc, "video", move=False)
        self.assertEqual(copied["new"], 3)
        self.assertEqual(pauses, [1, 2, 3])

    def test_case_mismatch_companion(self):
        # Lowercase companion on server must not crash video planning or break photo checks.
        self.preexisting()
        (self.vid / "c0144m01.xml").write_bytes(self.xml.read_bytes())
        doc = e.scan(self.v)
        self.assertNotIn("videoError", doc)
        self.assertNotIn("photoError", doc)
        photo = next(g for g in doc["groups"] if g["kind"] == "photo")["files"][0]
        self.assertTrue(photo["exists"])

    def test_quarantine_fast_fail(self):
        quarantine = self.remote / "quarantine"
        quarantine.mkdir()
        outer = self

        class QuarantineSorter(e.Server):
            def upload(self, v, f, p, tick):
                h = super().upload(v, f, p, tick)
                if p.startswith(e.INBOX + "/"):
                    (outer.remote / p).rename(quarantine / Path(p).name)
                return h

        doc = e.scan(self.v)
        t0 = time.monotonic()
        with self.assertRaisesRegex(e.Problem, "quarantine"):
            with QuarantineSorter() as s:
                e.transfer(doc, "photo", False, s, self.base / "q_receipt", lambda: None, timeout=60)
        self.assertLess(time.monotonic() - t0, 5.0)

    def test_space_rpc(self):
        with e.Server() as s:
            sp = s.call("space")
        self.assertGreater(sp["free"], 0)
        self.assertGreaterEqual(sp["total"], sp["free"])

    def test_parallel_upload_batch(self):
        # Create 5 distinct clips (videos bypass photo sorter) so len(copies) >= 4 on real Server
        for i in range(5):
            clip = self.vol / f"PRIVATE/M4ROOT/CLIP/C020{i}.MP4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    f"color=blue:size=96x96:d=1",
                    "-vf",
                    f"drawbox=x={i * 4}:y=0:w=10:h=10:color=red:t=fill",
                    "-c:v",
                    "libx264",
                    "-metadata",
                    "creation_time=2026-12-07T01:00:00Z",
                    str(clip),
                ],
                check=True,
            )
        doc = e.scan(self.v)
        copied = self.runjob(doc, "video", move=False)
        self.assertEqual(copied["new"], 8)  # 5 new clips + original clip + xml + thumb
        self.assertEqual(copied["removed"], 0)
        with open(copied["receipt"]) as r:
            lines = [json.loads(line) for line in r]
        self.assertTrue(lines[-1]["complete"])
        self.assertEqual(sum(1 for l in lines if "uploaded" in l), 8)
        moved = self.runjob(copied["doc"], "video", move=True)
        self.assertEqual(moved["removed"], 8)
        self.assertEqual(moved["new"], 0)
        self.assertFalse(list(self.vol.rglob("MC-Recovery-*")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
