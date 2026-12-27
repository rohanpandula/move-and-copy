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

    def test_fast_photo_meta_tiff_and_jpeg(self):
        import struct

        # Build a minimal valid little-endian TIFF/ARW with IFD0 (Model + ExifIFD) & ExifIFD (DateTimeOriginal).
        model_b = b"ILCE-7CR\x00"
        date_b = b"2026:12:24 10:20:30\x00"
        # Header (8) + IFD0 (2 + 2*12 + 4 = 30) -> ExifIFD at 38 (2 + 1*12 + 4 = 18) -> strings at 56
        model_off = 56
        date_off = 56 + len(model_b)
        tiff = bytearray()
        tiff += struct.pack("<2sHI", b"II", 42, 8)
        tiff += struct.pack("<H", 2)
        tiff += struct.pack("<HHII", 0x0110, 2, len(model_b), model_off)
        tiff += struct.pack("<HHII", 0x8769, 4, 1, 38)
        tiff += struct.pack("<I", 0)
        tiff += struct.pack("<H", 1)
        tiff += struct.pack("<HHII", 0x9003, 2, len(date_b), date_off)
        tiff += struct.pack("<I", 0)
        tiff += model_b + date_b
        arw = self.vol / "DCIM/DSC00001.ARW"
        arw.write_bytes(bytes(tiff))
        parsed = e.fast_photo_meta(arw)
        self.assertIsNotNone(parsed)
        self.assertEqual(e.field(parsed, "Model"), "ILCE-7CR")
        self.assertEqual(e.date_for(parsed, "photo"), "2026-12-24")

        # Wrap same TIFF in JPEG APP1 Exif and verify fast_photo_meta skips ExifTool in inventory().
        app1 = b"Exif\x00\x00" + bytes(tiff)
        jpg_bytes = b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9"
        self.photo.write_bytes(jpg_bytes)
        self.clip.unlink()
        self.xml.unlink()
        self.thumb.unlink()
        with patch.object(e, "metadata", side_effect=AssertionError("ExifTool should not run")):
            doc = e.inventory(self.v)
        self.assertEqual(len(doc["groups"]), 2)
        self.assertEqual(doc["model"], "ILCE-7CR")
        self.assertTrue(all(g["day"] == "2026-12-24" for g in doc["groups"]))

    def test_persistent_sqlite_cache_across_servers(self):
        self.preexisting()
        p = "sorted/2026-12-06/jpg/renamed.jpg"
        with e.Server() as s1:
            h1, st1 = s1.call("hash", p, False)
        with e.Server() as s2:
            h2, st2 = s2.call("hash", p, False)
        self.assertEqual((h1, st1), (h2, st2))
        # Mutating the file must invalidate the SQLite cache entry.
        (self.jpg / "renamed.jpg").write_bytes(b"modified content")
        with e.Server() as s3:
            h3, _ = s3.call("hash", p, False)
        self.assertNotEqual(h1, h3)

    def test_receipt_shortcut_skips_card_read(self):
        receipt_dir = self.base / "Library/Application Support/Move & Copy/Receipts"
        receipt_dir.mkdir(parents=True, exist_ok=True)
        with patch.object(e.Path, "home", return_value=self.base):
            doc = e.scan(self.v)
            receipt_file = receipt_dir / "2026-12-25_000000_abcdef1.jsonl"
            with self.sorter() as s:
                res = e.transfer(doc, "photo", False, s, receipt_file, lambda: None, timeout=0)
            self.assertEqual(res["new"], 1)
            # Preview re-scan: receipt shortcut + Tower hash_many matches without calling readfile().
            with patch.object(e, "readfile", side_effect=AssertionError("Unnecessary full card read")):
                doc2 = e.scan(self.v)
            photo = next(g for g in doc2["groups"] if g["kind"] == "photo")["files"][0]
            self.assertTrue(photo["exists"])
            self.assertTrue(photo.get("fromReceipt"))
            self.assertTrue(photo["dest"].endswith("/photo.jpg"))
            # Copy skips full readfile() on already-existing files using the 192 KB quick check
            # and writes skipped_existing (source=quick) instead of a fake verified SHA-256.
            copy_reads = []
            real_readfile = e.readfile

            def spy_readfile(*args, **kwargs):
                copy_reads.append(args[1]["rel"])
                return real_readfile(*args, **kwargs)

            receipt_file2 = receipt_dir / "2026-12-25_000001_abcdef2.jsonl"
            with patch.object(e, "readfile", side_effect=spy_readfile), self.sorter() as s:
                e.transfer(doc2, "photo", False, s, receipt_file2, lambda: None, timeout=0)
            self.assertNotIn(photo["rel"], copy_reads)
            rows2 = [json.loads(ln) for ln in receipt_file2.read_text().splitlines()]
            skip_rows = [r for r in rows2 if r.get("skipped_existing") == photo["rel"]]
            self.assertEqual(len(skip_rows), 1)
            self.assertEqual(skip_rows[0]["source"], "quick")

            # Receipt-backed Move skips full card read when (vol, rel, size, mtime, quick) matches
            # a verified receipt AND Tower confirms the exact SHA-256 is still intact.
            move_reads = []

            def spy_move_read(*args, **kwargs):
                move_reads.append(args[1]["rel"])
                return real_readfile(*args, **kwargs)

            receipt_file3 = receipt_dir / "2026-12-25_000002_abcdef3.jsonl"
            with patch.object(e, "readfile", side_effect=spy_move_read), self.sorter() as s:
                e.transfer(doc2, "photo", True, s, receipt_file3, lambda: None, timeout=0)
            self.assertNotIn(photo["rel"], move_reads)
            rows3 = [json.loads(ln) for ln in receipt_file3.read_text().splitlines()]
            ver_rows = [r for r in rows3 if r.get("verified") == photo["rel"]]
            self.assertEqual(len(ver_rows), 1)
            self.assertEqual(ver_rows[0]["source"], "hint")
            self.assertFalse(self.photo.exists())

    def test_scan_and_copy_skip_full_video_read_while_move_verifies(self):
        # Grow the valid MP4 by embedding a valid MP4 'free' padding atom so ExifTool parses it cleanly.
        pad_len = 512 * 1024
        free_atom = pad_len.to_bytes(4, "big") + b"free" + (b"\x00" * (pad_len - 8))
        self.clip.write_bytes(self.clip.read_bytes() + free_atom)
        self.vid.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.clip, self.vid / self.clip.name)
        shutil.copy2(self.xml, self.vid / self.xml.name)
        shutil.copy2(self.thumb, self.vid / self.thumb.name)

        real_readfile = e.readfile
        scan_reads = []

        def spy_scan(*args, **kwargs):
            scan_reads.append(args[1]["rel"])
            return real_readfile(*args, **kwargs)

        with patch.object(e, "readfile", side_effect=spy_scan):
            doc = e.scan(self.v)
        self.assertNotIn(str(self.clip.relative_to(self.vol)), scan_reads)
        vid_entry = next(g for g in doc["groups"] if g["kind"] == "video")["files"][0]
        self.assertTrue(vid_entry["exists"])

        copy_reads = []

        def spy_copy(*args, **kwargs):
            copy_reads.append(args[1]["rel"])
            return real_readfile(*args, **kwargs)

        with patch.object(e, "readfile", side_effect=spy_copy), self.sorter() as s:
            r_copy = self.base / "copy_vid_receipt.jsonl"
            e.transfer(doc, "video", False, s, r_copy, lambda: None, timeout=0)
        self.assertNotIn(str(self.clip.relative_to(self.vol)), copy_reads)
        self.assertTrue(self.clip.exists())
        skip_rows = [json.loads(ln) for ln in r_copy.read_text().splitlines() if "skipped_existing" in ln]
        self.assertTrue(any(r["skipped_existing"] == str(self.clip.relative_to(self.vol)) for r in skip_rows))

        move_reads = []

        def spy_move(*args, **kwargs):
            move_reads.append(args[1]["rel"])
            return real_readfile(*args, **kwargs)

        with patch.object(e, "readfile", side_effect=spy_move), self.sorter() as s:
            r_move = self.base / "move_vid_receipt.jsonl"
            e.transfer(doc, "video", True, s, r_move, lambda: None, timeout=0)
        self.assertIn(str(self.clip.relative_to(self.vol)), move_reads)
        self.assertFalse(self.clip.exists())

    def test_tiered_cold_index_dedupe_and_verify(self):
        cold = self.base / "cold"
        cold_photo_dir = cold / "sorted/2026-12-01/jpg"
        cold_vid_dir = cold / "sorted/2026-12-01/video"
        cold_photo_dir.mkdir(parents=True)
        cold_vid_dir.mkdir(parents=True)
        shutil.copy2(self.photo, cold_photo_dir / self.photo.name)
        shutil.copy2(self.clip, cold_vid_dir / self.clip.name)
        shutil.copy2(self.xml, cold_vid_dir / self.xml.name)
        shutil.copy2(self.thumb, cold_vid_dir / self.thumb.name)

        panel_dir = self.remote / ".panel"
        panel_dir.mkdir(exist_ok=True)
        cold_idx = {}
        for f in (
            cold_photo_dir / self.photo.name,
            cold_vid_dir / self.clip.name,
            cold_vid_dir / self.xml.name,
            cold_vid_dir / self.thumb.name,
        ):
            st = f.stat()
            rel = str(f.relative_to(cold / "sorted"))
            cold_idx[rel] = [st.st_size, st.st_mtime_ns, st.st_ctime_ns]
        (panel_dir / "cold-index.json").write_text(json.dumps(cold_idx))

        with patch.dict(os.environ, {"MC_COLD_ROOT": str(cold)}):
            doc = e.scan(self.v)
            photo_f = next(g for g in doc["groups"] if g["kind"] == "photo")["files"][0]
            vid_f = next(g for g in doc["groups"] if g["kind"] == "video")["files"][0]
            self.assertTrue(photo_f["exists"])
            self.assertEqual(photo_f["dest"], "sorted/2026-12-01/jpg/" + self.photo.name)
            self.assertTrue(vid_f["exists"])
            self.assertEqual(vid_f["dest"], "sorted/2026-12-01/video/" + self.clip.name)
            # Full Move verifies cold-array files via SHA-256 and removes card originals.
            res = self.runjob(doc, "both", True)
            self.assertEqual(res["existing"], 4)
            self.assertEqual(res["new"], 0)
            self.assertEqual(res["removed"], 4)

    def test_quick_accumulator_parity(self):
        import hashlib, random

        rng = random.Random(42)
        sizes = [0, 1, 65535, 65536, 65537, 196607, 196608, 196609, 300000]
        splits = [1, 7, 4096, 65536, 100000]
        for sz in sizes:
            data = rng.randbytes(sz)
            ref = hashlib.sha256(str(sz).encode("ascii") + b":")
            if sz <= e.QUICK_CHUNK * 3:
                ref.update(data)
            else:
                for off in (0, (sz - e.QUICK_CHUNK) // 2, sz - e.QUICK_CHUNK):
                    ref.update(data[off : off + e.QUICK_CHUNK])
            expected = ref.hexdigest()
            for step in splits:
                acc = e._QuickAccumulator(sz)
                for i in range(0, sz, step):
                    acc.update(data[i : i + step])
                self.assertEqual(acc.hexdigest(), expected, f"sz={sz} step={step}")
        # Incomplete feed must return empty digest.
        acc = e._QuickAccumulator(100)
        acc.update(b"x" * 50)
        self.assertEqual(acc.hexdigest(), "")

    def test_sqlite_cache_lock_safety_and_hex_validation(self):
        import sqlite3

        self.preexisting()
        p = "sorted/2026-12-06/jpg/renamed.jpg"
        with e.Server() as s1:
            h1, st1 = s1.call("hash", p, False)
        self.assertEqual(len(h1), 64)
        # Verify OperationalError does NOT call _unlink_db_files and invalid hex is rejected.
        lib_ns = {}
        exec(Path(e.HERE / "library.py").read_text(), lib_ns)
        uid = os.getuid()
        lib_ns["_DB"] = None
        lib_ns["_DB_FAILED"] = False
        unlinked = []
        orig_connect = sqlite3.connect

        def locked_connect(*args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

        with (
            patch.dict(lib_ns, {"_unlink_db_files": lambda path: unlinked.append(path)}),
            patch.object(sqlite3, "connect", side_effect=locked_connect),
        ):
            self.assertIsNone(lib_ns["_get_db"]())
        self.assertEqual(unlinked, [])
        self.assertFalse(lib_ns["_valid_hex64"]("not-a-hex-digest"))
        self.assertTrue(lib_ns["_valid_hex64"]("a" * 64))
        self.assertIs(sqlite3.connect, orig_connect)

    def test_move_without_recheck(self):
        self.preexisting()
        phases = []
        with (
            patch.dict(os.environ, MC_RECHECK_MOVE="0"),
            patch.object(e, "emit", side_effect=lambda **row: phases.append(row.get("phase"))),
        ):
            res = self.runjob(e.scan(self.v), "photo", move=True)
        self.assertEqual(res["removed"], 1)
        self.assertFalse(self.photo.exists())
        self.assertNotIn("Rechecking originals", phases)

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

    def test_usb_storage_tree_groups_camera_luns_not_hub(self):
        tree = [
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x054C,
                "idProduct": 0x0FC9,
                "USB Vendor Name": "Sony",
                "USB Product Name": "ILCE-7RM6",
                "USB Serial Number": "CFB7A014BBA5",
                "locationID": 17825792,
                "IORegistryEntryChildren": [
                    {
                        "IOObjectClass": "IOUSBHostInterface",
                        "bInterfaceClass": 8,
                        "idVendor": 0x054C,
                        "idProduct": 0x0FC9,
                        "USB Serial Number": None,
                        "locationID": 17825792,
                        "IORegistryEntryChildren": [
                            {
                                "IOObjectClass": "IOUSBMassStorageDriverNub",
                                "idVendor": 0x054C,
                                "idProduct": 0x0FC9,
                                "USB Serial Number": None,
                                "locationID": None,
                                "IORegistryEntryChildren": [
                                    {
                                        "Protocol Characteristics": {"SCSI Logical Unit Number": 0},
                                        "Device Characteristics": {"Product Name": "DSC"},
                                        "IORegistryEntryChildren": [
                                            {"BSD Name": "disk8", "IORegistryEntryChildren": [{"BSD Name": "disk8s1"}]}
                                        ],
                                    },
                                    {
                                        "Protocol Characteristics": {"SCSI Logical Unit Number": 1},
                                        "Device Characteristics": {"Product Name": "DSC"},
                                        "IORegistryEntryChildren": [
                                            {"BSD Name": "disk9", "IORegistryEntryChildren": [{"BSD Name": "disk9s1"}]}
                                        ],
                                    },
                                    {
                                        "Protocol Characteristics": {"SCSI Logical Unit Number": 2},
                                        "Device Characteristics": {"Product Name": "DSC"},
                                        "IORegistryEntryChildren": [
                                            {"BSD Name": "disk10", "IORegistryEntryChildren": [{"BSD Name": "disk10s1"}]}
                                        ],
                                    },
                                ],
                            }
                        ],
                    }
                ],
            },
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x05AC,
                "idProduct": 0x8010,
                "USB Vendor Name": "Apple",
                "USB Product Name": "USB3.1 Hub",
                "USB Serial Number": "0000000000000000",
                "locationID": 35651584,
                "IORegistryEntryChildren": [
                    {
                        "IOObjectClass": "IOUSBHostDevice",
                        "idVendor": 0x152D,
                        "idProduct": 0x0583,
                        "USB Vendor Name": "SSK",
                        "USB Product Name": "Portable SSD",
                        "USB Serial Number": "SSK12345",
                        "locationID": 35655680,
                        "IORegistryEntryChildren": [
                            {
                                "Protocol Characteristics": {"SCSI Logical Unit Number": 0},
                                "Device Characteristics": {"Product Name": "Portable SSD"},
                                "IORegistryEntryChildren": [
                                    {"BSD Name": "disk6", "IORegistryEntryChildren": [{"BSD Name": "disk6s1"}]}
                                ],
                            }
                        ],
                    }
                ],
            },
        ]
        m = e._parse_usb_storage_tree(tree)
        cam_id = "usb:054c:0fc9:CFB7A014BBA5:17825792"
        for disk_name, lun in (("disk8", 0), ("disk8s1", 0), ("disk9", 1), ("disk9s1", 1), ("disk10", 2), ("disk10s1", 2)):
            self.assertEqual(m[disk_name]["usb_id"], cam_id)
            self.assertEqual(m[disk_name]["product"], "ILCE-7RM6")
            self.assertEqual(m[disk_name]["lun"], lun)
            self.assertTrue(m[disk_name]["is_camera_usb"])
            self.assertEqual(m[disk_name]["whole_disks"], ["disk10", "disk8", "disk9"])
        # SSD behind Apple USB3.1 Hub must bind to SSK SSD, NOT the hub.
        self.assertEqual(m["disk6"]["usb_id"], "usb:152d:0583:SSK12345:35655680")
        self.assertEqual(m["disk6s1"]["product"], "Portable SSD")
        self.assertFalse(m["disk6s1"]["is_camera_usb"])
        self.assertEqual(m["disk6s1"]["whole_disks"], ["disk6"])

        # Two separate physical cameras with identical serials on different USB ports must NOT merge.
        two_cams = [
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x054C, "idProduct": 0x0FC9, "USB Product Name": "ILCE-7CR",
                "USB Serial Number": "SAME_SERIAL", "locationID": 1001,
                "IORegistryEntryChildren": [{"BSD Name": "disk11", "IORegistryEntryChildren": [{"BSD Name": "disk11s1"}]}],
            },
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x054C, "idProduct": 0x0FC9, "USB Product Name": "ILCE-7CR",
                "USB Serial Number": "SAME_SERIAL", "locationID": 2002,
                "IORegistryEntryChildren": [{"BSD Name": "disk12", "IORegistryEntryChildren": [{"BSD Name": "disk12s1"}]}],
            },
        ]
        m2 = e._parse_usb_storage_tree(two_cams)
        self.assertNotEqual(m2["disk11s1"]["usb_id"], m2["disk12s1"]["usb_id"])
        self.assertEqual(m2["disk11s1"]["whole_disks"], ["disk11"])
        self.assertEqual(m2["disk12s1"]["whole_disks"], ["disk12"])

    def test_peek_camera_model_photo_and_sony_xml(self):
        import struct

        # Build a minimal JPEG with Exif IFD0 Model = "RICOH GR III" and DateTimeOriginal.
        def make_exif_jpeg(model_bytes, dt_bytes):
            tiff = bytearray(b"II*\x00" + struct.pack("<I", 8))
            # IFD0: 2 entries (Model=0x0110, ExifIFD=0x8769)
            ifd0_off = 8
            data_off = ifd0_off + 2 + 2 * 12 + 4
            exif_ifd_off = data_off + len(model_bytes)
            dt_off = exif_ifd_off + 2 + 12 + 4
            tiff += struct.pack("<H", 2)
            tiff += struct.pack("<HHII", 0x0110, 2, len(model_bytes), data_off)
            tiff += struct.pack("<HHII", 0x8769, 4, 1, exif_ifd_off)
            tiff += struct.pack("<I", 0)
            tiff += model_bytes
            tiff += struct.pack("<H", 1)
            tiff += struct.pack("<HHII", 0x9003, 2, len(dt_bytes), dt_off)
            tiff += struct.pack("<I", 0)
            tiff += dt_bytes
            payload = b"Exif\x00\x00" + bytes(tiff)
            return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload + b"\xff\xd9"

        card_jpg = self.base / "card_jpg"
        p = card_jpg / "DCIM/100MSDCF/R0001234.JPG"
        p.parent.mkdir(parents=True)
        p.write_bytes(make_exif_jpeg(b"RICOH GR III\x00", b"2026:12:25 12:00:00\x00"))
        self.assertEqual(e._peek_camera_model(card_jpg), "RICOH GR III")

        card_xml = self.base / "card_xml"
        x = card_xml / "PRIVATE/M4ROOT/CLIP/C0001M01.XML"
        x.parent.mkdir(parents=True)
        x.write_bytes(
            b'<NonRealTimeMeta><CreationDate value="2026-12-25T12:00:00-08:00"/><Device modelName="ILCE-7RM6"/></NonRealTimeMeta>'
        )
        self.assertEqual(e._peek_camera_model(card_xml), "ILCE-7RM6")

    def test_multislot_scan_copy_and_move(self):
        slot1 = self.base / "slot1"
        slot2 = self.base / "slot2"
        for s in (slot1, slot2):
            s.mkdir()
        s1_photo = slot1 / "DCIM/100MSDCF/DSC00001.JPG"
        s1_clip = slot1 / "PRIVATE/M4ROOT/CLIP/C0144.MP4"
        s1_xml = s1_clip.with_name("C0144M01.XML")
        s1_thumb = slot1 / "PRIVATE/M4ROOT/THMBNL/C0144T01.JPG"
        s2_photo = slot2 / "DCIM/102MSDCF/DSC00002.JPG"
        for p in (s1_photo, s1_clip, s1_thumb, s2_photo):
            p.parent.mkdir(parents=True, exist_ok=True)
        # Distinct content so each file produces a unique SHA-256.
        s1_photo.write_bytes(Photo.read_bytes())
        s1_clip.write_bytes(Movie.read_bytes())
        s1_xml.write_bytes(
            b'<NonRealTimeMeta><CreationDate value="2026-12-06T17:00:00-08:00"/><Device modelName="ILCE-7RM6"/></NonRealTimeMeta>'
        )
        s1_thumb.write_bytes(Photo.read_bytes())
        s2_bytes = bytearray(Photo.read_bytes())
        s2_bytes.extend(b"\x00\x00")
        s2_photo.write_bytes(bytes(s2_bytes))

        v1 = dict(
            path=str(slot1),
            card=True,
            uuid="SLOT1-UUID",
            node="disk8s1",
            dev=slot1.stat().st_dev,
            writable=True,
            name="Untitled",
            camera="ILCE-7RM6",
            usb_group="usb:054c:0fc9:TEST",
            lun=0,
            expected_slots=2,
        )
        v2 = dict(
            path=str(slot2),
            card=True,
            uuid="SLOT2-UUID",
            node="disk9s1",
            dev=slot2.stat().st_dev,
            writable=True,
            name="RICOH GR",
            camera="ILCE-7RM6",
            usb_group="usb:054c:0fc9:TEST",
            lun=1,
            expected_slots=2,
        )
        compound = dict(
            path="camera://usb:054c:0fc9:TEST",
            card=True,
            uuid="SLOT1-UUID+SLOT2-UUID",
            node="disk8s1",
            dev=0,
            writable=True,
            name="ILCE-7RM6",
            camera="ILCE-7RM6",
            usb_group="usb:054c:0fc9:TEST",
            expected_slots=2,
            slots=[v1, v2],
        )
        outer = self

        class MultiSort(e.Server):
            def upload(self, v, f, p, tick, abort=None):
                h = super().upload(v, f, p, tick, abort=abort)
                if p.startswith(e.INBOX + "/"):
                    (outer.remote / p).rename(outer.jpg / Path(p).name)
                return h

        by_path = {v1["path"]: v1, v2["path"]: v2}
        with patch.object(e, "volume", side_effect=lambda p: by_path[p].copy()):
            doc = e.scan(compound)
            self.assertEqual(doc["model"], "ILCE-7RM6")
            self.assertEqual(len(doc["groups"]), 3)  # 1 video + 2 photos across both slots
            copied = self.runjob(doc, "both", move=False, server=MultiSort())
            self.assertEqual(copied["new"], 5)  # video + xml + thumb + 2 photos
            self.assertEqual(copied["removed"], 0)
            with open(copied["receipt"]) as r:
                lines = [json.loads(line) for line in r]
            self.assertEqual(lines[0]["device"], "ILCE-7RM6")
            self.assertEqual(lines[0]["slots"], 2)
            verified_vols = {l["verified"]: l["vol"] for l in lines if "verified" in l}
            self.assertEqual(verified_vols["DCIM/100MSDCF/DSC00001.JPG"], "SLOT1-UUID")
            self.assertEqual(verified_vols["DCIM/102MSDCF/DSC00002.JPG"], "SLOT2-UUID")
            self.assertEqual(verified_vols["PRIVATE/M4ROOT/CLIP/C0144.MP4"], "SLOT1-UUID")

            moved = self.runjob(copied["doc"], "both", move=True, server=MultiSort())
            self.assertEqual(moved["removed"], 5)
            self.assertEqual(moved["new"], 0)
            self.assertFalse(s1_photo.exists())
            self.assertFalse(s1_clip.exists())
            self.assertFalse(s1_xml.exists())
            self.assertFalse(s1_thumb.exists())
            self.assertFalse(s2_photo.exists())
            self.assertFalse(list(slot1.rglob("MC-Recovery-*")))
            self.assertFalse(list(slot2.rglob("MC-Recovery-*")))

    def test_card_manifest_and_receipt_backed_move(self):
        # Copy on Mac 1 writes portable .move-copy-manifest.json on the card root.
        mac1_home = self.base / "mac1"
        mac2_home = self.base / "mac2"
        mac1_home.mkdir()
        mac2_home.mkdir()
        with patch.object(e.Path, "home", return_value=mac1_home):
            doc = e.scan(self.v)
            with self.sorter() as s:
                res = e.transfer(doc, "photo", False, s, self.base / "m1.jsonl", lambda: None, timeout=0)
            self.assertEqual(res["new"], 1)
        manifest_path = self.vol / e._CARD_MANIFEST_NAME
        self.assertTrue(manifest_path.is_file())
        data = json.loads(manifest_path.read_text(encoding="utf8"))
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["vol"], self.v["uuid"])
        self.assertIn("DCIM/photo.jpg", data["entries"])

        # Move on Mac 2 (empty local Receipts!) uses card manifest to skip full readfile().
        e._RECEIPT_CACHE.clear()
        reads = []
        real_readfile = e.readfile

        def spy_read(*args, **kwargs):
            reads.append(args[1]["rel"])
            return real_readfile(*args, **kwargs)

        with patch.object(e.Path, "home", return_value=mac2_home):
            doc2 = e.scan(self.v)
            with patch.object(e, "readfile", side_effect=spy_read), self.sorter() as s:
                rec2 = self.base / "m2.jsonl"
                res2 = e.transfer(doc2, "photo", True, s, rec2, lambda: None, timeout=0)
            self.assertEqual(res2["removed"], 1)
            self.assertNotIn("DCIM/photo.jpg", reads)
            self.assertFalse(self.photo.exists())
            rows2 = [json.loads(ln) for ln in rec2.read_text().splitlines()]
            self.assertTrue(any(r.get("verified") == "DCIM/photo.jpg" and r.get("source") == "hint" for r in rows2))

        # Move pruned the last entry and removed the empty manifest cleanly.
        self.assertFalse(manifest_path.exists())
        self.assertEqual(e._load_card_manifests([self.v]), {})

    def test_fast_video_move_skips_full_card_read_for_ftp_clip(self):
        pad_len = 512 * 1024
        free_atom = pad_len.to_bytes(4, "big") + b"free" + (b"\x00" * (pad_len - 8))
        self.clip.write_bytes(self.clip.read_bytes() + free_atom)
        self.vid.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.clip, self.vid / self.clip.name)
        shutil.copy2(self.xml, self.vid / self.xml.name)
        shutil.copy2(self.thumb, self.vid / self.thumb.name)

        empty_home = self.base / "empty_home"
        empty_home.mkdir()
        e._RECEIPT_CACHE.clear()
        reads = []
        real_readfile = e.readfile

        def spy_read(*args, **kwargs):
            reads.append(args[1]["rel"])
            return real_readfile(*args, **kwargs)

        with (
            patch.object(e.Path, "home", return_value=empty_home),
            patch.dict(os.environ, MC_FAST_VIDEO_MOVE="1"),
        ):
            doc = e.scan(self.v)
            with patch.object(e, "readfile", side_effect=spy_read), self.sorter() as s:
                rec = self.base / "fast_vid_move.jsonl"
                res = e.transfer(doc, "video", True, s, rec, lambda: None, timeout=0)
        self.assertEqual(res["removed"], 3)
        self.assertNotIn(str(self.clip.relative_to(self.vol)), reads)
        self.assertFalse(self.clip.exists())
        rows = [json.loads(ln) for ln in rec.read_text().splitlines()]
        clip_rows = [r for r in rows if r.get("verified") == str(self.clip.relative_to(self.vol))]
        self.assertEqual(len(clip_rows), 1)
        self.assertEqual(clip_rows[0]["source"], "quick-video")

    def test_lightroom_handoff_existing_photo_copy_quick_skip(self):
        # Regression: Copy (move=False) with MC_PREPARE=1 on an already-existing photo
        # (quick_skip, no local receipt) must not crash with KeyError('hash').
        self.preexisting()
        empty_home = self.base / "lr_existing_home"
        empty_home.mkdir()
        e._RECEIPT_CACHE.clear()
        with patch.object(e.Path, "home", return_value=empty_home), patch.dict(os.environ, MC_PREPARE="1"):
            doc = e.scan(self.v)
            photo = next(g for g in doc["groups"] if g["kind"] == "photo")["files"][0]
            self.assertTrue(photo["exists"])
            self.assertNotIn("hash", photo)
            res = self.runjob(doc, "photo", move=False)
            self.assertEqual(res["existing"], 1)
            jobs = empty_home / "Library/Application Support/Move & Copy/Lightroom/requests"
            job, = jobs.glob("*.json")
            payload = json.loads(job.read_text())
            self.assertIn("2026-12-06/jpg/renamed.jpg", payload)
            self.assertEqual(len(payload["2026-12-06/jpg/renamed.jpg"]), 64)

    def test_server_display_and_case_insensitive_manifest(self):
        with patch.object(e, "HOST", "root@tower"), patch.object(e, "PORT", ""):
            self.assertEqual(e.server_name(), "tower")
            self.assertEqual(e.server_display(), "Tower")
        with patch.object(e, "HOST", "root@tower"), patch.object(e, "PORT", "2222"):
            self.assertEqual(e.server_display(), "Tower:2222")
        with patch.object(e, "HOST", "demo-nas"), patch.object(e, "PORT", ""):
            self.assertEqual(e.server_display(), "demo-nas")
        # Manifest written with capitalized server still loads when HOST is lowercase.
        q = e.quickread(self.v, e.inventory(self.v)["groups"][1]["files"][0])
        sha = e.hashlib.sha256(self.photo.read_bytes()).hexdigest()
        st = self.photo.stat()
        (self.vol / e._CARD_MANIFEST_NAME).write_text(
            json.dumps(
                {
                    "version": 1,
                    "server": "Tower",
                    "library": e.REMOTE,
                    "sorted": e.SORTED,
                    "vol": self.v["uuid"],
                    "entries": {
                        "DCIM/photo.jpg": {
                            "ino": st.st_ino,
                            "size": st.st_size,
                            "mtime_ns": st.st_mtime_ns,
                            "ctime_ns": st.st_ctime_ns,
                            "quick": q,
                            "sha256": sha,
                            "dest": "sorted/2026-12-06/jpg/photo.jpg",
                        }
                    },
                }
            ),
            encoding="utf8",
        )
        with patch.object(e, "HOST", "root@tower"), patch.object(e, "PORT", ""):
            idx = e._load_card_manifests([self.v])
            self.assertEqual(
                idx.get((self.v["uuid"], "DCIM/photo.jpg", st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, q)),
                sha,
            )

    def test_pause_emits_file_counts_and_removing_emits_count(self):
        meter = e.Meter(100, "Copying")
        meter.done = 40
        meter.file_index = 2
        meter.file_count = 5
        events = []
        with patch.object(e, "paused", True), patch.object(e, "emit", lambda **row: events.append(row)):
            with patch.object(e.time, "sleep", lambda _: e.set_pause(e.signal.SIGUSR2, None)):
                e.wait_for_resume(meter)
        self.assertEqual(events[0]["phase"], "Paused")
        self.assertEqual(events[0]["fileIndex"], 2)
        self.assertEqual(events[0]["fileCount"], 5)

        # Removing verified originals must emit both removed and count, and late pause must not stall.
        self.preexisting()
        rem_events = []
        with patch.object(e, "paused", True), patch.object(e, "emit", side_effect=lambda **row: rem_events.append(row)):
            res = self.runjob(e.scan(self.v), "photo", move=True)
        self.assertEqual(res["removed"], 1)
        remove_rows = [r for r in rem_events if r.get("phase") == "Removing verified originals"]
        self.assertEqual(len(remove_rows), 1)
        self.assertEqual((remove_rows[0].get("removed"), remove_rows[0].get("count")), (1, 1))

    def test_fast_video_move_rejects_server_swap_between_quick_and_hash(self):
        pad_len = 512 * 1024
        free_atom = pad_len.to_bytes(4, "big") + b"free" + (b"\x00" * (pad_len - 8))
        self.clip.write_bytes(self.clip.read_bytes() + free_atom)
        self.vid.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.clip, self.vid / self.clip.name)
        shutil.copy2(self.xml, self.vid / self.xml.name)
        shutil.copy2(self.thumb, self.vid / self.thumb.name)

        empty_home = self.base / "swap_home"
        empty_home.mkdir()
        e._RECEIPT_CACHE.clear()
        outer = self

        class SwappingServer(e.Server):
            def call(self, *args):
                if args and args[0] == "hash_quick_many":
                    # Replace remote clip with equal-sized different content right before authoritative read.
                    dst = outer.vid / outer.clip.name
                    data = bytearray(dst.read_bytes())
                    data[0] ^= 0xFF
                    tmp = outer.vid / "swapped.tmp"
                    tmp.write_bytes(bytes(data))
                    os.replace(tmp, dst)
                return super().call(*args)

        with patch.object(e.Path, "home", return_value=empty_home), patch.dict(os.environ, MC_FAST_VIDEO_MOVE="1"):
            doc = e.scan(self.v)
            with self.assertRaisesRegex(e.Problem, "Video changed"), SwappingServer() as s:
                e.transfer(doc, "video", True, s, self.base / "swap_rec.jsonl", lambda: None, timeout=0)
        self.assertTrue(self.clip.exists())

    def test_receipt_legacy_fallback_blocked_across_different_cards(self):
        receipt_dir = self.base / "Library/Application Support/Move & Copy/Receipts"
        receipt_dir.mkdir(parents=True, exist_ok=True)
        # Card A copies a photo; Card B (different UUID, different mtime, same size & quick, different middle byte) moves.
        big_a = bytearray(self.photo.read_bytes() + b"\x00" * (300 * 1024))
        self.photo.write_bytes(bytes(big_a))
        with patch.object(e.Path, "home", return_value=self.base):
            doc_a = e.scan(self.v)
            rec_a = receipt_dir / "2026-12-26_000000_carda11.jsonl"
            with self.sorter() as s:
                e.transfer(doc_a, "photo", False, s, rec_a, lambda: None, timeout=0)
            # Card B has different UUID, different mtime, and a modified byte outside the 3 quick-hash regions.
            big_b = bytearray(big_a)
            big_b[100_000] ^= 0x55
            self.photo.write_bytes(bytes(big_b))
            st = self.photo.stat()
            os.utime(self.photo, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
            card_b = dict(self.v, uuid="CARD-B-DIFFERENT")
            e._RECEIPT_CACHE.clear()
            with patch.object(e, "volume", lambda p: card_b.copy()):
                doc_b = e.scan(card_b)
                # Move on Card B must NOT trust Card A's receipt hash; full read sees mismatch & rejects!
                with self.assertRaises(e.Problem), self.sorter() as s:
                    e.transfer(doc_b, "photo", True, s, self.base / "cardb.jsonl", lambda: None, timeout=0)
            self.assertTrue(self.photo.exists())

    def test_lightroom_handoff_does_not_contaminate_second_copy_hash(self):
        self.preexisting()
        empty_home = self.base / "lr_contam_home"
        empty_home.mkdir()
        e._RECEIPT_CACHE.clear()
        with patch.object(e.Path, "home", return_value=empty_home), patch.dict(os.environ, MC_PREPARE="1"):
            doc = e.scan(self.v)
            res1 = self.runjob(doc, "photo", move=False)
            photo_after = next(g for g in res1["doc"]["groups"] if g["kind"] == "photo")["files"][0]
            self.assertNotIn("hash", photo_after)
            res2 = self.runjob(res1["doc"], "photo", move=False)
            rows2 = [json.loads(ln) for ln in Path(res2["receipt"]).read_text().splitlines()]
            self.assertFalse(any(r.get("source") == "card-full" for r in rows2))

    def test_manifest_atomic_preserves_existing_tmp_and_respects_flags(self):
        preexisting_tmp = self.vol / (e._CARD_MANIFEST_NAME + ".tmp")
        preexisting_tmp.write_text("user-data")
        doc = e.scan(self.v)
        with self.sorter() as s:
            e.transfer(doc, "photo", False, s, self.base / "mtmp.jsonl", lambda: None, timeout=0)
        self.assertEqual(preexisting_tmp.read_text(), "user-data")
        mp = self.vol / e._CARD_MANIFEST_NAME
        self.assertTrue(mp.is_file())
        # MC_CARD_MANIFEST=0 must not prune existing manifest on Move.
        with patch.dict(os.environ, MC_CARD_MANIFEST="0"), self.sorter() as s:
            e.transfer(e.scan(self.v), "photo", True, s, self.base / "moptout.jsonl", lambda: None, timeout=0)
        self.assertTrue(mp.is_file())
        # Non-card drive (card=False) must not have a manifest written.
        mp.unlink()
        self.photo.write_bytes(Photo.read_bytes())
        ssd_v = dict(self.v, card=False)
        with patch.object(e, "volume", lambda p: ssd_v.copy()), self.sorter() as s:
            e.transfer(e.scan(ssd_v), "photo", False, s, self.base / "mssd.jsonl", lambda: None, timeout=0)
        self.assertFalse(mp.exists())

    def test_close_stage_preserves_visible_files(self):
        stage_dir = self.vol / "MC-Recovery-test"
        stage_dir.mkdir()
        (stage_dir / ".DS_Store").write_bytes(b"meta")
        (stage_dir / "._junk").write_bytes(b"meta")
        (stage_dir / ".private.ARW").write_bytes(b"secret")
        pfd = os.open(self.vol, os.O_RDONLY | os.O_DIRECTORY)
        sfd = os.open(stage_dir, os.O_RDONLY | os.O_DIRECTORY)
        real_listdir = e.os.listdir
        calls = [0]

        def racing_listdir(fd):
            calls[0] += 1
            if calls[0] == 1:
                return [".DS_Store", "._junk", ".private.ARW"]
            if calls[0] == 2:
                # Simulate a visible file arriving between first and second listdir!
                (stage_dir / "keep.jpg").write_bytes(b"precious")
            return real_listdir(fd)

        with patch.object(e.os, "listdir", side_effect=racing_listdir):
            e._close_stage(pfd, "MC-Recovery-test", sfd)
        self.assertTrue((stage_dir / "keep.jpg").exists())
        self.assertTrue((stage_dir / ".private.ARW").exists())
        self.assertFalse((stage_dir / ".DS_Store").exists())
        self.assertFalse((stage_dir / "._junk").exists())

    def test_unassigned_media_held_for_review(self):
        (self.vol / "DCIM/orphan.xmp").write_text("<x:xmpmeta/>")
        doc = e.inventory(self.v)
        self.assertTrue(any("orphan.xmp" in item for item in doc["held"]))

    def test_checkpoint_ignores_camera_model_change(self):
        v_before = dict(self.v, camera="RICOH GR III")
        v_after = dict(self.v, camera="")
        with patch.object(e, "volume", return_value=v_after):
            e.checkpoint(v_before)

    def test_sibling_eject_failure_reports_error(self):
        self.v.update(card=True, node="disk8s1", usb_group="usb:054c:0fc9:TEST:1001")
        fake_map = {"disk8s1": {"usb_id": "usb:054c:0fc9:TEST:1001", "whole_disks": ["disk8", "disk9"]}}

        def fake_run(cmd, **kw):
            if cmd[-1] == "disk9":
                return subprocess.CompletedProcess(cmd, 1)
            return subprocess.CompletedProcess(cmd, 0)

        with (
            patch.object(e.sys, "argv", ["worker", "eject"]),
            patch.object(e.sys.stdin, "readline", return_value=json.dumps(self.v)),
            patch.object(e, "_usb_storage_map", return_value=fake_map),
            patch.object(e, "_sibling_mounted_volumes", return_value=[]),
            patch.object(e.subprocess, "run", side_effect=fake_run),
        ):
            with self.assertRaisesRegex(e.Problem, "Couldn’t eject all slots"):
                e.main()

    def test_open_sorted_file_hot_to_cold_no_runtime_error(self):
        import library
        from contextlib import chdir

        cold = self.base / "cold_mig"
        cold_jpg = cold / "sorted/2026-12-06/jpg"
        cold_jpg.mkdir(parents=True)
        (cold_jpg / "renamed.jpg").write_bytes(self.photo.read_bytes())
        self.preexisting()
        with chdir(self.remote), patch.dict(os.environ, {"MC_COLD_ROOT": str(cold)}):
            with self.assertRaises(FileNotFoundError):
                with library._open_sorted_file("sorted/2026-12-06/jpg", "renamed.jpg"):
                    raise FileNotFoundError("simulated caller error")

    def test_zero_quicktime_date_falls_back_to_media_create_date(self):
        meta = {
            "QuickTime:CreateDate": "0000:00:00 00:00:00",
            "QuickTime:MediaCreateDate": "2026:12:20 01:15:00",
            "QuickTime:TimeZone": "-08:00",
        }
        self.assertEqual(e.date_for(meta, "video"), "2026-12-19")

    def test_fast_video_move_verifies_large_mismatched_sidecar(self):
        pad_len = 512 * 1024
        free_atom = pad_len.to_bytes(4, "big") + b"free" + (b"\x00" * (pad_len - 8))
        self.clip.write_bytes(self.clip.read_bytes() + free_atom)
        xmp = self.clip.with_suffix(".xmp")
        xmp_data = bytearray(b"X" * (512 * 1024))
        xmp.write_bytes(bytes(xmp_data))
        self.vid.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.clip, self.vid / self.clip.name)
        shutil.copy2(self.xml, self.vid / self.xml.name)
        shutil.copy2(self.thumb, self.vid / self.thumb.name)
        shutil.copy2(xmp, self.vid / xmp.name)
        # Flip a byte outside the 3 quick-hash regions on the camera's large XMP sidecar.
        xmp_data[100_000] ^= 0x7F
        xmp.write_bytes(bytes(xmp_data))
        empty_home = self.base / "fv_sidecar_home"
        empty_home.mkdir()
        e._RECEIPT_CACHE.clear()
        with patch.object(e.Path, "home", return_value=empty_home), patch.dict(os.environ, MC_FAST_VIDEO_MOVE="1"):
            doc = e.scan(self.v)
            with self.assertRaises(e.Problem), self.sorter() as s:
                e.transfer(doc, "video", True, s, self.base / "fv_sidecar.jsonl", lambda: None, timeout=0)
        self.assertTrue(self.clip.exists())
        self.assertTrue(xmp.exists())

    def test_fast_video_move_rejects_stale_server_quick_cache(self):
        import library

        pad_len = 512 * 1024
        free_atom = pad_len.to_bytes(4, "big") + b"free" + (b"\x00" * (pad_len - 8))
        orig_clip = self.clip.read_bytes() + free_atom
        self.clip.write_bytes(orig_clip)
        self.vid.mkdir(parents=True, exist_ok=True)
        dst = self.vid / self.clip.name
        dst.write_bytes(orig_clip)
        shutil.copy2(self.xml, self.vid / self.xml.name)
        shutil.copy2(self.thumb, self.vid / self.thumb.name)
        rel_dst = f"sorted/2026-12-06/video/{self.clip.name}"
        old_cwd = os.getcwd()
        try:
            os.chdir(self.remote)
            good_quick, good_sig = library.quick_check(rel_dst)
            # Mutate the server file's first byte and restore exact size/mtime to test uncached read path.
            mutated = bytearray(orig_clip)
            mutated[0] ^= 0xAA
            dst.write_bytes(bytes(mutated))
            # Seed cache under the NEW stat signature with the OLD good quick digest (simulating stale cache).
            new_sig = tuple(library.fingerprint(dst.stat()))
            library._QUICK_CACHE[rel_dst] = (new_sig, good_quick)
            sha, sig_out, fresh_quick = library.check_with_quick(rel_dst, sync=False, commit=False)
            self.assertNotEqual(fresh_quick, good_quick)
            self.assertEqual(sig_out, list(new_sig))
        finally:
            os.chdir(old_cwd)
            library._QUICK_CACHE.pop(rel_dst, None)

    def test_same_card_replaced_original_rejects_stale_receipt(self):
        receipt_dir = self.base / "Library/Application Support/Move & Copy/Receipts"
        receipt_dir.mkdir(parents=True, exist_ok=True)
        big_a = bytearray(self.photo.read_bytes() + b"\x00" * (300 * 1024))
        self.photo.write_bytes(bytes(big_a))
        orig_st = self.photo.stat()
        with patch.object(e.Path, "home", return_value=self.base):
            rec_a = receipt_dir / "2026-12-26_000000_samecard.jsonl"
            with self.sorter() as s:
                e.transfer(e.scan(self.v), "photo", False, s, rec_a, lambda: None, timeout=0)
            # Replace at exact same path with new inode, preserving size & mtime_ns, flipping middle byte.
            big_b = bytearray(big_a)
            big_b[100_000] ^= 0x33
            tmp = self.photo.with_name("replace.tmp")
            tmp.write_bytes(bytes(big_b))
            os.utime(tmp, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
            os.replace(tmp, self.photo)
            self.assertNotEqual(self.photo.stat().st_ino, orig_st.st_ino)
            e._RECEIPT_CACHE.clear()
            with self.assertRaises(e.Problem), self.sorter() as s:
                e.transfer(e.scan(self.v), "photo", True, s, self.base / "samecard_move.jsonl", lambda: None, timeout=0)
        self.assertTrue(self.photo.exists())

    def test_sibling_eject_usb_discovery_failure_raises(self):
        self.v.update(card=True, node="disk8s1", usb_group="usb:054c:0fc9:TEST:1001")
        with (
            patch.object(e.sys, "argv", ["worker", "eject"]),
            patch.object(e.sys.stdin, "readline", return_value=json.dumps(self.v)),
            patch.object(e, "_usb_storage_map", side_effect=RuntimeError("ioreg timeout")),
            patch.object(e.subprocess, "run", return_value=subprocess.CompletedProcess(["diskutil"], 0)),
        ):
            with self.assertRaisesRegex(e.Problem, "Couldn’t confirm all slots"):
                e.main()

    def test_sibling_eject_blocks_unreviewed_mounted_card(self):
        self.v.update(card=True, node="disk8s1", usb_group="usb:054c:0fc9:TEST:1001")
        fake_map = {"disk8s1": {"usb_id": "usb:054c:0fc9:TEST:1001", "whole_disks": ["disk8", "disk9"]}}
        with (
            patch.object(e.sys, "argv", ["worker", "eject"]),
            patch.object(e.sys.stdin, "readline", return_value=json.dumps(self.v)),
            patch.object(e, "_usb_storage_map", return_value=fake_map),
            patch.object(e, "_sibling_mounted_volumes", return_value=[("/Volumes/SLOT2", "SLOT2")]),
            patch.object(e.subprocess, "run", return_value=subprocess.CompletedProcess(["diskutil"], 0)),
        ):
            with self.assertRaisesRegex(e.Problem, "Another card on this camera"):
                e.main()

    def test_sibling_eject_unreadable_sibling_raises(self):
        self.v.update(card=True, node="disk8s1", usb_group="usb:054c:0fc9:TEST:1001")
        fake_map = {"disk8s1": {"usb_id": "usb:054c:0fc9:TEST:1001", "whole_disks": ["disk8", "disk9"]}}
        with (
            patch.object(e.sys, "argv", ["worker", "eject"]),
            patch.object(e.sys.stdin, "readline", return_value=json.dumps(self.v)),
            patch.object(e, "_usb_storage_map", return_value=fake_map),
            patch.object(e, "_sibling_mounted_volumes", return_value=None),
            patch.object(e.subprocess, "run", return_value=subprocess.CompletedProcess(["diskutil"], 0)),
        ):
            with self.assertRaisesRegex(e.Problem, "Couldn’t verify other slots"):
                e.main()

    def test_lock_falls_back_on_readonly_library_root(self):
        import errno as _errno
        import io
        import library

        real_open = library.os.open

        def ro_open(path, flags, *args, **kw):
            if path == library._LOCK_FILE:
                raise OSError(_errno.EROFS, "Read-only file system")
            return real_open(path, flags, *args, **kw)

        sent = []
        old_cwd = os.getcwd()
        try:
            os.chdir(self.remote)
            with (
                patch.object(library.os, "open", side_effect=ro_open),
                patch.object(library, "send", side_effect=sent.append),
                patch.object(library.sys, "stdin", type("S", (), {"buffer": io.BytesIO(b'["lock"]\n')})()),
            ):
                library.serve()
            self.assertEqual(sent, [True])
        finally:
            os.chdir(old_cwd)

    def test_manifest_error_after_copy_does_not_fail_transfer(self):
        # _write_manifest_atomic must swallow OSError even when opening slot root fails.
        missing = self.base / "vanished-card"
        e._write_manifest_atomic(str(missing), {"version": 1})

    def test_ssd_manifest_ignored_on_load(self):
        mp = self.vol / e._CARD_MANIFEST_NAME
        st = self.photo.stat()
        q = e.quickread(self.v, {"rel": "DCIM/photo.jpg", "sig": e.stamp(st)})
        sha = "a" * 64
        mp.write_text(
            json.dumps(
                {
                    "version": 1,
                    "server": e.server_name(),
                    "library": e.REMOTE,
                    "sorted": e.SORTED,
                    "vol": self.v["uuid"],
                    "entries": {
                        "DCIM/photo.jpg": {
                            "ino": st.st_ino,
                            "size": st.st_size,
                            "mtime_ns": st.st_mtime_ns,
                            "ctime_ns": st.st_ctime_ns,
                            "quick": q,
                            "sha256": sha,
                        }
                    },
                }
            )
        )
        ssd = dict(self.v, card=False)
        self.assertEqual(e._load_card_manifests([ssd]), {})

    def test_prune_ignores_foreign_manifest(self):
        mp = self.vol / e._CARD_MANIFEST_NAME
        payload = json.dumps({"version": 9, "server": "other", "library": "/other", "sorted": "s", "vol": self.v["uuid"], "entries": {}})
        mp.write_text(payload)
        e._prune_card_manifests(self.v, [{"rel": "DCIM/photo.jpg", "slot": 0}])
        self.assertTrue(mp.exists())
        self.assertEqual(mp.read_text(), payload)

    def test_recovery_dir_reported_in_held(self):
        rec = self.vol / "DCIM" / "MC-Recovery-deadbeef"
        rec.mkdir(parents=True)
        _, _, held = e.media_entries(self.v)
        self.assertTrue(any("MC-Recovery-deadbeef" in h for h in held))

    def test_truncated_exif_only_jpeg_held(self):
        tiny = self.vol / "DCIM" / "tiny.jpg"
        # Valid EXIF header inside tiny JPEG without image scan data or EOI marker.
        exif = b"Exif\x00\x00II*\x00\x08\x00\x00\x00\x01\x00\x04\x90\x02\x00\x14\x00\x00\x00\x1a\x00\x00\x00\x00\x00\x00\x002026:12:20 10:00:00\x00"
        seg = b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif
        tiny.write_bytes(b"\xff\xd8" + seg)
        self.assertIsNone(e.fast_photo_meta(tiny))
        doc = e.inventory(self.v)
        self.assertTrue(any("tiny.jpg" in item for item in doc["held"]))

    def test_lightroom_handoff_rejects_swapped_server_file(self):
        self.preexisting()
        empty_home = self.base / "lr_swap_home"
        empty_home.mkdir()
        e._RECEIPT_CACHE.clear()
        outer = self

        class SwappingLRServer(e.Server):
            def call(self, *args):
                if args and args[0] == "hash_many" and args[2] is False:
                    # Swap the server photo right before Lightroom handoff reads its hash.
                    dst = outer.jpg / "renamed.jpg"
                    data = bytearray(dst.read_bytes())
                    data[0] ^= 0xFF
                    tmp = outer.jpg / "lrswap.tmp"
                    tmp.write_bytes(bytes(data))
                    os.replace(tmp, dst)
                return super().call(*args)

        with patch.object(e.Path, "home", return_value=empty_home), patch.dict(os.environ, MC_PREPARE="1"):
            doc = e.scan(self.v)
            with SwappingLRServer() as s:
                res = e.transfer(doc, "photo", False, s, self.base / "lrswap.jsonl", lambda: None, timeout=0)
            self.assertTrue(res.get("lightroomError"))
            req_dir = empty_home / "Library/Application Support/Move & Copy/Lightroom/requests"
            self.assertFalse(req_dir.exists() and list(req_dir.glob("*.json")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
