"""Disposable exFAT disk image. No physical media is accepted by this test."""

import shutil
import subprocess
import tempfile
import uuid

from run import Path, Tests, e, original_volume

with tempfile.TemporaryDirectory() as d:
    image = d + "/test.sparseimage"
    name = "TEST" + uuid.uuid4().hex[:6].upper()
    card = Path("/Volumes") / name
    assert not card.exists()
    subprocess.run(
        [
            "hdiutil",
            "create",
            "-size",
            "96m",
            "-fs",
            "ExFAT",
            "-volname",
            name,
            "-type",
            "SPARSE",
            image,
        ],
        check=True,
    )
    subprocess.run(["hdiutil", "attach", "-nobrowse", "-noautoopen", image], check=True)
    assert (
        e.disk("info", card)["BusProtocol"] == "Disk Image"
        and e.disk("info", card)["FilesystemType"] == "exfat"
    )
    try:
        try:
            original_volume(str(card))
        except e.Problem:
            print("Excluded by production filter")
        else:
            raise AssertionError("Disk image not excluded")
        t = Tests()
        t.setUp()
        try:
            t.preexisting()
            shutil.copytree(t.vol, card, dirs_exist_ok=True, copy_function=shutil.copyfile)
            t.v.update(path=str(card), dev=card.stat().st_dev)
            d = e.scan(t.v)
            print("exFAT", [(g["kind"], [f["rel"] for f in g["files"]]) for g in d["groups"]])
            copied = t.runjob(d, "video", move=False)
            assert copied["removed"] == 0
            moved = t.runjob(copied["doc"], "video", move=True)
            assert moved["removed"] == 3 and moved["new"] == 0
            assert t.runjob(moved["doc"], "photo", move=True)["removed"] == 1
            assert (card / "notes.txt").exists()
            assert not list(card.rglob("MC-Recovery-*"))
            print("Copy and Move passed on exFAT")
            t.vol = card
            t.photo = card / "DCIM/photo.jpg"
            t.photo.write_bytes((t.jpg / "renamed.jpg").read_bytes())
            t.test_replace_during_unlink()
            print("Replacement protected on exFAT")
        finally:
            t.doCleanups()
    finally:
        subprocess.run(["hdiutil", "detach", str(card)], check=True)
