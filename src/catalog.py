"""Package a closed Lightroom Classic export without visiting its original files."""

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote

CHUNK = 4 * 1024 * 1024


def check(condition, message):
    if not condition:
        raise ValueError(message)


def _walk_strict(root):
    def _raise(err):
        raise err

    for dirpath, dirnames, filenames in os.walk(root, onerror=_raise, followlinks=False):
        dp = Path(dirpath)
        for d in dirnames:
            p = dp / d
            check(not p.is_symlink(), "Use an export without links.")
            check("\\" not in d and ":" not in d, "Unexpected file name in export.")
        for n in filenames:
            p = dp / n
            check(not p.is_symlink(), "Use an export without links.")
            check("\\" not in n and ":" not in n, "Unexpected file name in export.")
            if n == ".DS_Store":
                continue
            yield p


def stamp(path):
    st = path.lstat()
    check(stat.S_ISREG(st.st_mode), "Use a local export without aliases or links.")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def query(path, sql):
    stamp(path)
    for suffix in ("-wal", "-journal"):
        side = Path(str(path) + suffix)
        check(not side.exists() or stamp(side)[2] == 0, "Close the exported catalog and try again.")
    # Immutable mode prevents SQLite from creating journals beside the user's export.
    with contextlib.closing(sqlite3.connect("file:" + quote(str(path)) + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return db.execute(sql).fetchall()


def inspect(catalog):
    parent, name = catalog.parent, catalog.stem
    check(catalog.is_absolute() and catalog.suffix == ".lrcat" and name and
          not name.startswith(".") and not set(name).intersection("\\:"),
          "Choose the .lrcat file from a Lightroom Classic export.")
    check(not parent.is_symlink(), "Choose the export folder itself.")
    check(not catalog.with_suffix(".lrcat.lock").exists(), "Close this catalog in Lightroom first.")
    cache = parent / (name + " Previews.lrdata")
    data = catalog.with_suffix(".lrcat-data")
    smart = parent / (name + " Smart Previews.lrdata")
    check(cache.is_dir() and not cache.is_symlink() and (cache / "previews.db").is_file(),
          "Export again with Include available previews turned on.")
    index = cache / "previews.db"
    files = {catalog: stamp(catalog), index: stamp(index)}
    rows = query(catalog, """SELECT i.id_local, f.id_global, i.fileFormat
        FROM Adobe_images i LEFT JOIN AgLibraryFile f ON i.rootFile = f.id_local""")
    check(rows and all(uid is not None and fmt != "VIDEO" for _, uid, fmt in rows), "Export a selection of photos only.")
    photos = {i: uid for i, uid, _ in rows}
    check(all(isinstance(u, str) and re.fullmatch(r"[0-9A-Fa-f-]{36}", u) for u in photos.values()),
          "Unexpected photo identifiers. Use a fresh Lightroom export.")
    levels = query(index, """SELECT imageId, uuid, digest, longDimension, fileSize
        FROM ImageCacheEntry JOIN PyramidLevel USING(uuid,digest)""")
    sizes = {}
    for image, uid, digest, size, length in levels:
        if image not in photos or photos[image] != uid:
            continue
        check(re.fullmatch(r"[0-9a-fA-F]{32}", digest) and int(size) > 0,
              "Unrecognized preview format. Try a fresh export.")
        folder = cache / uid[0] / uid[:4]
        check(not folder.parent.is_symlink() and not folder.is_symlink(), "Preview folder is a link.")
        path = folder / f"{uid}-{digest}_{int(size)}"
        check(path.exists(), "Missing preview. Build Standard previews and export again.")
        files[path] = stamp(path)
        check(files[path][2] == length and length > 0, "Incomplete preview. Wait for export to finish.")
        sizes[image] = max(sizes.get(image, 0), int(size))
    check(len(sizes) == len(photos),
          f"Previews found for {len(sizes)} of {len(photos)} photos. Build Standard previews and export again.")
    # Only include catalog data and Smart Previews under their specific sibling
    # packages. Never recurse through the export root or follow a linked folder.
    smart_count = 0
    uuids = set(photos.values())
    for root in (data, smart):
        check(not root.is_symlink(), "Use an export without links.")
        if not root.exists():
            continue
        check(root.is_dir(), "Invalid Lightroom data folder.")
        for item in _walk_strict(root):
            if root == smart:
                check(item.stem in uuids and item.suffix.lower() == ".dng",
                      "Unexpected Smart Preview. Use a new, separate export folder.")
                st = stamp(item)
                check(st[2] > 0, "Incomplete Smart Preview. Wait for export to finish.")
                files[item] = st
                smart_count += 1
            else:
                check(re.fullmatch(r"CURRENT|LOCK|IDENTITY|LOG(?:\.old\.\d+)?|(?:MANIFEST|OPTIONS)-\d+|[\dA-Fa-f_-]+\.(?:sst|log|blob)", item.name),
                      "Unexpected catalog data. Use a fresh Lightroom export.")
                files[item] = stamp(item)
    token = hashlib.sha256()
    for path, attributes in sorted(files.items()):
        token.update(repr((str(path), attributes)).encode())
    return dict(photos=len(photos), minimum=min(sizes.values()), smart=smart_count,
                size=sum(x[2] for x in files.values()), token=token.hexdigest()), files


def verify_unchanged(catalog, files, changed):
    parent = catalog.parent
    cache = parent / (catalog.stem + " Previews.lrdata")
    index = cache / "previews.db"
    check(not parent.is_symlink(), "Choose the export folder itself.")
    check(cache.is_dir() and not cache.is_symlink(), "Use an export without links.")
    check(not catalog.with_suffix(".lrcat.lock").exists(), "Close this catalog in Lightroom first.")
    for db in (catalog, index):
        for suffix in ("-wal", "-journal"):
            side = Path(str(db) + suffix)
            check(not side.exists() or stamp(side)[2] == 0, "Close the exported catalog and try again.")
    for path, attributes in files.items():
        check(not path.parent.is_symlink(), "Use an export without links.")
        if cache in path.parents:
            check(not path.parent.parent.is_symlink(), "Preview folder is a link.")
        check(path.exists() and stamp(path) == attributes, changed)
    data = catalog.with_suffix(".lrcat-data")
    smart = parent / (catalog.stem + " Smart Previews.lrdata")
    for root in (data, smart):
        check(not root.is_symlink(), "Use an export without links.")
        expected = {p for p in files if root in p.parents}
        if not root.exists():
            check(not expected, changed)
            continue
        check(root.is_dir(), "Invalid Lightroom data folder.")
        actual = set(_walk_strict(root))
        check(actual == expected, changed)


def package(catalog, destination, expected):
    info, files = inspect(catalog)
    changed = "The export changed. Check it again before packaging."
    check(info["token"] == expected, changed)
    target = destination / (catalog.stem + ".zip")
    check(not target.exists(), "A ZIP with this name already exists. Move it or choose another folder.")
    with tempfile.TemporaryDirectory(prefix=".move-copy-", dir=destination) as folder:
        temp = Path(folder) / "package.zip"
        hashes = {}
        with zipfile.ZipFile(temp, "x", compression=zipfile.ZIP_STORED) as archive:
            data = catalog.with_suffix(".lrcat-data")
            for part in ("meta", "private", "shared_checksum"):
                if (data / part).is_dir():
                    archive.mkdir(f"{catalog.stem}/{data.name}/{part}/")
            for path, attributes in files.items():
                relative = (Path(catalog.stem) / path.relative_to(catalog.parent)).as_posix()
                digest = hashlib.sha256()
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
                    opened = os.fstat(source.fileno())
                    check((opened.st_dev, opened.st_ino) == attributes[:2] and stamp(path) == attributes, changed)
                    if path.name.rsplit("_", 1)[-1].isdigit():
                        check(source.read(2) == b"\xff\xd8", "Invalid JPEG preview. Rebuild previews and export again.")
                        source.seek(0)
                    with archive.open(relative, "w", force_zip64=attributes[2] >= 2**31 - 1) as output:
                        while chunk := source.read(CHUNK):
                            output.write(chunk)
                            digest.update(chunk)
                hashes[relative] = digest.digest()
        with zipfile.ZipFile(temp) as archive:
            for member, digest in hashes.items():
                with archive.open(member) as reader:
                    check(hashlib.file_digest(reader, "sha256").digest() == digest,
                          "ZIP verification failed. Try again.")
        verify_unchanged(catalog, files, changed)
        # Atomic, no-replace publication on a local filesystem.
        os.link(temp, target)
    return dict(info, path=str(target))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        catalog = Path(sys.argv[2])
        if len(sys.argv) == 3:
            result = inspect(catalog)[0]
        else:
            result = package(catalog, Path(sys.argv[3]), sys.argv[4])
        print(json.dumps(result))
    except Exception as error:
        print(json.dumps(dict(message=str(error) or "Couldn’t read the export.")))
        sys.exit(1)
