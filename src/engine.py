"""Move & Copy. The UI supplies a scan snapshot on stdin after an explicit action."""

import concurrent.futures
import contextlib
import copy
import datetime as dt
import fcntl
import hashlib
import json
import os
import plistlib
import queue
import re
import select
import shlex
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXCLUDED = {s.strip().upper() for s in os.getenv("MC_EXCLUDED", "").split(",") if s.strip()}
REMOTE = os.getenv("MC_LIBRARY", "").strip()
HOST = os.getenv("MC_HOST", "").strip()
PORT = os.getenv("MC_PORT", "").strip()
INBOX = os.getenv("MC_INBOX", "incoming")
SORTED = os.getenv("MC_SORTED", "sorted")
CLIPS = os.getenv("MC_CLIPS", "video")
CAMERA_ONLY = os.getenv("MC_CAMERA_ONLY") == "1"
EXIFTOOL = HERE / "ExifTool" / "exiftool"
PHOTO = set("raf arw nef cr2 cr3 dng orf rw2 pef srw jpg jpeg heic heif hif".split())
VIDEO = set("mov mp4 m4v mts m2ts avi mkv mxf insv mpg mpeg crm braw r3d".split())
SIDE = set("xml thm lrv lrf srt vtt cif cpf bim smi udm rmd xmp".split())
CHUNK = 4 * 1024 * 1024
QUICK_CHUNK = 65536
HASH_BATCH_BYTES = 512 * 1024 * 1024
HASH_BATCH_COUNT = 16
F_NOCACHE = 48

_EMIT_LOCK = threading.Lock()


class Problem(Exception):
    pass


def require(x, msg):
    if not x:
        raise Problem(msg)


def emit(**kw):
    line = json.dumps(kw, ensure_ascii=True) + "\n"
    with _EMIT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def disk(verb, *args):
    return plistlib.loads(
        subprocess.check_output(
            ["/usr/sbin/diskutil", verb, "-plist", *map(str, args)], stderr=subprocess.DEVNULL, timeout=15
        )
    )


def ids(info):
    return {str(info.get(k, "")).upper() for k in ("VolumeUUID", "DiskUUID")}


def volume(path, inspect=False):
    root = Path(path)
    require(
        root.parent == Path("/Volumes") and not root.is_symlink() and os.path.ismount(root),
        "Not a local mount",
    )
    d = disk("info", root)
    require(
        d.get("MountPoint") == path
        and d.get("Internal") is False
        and d.get("BusProtocol", "") not in ("", "Disk Image", "Virtual Interface", "Network")
        and not d.get("SystemImage")
        and not d.get("APFSSnapshot"),
        "Not an external physical disk",
    )
    require(d.get("VolumeName", "").upper() != "PMHOME", "Excluded disk")
    related = ids(d)
    block = related.copy()
    require(inspect or not related & EXCLUDED, "Excluded disk")
    stores = [p["APFSPhysicalStore"] for p in d.get("APFSPhysicalStores", [])] or [
        d["DeviceIdentifier"]
    ]
    # A whole-disk info query also checks low-level formatting support and
    # can block waiting for raw device access. We only need the inventory.
    inventory = disk("list", "external", "physical")["AllDisksAndPartitions"]
    for node in stores:
        x = d if node == d["DeviceIdentifier"] else disk("info", node)
        block.update(ids(x))
        whole = x.get("ParentWholeDisk") or node
        physical = next((p for p in inventory if p["DeviceIdentifier"] == whole), None)
        require(physical and x.get("Internal") is False, "Not external storage")
        parts = [physical] + physical.get("Partitions", [])
        require(any(item.get("DeviceIdentifier") == node for item in parts),
                "Cannot identify physical disk")
        for item in parts:
            related.update(ids(item))
    related.update(block)
    require(inspect or not related & EXCLUDED, "Excluded drive")
    if inspect:
        # Return disk identifiers only. Inspection never enumerates files.
        return dict(name=d.get("VolumeName") or root.name, path=path,
                    related=sorted(related - {""}), block=sorted(block - {""}))
    identity = d.get("VolumeUUID") or d.get("DiskUUID", "")
    # Never eject a whole multi-volume disk, an SSD or a disk image.
    card = (bool(identity) and len(stores) == 1 and not d.get("APFSPhysicalStores")
            and (d.get("RemovableMedia") or d.get("Removable")) and not d.get("SolidState")
            and len(physical.get("Partitions", [])) <= 1
            and (root / "DCIM").is_dir() and not (root / "DCIM").is_symlink())
    return dict(
        path=path,
        card=bool(card),
        uuid=identity,
        node=d["DeviceIdentifier"],
        dev=root.stat().st_dev,
        writable=bool(identity and d.get("WritableVolume", d.get("Writable"))),
        name=d.get("VolumeName") or root.name,
    )


def stamp(s):
    require(
        stat.S_ISREG(s.st_mode) and s.st_size > 0 and s.st_nlink == 1, "Not a standalone media file"
    )
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def leaf(n):
    require(
        n and n not in (".", "..") and not n.startswith(".") and not re.search(r"[\x00-\x1f/\\:]", n),
        "Unsupported file name: " + repr(n),
    )
    return n


@contextlib.contextmanager
def parent(vol, f):
    parts = f["rel"].split("/")
    fd = os.open(vol["path"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for p in parts[:-1]:
            n = os.open(leaf(p), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = n
        name = leaf(parts[-1])
        require(
            os.fstat(fd).st_dev == vol["dev"] == f["sig"][0]
            and stamp(os.stat(name, dir_fd=fd, follow_symlinks=False)) == f["sig"],
            "Source changed: " + name,
        )
        yield fd, name
    finally:
        os.close(fd)


def quickread(vol, f):
    size = f["sig"][2]
    h = hashlib.sha256(str(size).encode("ascii") + b":")
    with parent(vol, f) as (fd, name):
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as data:
            require(stamp(os.fstat(data.fileno())) == f["sig"], "Changed source")
            if size <= QUICK_CHUNK * 3:
                data.seek(0)
                buf = data.read(size)
                require(len(buf) == size, "Unexpected end of file: " + name)
                h.update(buf)
            else:
                for offset in (0, (size - QUICK_CHUNK) // 2, size - QUICK_CHUNK):
                    data.seek(offset)
                    buf = data.read(QUICK_CHUNK)
                    require(len(buf) == QUICK_CHUNK, "Unexpected end of file: " + name)
                    h.update(buf)
            require(stamp(os.fstat(data.fileno())) == f["sig"], "Source changed during read")
    return h.hexdigest()


def readfile(vol, f, write=None, report=None, abort=None, nocache=False, stats=None):
    h = hashlib.sha256()
    with parent(vol, f) as (fd, name):
        raw_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        if nocache and sys.platform == "darwin":
            try:
                fcntl.fcntl(raw_fd, F_NOCACHE, 1)
            except OSError:
                pass
        with os.fdopen(raw_fd, "rb") as data:
            require(stamp(os.fstat(data.fileno())) == f["sig"], "Changed source")
            total = f["sig"][2]
            if write is not None and total > CHUNK:
                q = queue.Queue(maxsize=3)
                stop = threading.Event()
                sentinel = object()
                errors = []

                def reader():
                    left = total
                    try:
                        while left and not stop.is_set() and not (abort and abort.is_set()):
                            buf = data.read(min(left, CHUNK))
                            if not buf:
                                raise Problem("Unexpected end of file: " + name)
                            left -= len(buf)
                            while not stop.is_set() and not (abort and abort.is_set()):
                                try:
                                    q.put(buf, timeout=0.05)
                                    break
                                except queue.Full:
                                    if stats is not None:
                                        stats["net_waits"] = stats.get("net_waits", 0) + 1
                                    continue
                    except Exception as exc:
                        errors.append(exc)
                    finally:
                        while True:
                            try:
                                q.put(sentinel, timeout=0.05)
                                break
                            except queue.Full:
                                if stop.is_set() or (abort and abort.is_set()):
                                    break

                t = threading.Thread(target=reader, daemon=True)
                t.start()
                consumed = 0
                try:
                    while True:
                        if abort and abort.is_set():
                            raise Problem("Transfer cancelled")
                        try:
                            item = q.get(timeout=0.05)
                        except queue.Empty:
                            if stats is not None:
                                stats["card_waits"] = stats.get("card_waits", 0) + 1
                            continue
                        if item is sentinel:
                            break
                        h.update(item)
                        write(item)
                        if report:
                            report(len(item))
                        consumed += len(item)
                    if errors:
                        raise errors[0]
                    require(consumed == total, "Unexpected end of file: " + name)
                finally:
                    stop.set()
                    # Drain one item if producer is blocked on put, then join cleanly before closing data.
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                    t.join()
            else:
                left = total
                while left:
                    if abort and abort.is_set():
                        raise Problem("Transfer cancelled")
                    buf = data.read(min(left, CHUNK))
                    require(buf, "Unexpected end of file: " + name)
                    h.update(buf)
                    if write:
                        write(buf)
                    if report:
                        report(len(buf))
                    left -= len(buf)
            require(stamp(os.fstat(data.fileno())) == f["sig"], "Source changed during read")
    return h.hexdigest()


def server_name():
    name = HOST.rsplit("@", 1)[-1]
    if not name:
        return "your server"
    return f"{name}:{PORT}" if PORT else name


def servercmd():
    require(re.fullmatch(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*", HOST),
            "Set an SSH alias or user@host in Settings.")
    require(REMOTE.startswith("/") and Path(REMOTE).name and ".." not in Path(REMOTE).parts
            and not re.search(r"[\x00-\x1f]", REMOTE),
            "Set an absolute library path in Settings.")
    require(not PORT or (re.fullmatch("[0-9]{1,5}", PORT) and 1 <= int(PORT) <= 65535),
            "Enter an SSH port between 1 and 65535.")
    for name in (INBOX, SORTED, CLIPS):
        require(leaf(name) == name.strip() and len(name.encode()) <= 255, "Invalid folder name")
    require(len({INBOX.casefold(), SORTED.casefold(), "quarantine"}) == 3
            and CLIPS.casefold() not in {"raw", "jpg", "heif"}, "Conflicting folder names")
    script = (HERE / "library.py").read_text()
    return [
        "/usr/bin/ssh",
        "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oConnectTimeout=8",
        "-oServerAliveInterval=10",
        "-oServerAliveCountMax=3",
        "-oCompression=no",
        "-oCiphers=aes128-gcm@openssh.com,aes256-gcm@openssh.com,chacha20-poly1305@openssh.com,aes256-ctr,aes192-ctr,aes128-ctr",
        *(["-p", PORT] if PORT else []),
        HOST,
        "cd "
        + shlex.quote(REMOTE)
        + " || exit 1; if [ \"$(id -u)\" = 0 ]; then set -- /usr/bin/setpriv --reuid=nobody --regid=users --clear-groups; else set --; fi; "
        + 'exec "$@" /usr/bin/python3 -I -B -c '
        + shlex.join([script, INBOX, SORTED, CLIPS]),
    ]


class Server:
    def __init__(self):
        self.process = subprocess.Popen(
            servercmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None
        )
        self._buf = bytearray()
        self._stats = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()

    def _readline(self, timeout=600):
        fd = self.process.stdout.fileno()
        end = time.monotonic() + timeout
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                line = bytes(self._buf[: nl + 1])
                del self._buf[: nl + 1]
                return line
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise Problem(
                    f"No response from {server_name()}. Check the connection and rescan before retrying."
                )
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                if self._buf:
                    line = bytes(self._buf)
                    self._buf.clear()
                    return line
                return b""
            self._buf.extend(chunk)

    def reply(self):
        result = self._readline(timeout=600)
        require(
            result,
            f"Could not reach {server_name()}. Check Local Network access in System Settings → "
            "Privacy & Security, then verify SSH and the library path.",
        )
        value = json.loads(result)
        if isinstance(value, dict) and "error" in value:
            raise Problem(f"{server_name()}: {value['error']}")
        return value

    def call(self, *args):
        self.process.stdin.write(json.dumps(args).encode() + b"\n")
        self.process.stdin.flush()
        return self.reply()

    def upload(self, vol, f, p, tick):
        require(
            self.call("store", p, f["sig"][2], f["sig"][3]) == "ready", f"File not accepted by {server_name()}"
        )
        h = readfile(vol, f, self.process.stdin.write, tick, stats=self._stats)
        if f.get("hash"):
            require(h == f["hash"], "Source changed during upload")
        self.process.stdin.write(h.encode() + b"\n")
        self.process.stdin.flush()
        require(self.reply() == h, "Upload verification failed")
        return h


_EXIF_TAGS_FULL = [
    "Model",
    "DeviceModelName",
    "CreateDate",
    "DateTimeOriginal",
    "CreationDate",
    "ModifyDate",
    "TimeZone",
    "MediaCreateDate",
    "Duration",
    "FileType",
    "Warning",
    "TargetMaterialUmidRef",
]
_EXIF_TAGS_PHOTO = [
    "Model",
    "DeviceModelName",
    "CreateDate",
    "DateTimeOriginal",
    "ModifyDate",
    "FileType",
]


class _ExifTool:
    def __init__(self):
        require(EXIFTOOL.is_file(), "Bundled ExifTool is missing. Reinstall Move & Copy.")
        self.seq = 0
        self.proc = subprocess.Popen(
            ["/usr/bin/perl", str(EXIFTOOL), "-config", "", "-stay_open", "True", "-@", "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )

    def query(self, args, timeout=240):
        self.seq += 1
        token = str(self.seq)
        payload = b"\n".join(os.fsencode(a) for a in args) + f"\n-execute{token}\n".encode("ascii")
        try:
            self.proc.stdin.write(payload)
            self.proc.stdin.flush()
        except OSError as exc:
            self.close(kill=True)
            raise Problem("ExifTool stopped while reading media metadata.") from exc
        fd = self.proc.stdout.fileno()
        end = time.monotonic() + timeout
        buf = bytearray()
        marker = f"{{ready{token}}}\n".encode("ascii")
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                self.close(kill=True)
                raise Problem("Timed out reading media metadata.")
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise Problem("ExifTool exited unexpectedly.")
            buf.extend(chunk)
            if buf.endswith(marker):
                body = bytes(buf[: -len(marker)]).strip()
                return json.loads(body) if body else []

    def close(self, kill=False):
        if self.proc.poll() is None:
            if not kill:
                try:
                    self.proc.stdin.write(b"-stay_open\nFalse\n")
                    self.proc.stdin.flush()
                    self.proc.stdin.close()
                except OSError:
                    pass
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
            else:
                self.proc.kill()
                self.proc.wait()
        for stream in (self.proc.stdin, self.proc.stdout):
            if stream and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass


_exif_local = threading.local()
_exif_sessions_lock = threading.Lock()
_exif_pool = None


@contextlib.contextmanager
def exif_session():
    global _exif_pool
    prev = _exif_pool
    created = []
    _exif_pool = created
    try:
        yield
    finally:
        _exif_pool = prev
        with _exif_sessions_lock:
            to_close = list(created)
            created.clear()
        for worker in to_close:
            worker.close()
        if hasattr(_exif_local, "worker") and _exif_local.worker in to_close:
            _exif_local.worker = None


def _exif_args(group):
    all_photos = bool(group) and all(ext(Path(p)) in PHOTO for p in group)
    tags = _EXIF_TAGS_PHOTO if all_photos else _EXIF_TAGS_FULL
    # Use -fast (not -fast2) so ISOBMFF containers (CR3/HEIC/HEIF/HIF) with mdat before meta keep EXIF.
    prefix = ["-fast"] if all_photos else []
    return prefix + ["-j", "-G1", "-api", "LargeFileSupport=1"] + ["-" + t for t in tags] + list(group)


def metadata(paths):
    require(EXIFTOOL.is_file(), "Bundled ExifTool is missing. Reinstall Move & Copy.")
    if not paths:
        return
    if _exif_pool is not None:
        worker = getattr(_exif_local, "worker", None)
        if worker is None or worker.proc.poll() is not None:
            worker = _ExifTool()
            _exif_local.worker = worker
            with _exif_sessions_lock:
                _exif_pool.append(worker)
        for i in range(0, len(paths), 40):
            group = paths[i : i + 40]
            for item in worker.query(_exif_args(group)):
                yield item["SourceFile"], item
    else:
        worker = _ExifTool()
        try:
            for i in range(0, len(paths), 40):
                group = paths[i : i + 40]
                for item in worker.query(_exif_args(group)):
                    yield item["SourceFile"], item
        finally:
            worker.close()


def field(meta, key):
    return next((str(v) for k, v in meta.items() if k.split(":")[-1] == key and v), "")


def dateval(val):
    m = re.match(r"^(\d{4})[:-](\d\d)[:-](\d\d)", val)
    if m:
        try:
            d = dt.date(*map(int, m.groups()))
            if 1990 <= d.year <= 2100:
                return d.isoformat()
        except ValueError:
            pass
    return ""


def date_for(meta, kind, xml_date=""):
    if kind == "photo":
        return next(
            (
                dateval(field(meta, t))
                for t in ("DateTimeOriginal", "CreateDate", "ModifyDate")
                if dateval(field(meta, t))
            ),
            "",
        )
    if xml_date:
        return xml_date
    for t in ("DateTimeOriginal", "CreationDate"):
        if d := dateval(field(meta, t)):
            return d
    raw = field(meta, "CreateDate") or field(meta, "MediaCreateDate")
    zone = field(meta, "TimeZone")
    if "QuickTime:CreateDate" in meta and re.fullmatch(r"[+-]\d\d:\d\d", zone) and dateval(raw):
        try:
            utc = dt.datetime.strptime(raw[:19], "%Y:%m:%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
            return utc.astimezone(dt.datetime.strptime(zone, "%z").tzinfo).date().isoformat()
        except ValueError:
            pass
    return dateval(raw)


def sonyxml(path, meta):
    require(path.stat().st_size <= 32 * 1024 * 1024, "Oversized Sony metadata")
    raw = path.read_bytes()
    require(b"<!DOCTYPE" not in raw.upper(), "Unsupported XML format")
    tree = ET.fromstring(raw)
    require(tree.tag.endswith("NonRealTimeMeta"), "Unrecognized Sony metadata")
    fields = {el.tag.split("}")[-1]: el.attrib for el in tree.iter()}
    ref = fields.get("TargetMaterial", {}).get("umidRef", "")
    clipref = field(meta, "TargetMaterialUmidRef")
    require(not ref or not clipref or ref.casefold() == clipref.casefold(), "Clip identifier mismatch")
    return dateval(fields.get("CreationDate", {}).get("value", "")), fields.get("Device", {}).get(
        "modelName", ""
    )


def ext(path):
    return path.suffix.lower().lstrip(".")


def media_entries(v):
    root = Path(v["path"])
    allfiles = {}
    held = []
    bad = set()

    def error(e):
        raise e

    for path, dirs, names in os.walk(root, onerror=error, followlinks=False):
        if CAMERA_ONLY and Path(path) == root:
            dirs[:] = [d for d in dirs if d.casefold() in {"dcim", "private"}]
            names = []
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith(".")
            and not d.startswith("MC-Recovery-")
            and not re.search(r"[\x00-\x1f]", d)
            and d.casefold()
            not in (
                "system volume information",
                "$recycle.bin",
                "backups.backupdb",
                "avf_info",
                "node_modules",
                "found.000",
            )
            and not d.lower().endswith(
                (
                    ".app",
                    ".photoslibrary",
                    ".photolibrary",
                    ".sparsebundle",
                    ".bundle",
                    ".backupbundle",
                    ".fcpbundle",
                    ".lrdata",
                    ".framework",
                )
            )
            and not (Path(path) / d).is_symlink()
            and (Path(path) / d).stat().st_dev == v["dev"]
        ]
        for n in names:
            if n.startswith("."):
                continue
            p = Path(path) / n
            if ext(p) not in PHOTO | VIDEO | SIDE | {
                "wav",
                "aae",
                "mdt",
                "rsv",
                "cpi",
                "mpl",
                "moi",
                "mod",
                "clp",
                "ppn",
            }:
                continue
            if re.search(r"[\x00-\x1f]", n):
                bad.add(str(p.relative_to(root)).casefold())
                held.append(repr(n) + " (unsupported name)")
                continue
            s = p.lstat()
            if s.st_dev != v["dev"] or not stat.S_ISREG(s.st_mode) or not s.st_size or s.st_nlink != 1:
                bad.add(str(p.relative_to(root)).casefold())
                held.append(n + " (empty or linked)")
                continue
            rel = str(p.relative_to(root))
            if rel.casefold() in allfiles:
                raise Problem("Ambiguous case variants: " + rel)
            allfiles[rel.casefold()] = dict(rel=rel, sig=stamp(s))
    return allfiles, bad, held


def fingerprint(entries, bad):
    # Stat data only. Hidden files, folder timestamps and unrelated files do not count.
    rows = sorted((f["rel"], f["sig"]) for f in entries.values())
    return hashlib.sha256(json.dumps([rows, sorted(bad)]).encode()).hexdigest()


def check_entries(doc):
    entries, bad, _ = media_entries(doc["vol"])
    require(fingerprint(entries, bad) == doc["fingerprint"],
            "Media on this device changed. Scan again to review the new list.")
    return entries, bad


def inventory(v):
    root = Path(v["path"])
    allfiles, bad, held = media_entries(v)
    video_keys = []
    photo_keys = []
    members = defaultdict(list)
    handled = set()
    blocked = set()
    for key, f in allfiles.items():
        p = Path(key)
        if ext(p) in VIDEO:
            video_keys.append(key)
    for k in video_keys:
        p = Path(k)
        folder = p.parent
        stem = p.stem
        links = [str(folder / (stem + "." + suffix)) for suffix in SIDE]
        if any(
            str(folder / (stem + "." + suffix)) in allfiles
            for suffix in ("wav", "aae", "mdt", "rsv", "cpi", "mpl", "moi", "mod", "clp", "ppn")
        ):
            blocked.add(k)
        links += [
            k + ".xml",
            k + ".xmp",
            str(folder / (stem + "m01.xml")),
            str(folder / (stem + "t01.jpg")),
        ]
        if folder.name == "clip":
            links += [
                str(folder.parent / "thmbnl" / (stem + "t01.jpg")),
                str(folder.parent / "sub" / (stem + "s03.mp4")),
            ]
        if re.match("g[hx]\\d{6}$", stem):
            links += [str(folder / ("gl" + stem[2:] + ".lrv"))]
        if (
            p.suffix in (".mts", ".m2ts", ".r3d", ".braw", ".insv", ".crm")
            or folder.name in ("sub", "proxy")
            or "avchd" in p.parts
        ):
            blocked.add(k)
        if set(links) & bad:
            blocked.add(k)
        for side in set(links) & allfiles.keys():
            if side.endswith("s03.mp4"):
                blocked.add(k)
                continue
            if side in handled or (
                Path(side).suffix in (".xmp", ".wav", ".aae")
                and any(str(folder / (stem + "." + x)) in allfiles for x in PHOTO)
            ):
                blocked.add(k)
                for owner in list(members):
                    if side in members[owner]:
                        blocked.add(owner)
            members[k].append(side)
            handled.add(side)
    for key, f in allfiles.items():
        p = Path(key)
        if (
            ext(p) in PHOTO
            and key not in handled
            and not any(
                x in p.parts for x in ("thmbnl", "thumbnail", "thumb", "thumbs", "proxy", "sub")
            )
            and not re.fullmatch(r"c\d+t\d+\.jpg", p.name)
        ):
            photo_keys.append(key)

    batches = [video_keys[i : i + 40] for i in range(0, len(video_keys), 40)] + [
        photo_keys[i : i + 40] for i in range(0, len(photo_keys), 40)
    ]
    total_candidates = len(video_keys) + len(photo_keys)
    batch_results = [None] * len(batches)
    if batches:
        with exif_session():
            if len(batches) == 1:
                emit(event="progress", phase="Reading capture dates", file="", fraction=0.0)
                batch_results[0] = dict(metadata([str(root / allfiles[k]["rel"]) for k in batches[0]]))
            else:
                done_count = 0
                pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(batches)))
                try:
                    futures = {
                        pool.submit(
                            lambda b: dict(metadata([str(root / allfiles[k]["rel"]) for k in b])),
                            batch,
                        ): idx
                        for idx, batch in enumerate(batches)
                    }
                    for fut in concurrent.futures.as_completed(futures):
                        idx = futures[fut]
                        batch_results[idx] = fut.result()
                        done_count += len(batches[idx])
                        emit(
                            event="progress",
                            phase="Reading capture dates",
                            file="",
                            fraction=done_count / max(1, total_candidates),
                        )
                except Exception:
                    pool.shutdown(wait=True, cancel_futures=True)
                    raise
                else:
                    pool.shutdown(wait=True)

    output = []
    model = ""
    for keys, data in zip(batches, batch_results):
        for k in keys:
            f = allfiles[k]
            p = root / f["rel"]
            kind = "video" if ext(p) in VIDEO else "photo"
            meta = data.get(str(p), {})
            model = model or field(meta, "DeviceModelName") or field(meta, "Model")
            if (
                k in blocked
                or not field(meta, "FileType")
                or (
                    kind == "video"
                    and (
                        "truncat" in field(meta, "Warning").lower()
                        or not field(meta, "Duration")
                        or field(meta, "FileType").lower()
                        not in VIDEO | {"quicktime", "matroska", "m4v", "3gp"}
                    )
                )
            ):
                held.append(f["rel"] + " (incomplete or unsupported media set)")
                continue
            sidecars = [allfiles[j] for j in sorted(members[k])]
            xml_date = ""
            if kind == "video":
                try:
                    for sc in sidecars:
                        if sc["rel"].lower().endswith("m01.xml"):
                            xml_date, camera = sonyxml(root / sc["rel"], meta)
                            model = model or camera
                except (ET.ParseError, Problem) as e:
                    held.append(f["rel"] + " (check camera XML)")
                    continue
            date = date_for(meta, kind, xml_date)
            if not date and kind == "video":
                held.append(f["rel"] + " (no recording date)")
                continue
            if not date:
                date = dt.datetime.fromtimestamp(f["sig"][3] / 1e9).date().isoformat()
            cat = (
                CLIPS
                if kind == "video"
                else "jpg"
                if ext(p) in ("jpg", "jpeg")
                else "heif"
                if ext(p) in ("hif", "heic", "heif")
                else "raw"
            )
            output.append(dict(kind=kind, day=date, category=cat, files=[f] + sidecars))
    return dict(vol=v, groups=output, held=held, model=model, fingerprint=fingerprint(allfiles, bad))


def display(f):
    return Path(f["rel"]).name


def target(g):
    return SORTED + "/" + g["day"] + "/" + g["category"]


def walkgroups(groups):
    for g in groups:
        yield from g["files"]


def sorted_photo(path):
    # An old video folder can still contain JPEG thumbnails after a routing change.
    parts = path.split("/")
    return (len(parts) == 4 and parts[0] == SORTED and parts[2] in {"raw", "jpg", "heif"}
            and ext(Path(path)) in PHOTO)


def _byte_batches(items, size_fn, max_count=HASH_BATCH_COUNT, max_bytes=HASH_BATCH_BYTES):
    batch = []
    total = 0
    for item in items:
        sz = size_fn(item)
        if batch and (len(batch) >= max_count or total + sz > max_bytes):
            yield batch
            batch = []
            total = 0
        batch.append(item)
        total += sz
    if batch:
        yield batch


def _filter_opts(index, f, kind, day=None):
    opts = index.get(str(f["sig"][2]), [])
    if kind == "video":
        opts = [
            p
            for p in opts
            if re.fullmatch(re.escape(SORTED) + r"/\d{4}-\d{2}-\d{2}/" + re.escape(CLIPS) + "/[^/]+", p)
            and Path(p).name.casefold() == display(f).casefold()
        ]
    else:
        opts = [p for p in opts if sorted_photo(p)]
    if not opts:
        return []
    return sorted(
        opts,
        key=lambda p: (
            bool(day and p.split("/")[1] != day),
            Path(p).name.casefold() != display(f).casefold(),
            Path(p).name != display(f),
        ),
    )


def found(server, index, v, f, kind, progress=None, day=None):
    opts = _filter_opts(index, f, kind, day=day)
    if not opts:
        return None
    if not f.get("hash"):
        q = f.get("quick") or quickread(v, f)
        f["quick"] = q
        qmap = server.call("quick_many", opts)
        opts = [p for p in opts if p in qmap and qmap[p][0] == q]
        if not opts:
            return None
        f["hash"] = readfile(v, f, report=progress)
    hmap = server.call("hash_many", opts, False)
    for p in opts:
        if p in hmap and hmap[p][0] == f["hash"]:
            return p
    return None


def match_batch(server, index, v, items, kind, phase):
    """Distributed simultaneous Mac + Tower matcher for a batch of (file, day) pairs."""
    if not items:
        return {}
    candidates = []
    for f, day in items:
        opts = _filter_opts(index, f, kind, day=day)
        candidates.append((f, opts))

    # Stage 1: Simultaneous quick partial-hash pre-filter (Mac SD card + Tower NVMe)
    need_quick = [(f, opts) for f, opts in candidates if opts and not f.get("hash")]
    if need_quick:
        all_q_paths = list(dict.fromkeys(p for _, opts in need_quick for p in opts))
        q_box = {}
        q_err = []

        def fetch_remote_quick():
            try:
                merged = {}
                for i in range(0, len(all_q_paths), 64):
                    merged.update(server.call("quick_many", all_q_paths[i : i + 64]))
                q_box["data"] = merged
            except Exception as exc:
                q_err.append(exc)

        t = threading.Thread(target=fetch_remote_quick, daemon=True)
        t.start()
        try:
            for i, (f, _) in enumerate(need_quick):
                if not f.get("quick"):
                    emit(
                        event="progress",
                        phase=phase,
                        file=display(f),
                        fraction=i / max(1, len(need_quick)),
                    )
                    f["quick"] = quickread(v, f)
        finally:
            t.join()
        if q_err:
            raise q_err[0]
        qmap = q_box["data"]
        narrowed = []
        for f, opts in candidates:
            if opts and not f.get("hash"):
                q = f["quick"]
                opts = [p for p in opts if p in qmap and qmap[p][0] == q]
            narrowed.append((f, opts))
        candidates = narrowed

    # Stage 2: Simultaneous full SHA-256 verification (byte-budgeted batches on Tower)
    need_full = [(f, opts) for f, opts in candidates if opts]
    matches = {}
    if need_full:
        path_sizes = {}
        for f, opts in need_full:
            for p in opts:
                path_sizes.setdefault(p, f["sig"][2])
        all_h_paths = list(path_sizes.keys())
        h_box = {}
        h_err = []

        def fetch_remote_hash():
            try:
                merged = {}
                for batch in _byte_batches(all_h_paths, lambda p: path_sizes[p]):
                    merged.update(server.call("hash_many", batch, False))
                h_box["data"] = merged
            except Exception as exc:
                h_err.append(exc)

        t = threading.Thread(target=fetch_remote_hash, daemon=True)
        t.start()
        try:
            to_read = [f for f, _ in need_full if not f.get("hash")]
            for i, f in enumerate(to_read):
                emit(
                    event="progress",
                    phase=phase,
                    file=display(f),
                    fraction=i / max(1, len(to_read)),
                )
                f["hash"] = readfile(v, f)
        finally:
            t.join()
        if h_err:
            raise h_err[0]
        hmap = h_box["data"]
        for f, opts in need_full:
            for p in opts:
                if p in hmap and hmap[p][0] == f["hash"]:
                    matches[f["rel"]] = p
                    break
    return matches


def plan_videos(doc, server, ix=None):
    videos = [g for g in doc["groups"] if g["kind"] == "video"]
    if not videos:
        return
    if ix is None:
        ix = server.call("index", [g["files"][0]["sig"][2] for g in videos])
    dir_cache = {}
    taken = set()
    for i, g in enumerate(videos):
        f = g["files"][0]
        emit(
            event="progress",
            phase=f"Checking videos on {server_name()}",
            file=display(f),
            fraction=i / len(videos),
        )
        exists = found(server, ix, doc["vol"], f, "video", day=g["day"])
        if exists:
            g["day"] = exists.split("/")[1]
        dest_parent = target(g)
        if dest_parent not in dir_cache:
            dir_cache[dest_parent] = server.call("listdir", dest_parent)
        names_in_dir = dir_cache[dest_parent]
        for j, item in enumerate(g["files"]):
            dest = dest_parent + "/" + leaf(display(item))
            if j == 0 and exists:
                dest = exists
            require(dest.casefold() not in taken, "Two clips use the same destination. Review " + dest)
            taken.add(dest.casefold())
            item["dest"] = dest
            if j == 0 and exists:
                item["exists"] = True
            elif display(item).casefold() in names_in_dir:
                actual_name = names_in_dir[display(item).casefold()]
                actual_dest = dest_parent + "/" + actual_name
                item["dest"] = actual_dest
                item["hash"] = readfile(doc["vol"], item)
                require(
                    server.call("hash", actual_dest, False)[0] == item["hash"],
                    "Different file already at " + actual_dest + ". No replacement was made.",
                )
                item["exists"] = True
            else:
                item["exists"] = False


def check_videos(doc, server=None, index=None):
    if not any(g["kind"] == "video" for g in doc["groups"]):
        return doc
    doc.pop("videoError", None)
    # Do not keep a half-planned destination or hash when the server goes offline.
    plan = dict(doc, groups=copy.deepcopy([g for g in doc["groups"] if g["kind"] == "video"]))
    try:
        if server is not None:
            plan_videos(plan, server, ix=index)
        else:
            with Server() as srv:
                srv.call("ping")
                plan_videos(plan, srv, ix=index)
    except Exception as e:
        doc["videoError"] = str(e) or f"Could not check videos on {server_name()}."
    else:
        planned = iter(plan["groups"])
        doc["groups"] = [next(planned) if g["kind"] == "video" else g for g in doc["groups"]]
    return doc


def check_photos(doc, server=None, index=None):
    photo_groups = [g for g in doc["groups"] if g["kind"] == "photo"]
    if not photo_groups:
        return doc
    # This is a preview only. makeplan repeats the lookup under the transfer lock.
    doc.pop("photoError", None)
    try:
        def _run(srv, ix):
            items = [(g["files"][0], g["day"]) for g in photo_groups]
            matches = match_batch(srv, ix, doc["vol"], items, "photo", f"Checking photos on {server_name()}")
            for g in photo_groups:
                f = g["files"][0]
                path = matches.get(f["rel"])
                f["exists"] = bool(path)
                if path:
                    f["dest"] = path
                else:
                    f.pop("dest", None)

        if server is not None:
            ix = index if index is not None else server.call("index", [g["files"][0]["sig"][2] for g in photo_groups])
            _run(server, ix)
        else:
            with Server() as srv:
                ix = index if index is not None else srv.call("index", [g["files"][0]["sig"][2] for g in photo_groups])
                _run(srv, ix)
    except Exception as exc:
        doc["photoError"] = str(exc) or "Photo matches unavailable."
        for g in photo_groups:
            f = g["files"][0]
            f.pop("exists", None)
            f.pop("dest", None)
    return doc


def _check_all(doc):
    has_videos = any(g["kind"] == "video" for g in doc["groups"])
    has_photos = any(g["kind"] == "photo" for g in doc["groups"])
    if not has_videos and not has_photos:
        return doc
    try:
        with Server() as srv:
            srv.call("ping")
            doc["serverSpace"] = srv.call("space")
            sizes = list({g["files"][0]["sig"][2] for g in doc["groups"]})
            shared_ix = srv.call("index", sizes)
            check_videos(doc, server=srv, index=shared_ix)
            # If a video check error terminated the remote helper, let check_photos open a clean session.
            live = srv if srv.process.poll() is None else None
            check_photos(doc, server=live, index=shared_ix if live is not None else None)
    except Exception as exc:
        msg = str(exc) or f"Could not reach {server_name()}."
        if has_videos:
            doc["videoError"] = msg
        if has_photos:
            doc["photoError"] = msg
            for g in doc["groups"]:
                if g["kind"] == "photo":
                    f = g["files"][0]
                    f.pop("exists", None)
                    f.pop("dest", None)
    return doc


def scan(vol):
    return _check_all(inventory(vol))


# Pause at a file boundary, never while the server has a partial file.
paused = False


def set_pause(signum, frame):
    global paused
    paused = signum == signal.SIGUSR1


def wait_for_resume(meter, abort_event=None, active_workers=None):
    if not paused or (abort_event and abort_event.is_set()):
        return
    with meter.lock:
        if not paused or (abort_event and abort_event.is_set()):
            return
        meter.pause_waiters += 1
        needed = active_workers[0] if active_workers is not None else 1
        if meter.pause_waiters >= needed and not meter.paused_active:
            meter.paused_active = True
            meter.pause_start = time.monotonic()
            emit(
                event="progress",
                phase="Paused",
                fraction=meter.done / max(1, meter.total),
                bytes=meter.done,
                total=meter.total,
            )
    try:
        while paused and not (abort_event and abort_event.is_set()):
            time.sleep(0.15)
    finally:
        with meter.lock:
            meter.pause_waiters = max(0, meter.pause_waiters - 1)
            if meter.pause_waiters == 0 and meter.paused_active:
                if meter.pause_start is not None:
                    delay = time.monotonic() - meter.pause_start
                    meter.start += delay
                    meter.last += delay
                    meter.pause_start = None
                meter.paused_active = False


class Meter:
    def __init__(self, total, phase, silent=False):
        self.total = total
        self.phase = phase
        self.done = 0
        self.start = time.monotonic()
        self.last = self.start
        self.old = 0
        self.name = ""
        self.path = ""
        self.file_index = 0
        self.file_count = 0
        self.bottleneck = ""
        self.silent = silent
        self.lock = threading.Lock()
        self.pause_waiters = 0
        self.pause_start = None
        self.paused_active = False

    def report(self, n=0, force=False):
        with self.lock:
            self.done += n
            if self.silent or self.paused_active:
                return
            now = time.monotonic()
            if force or now - self.last > 0.45:
                elapsed = now - self.last
                speed = (self.done - self.old) / elapsed if elapsed > 0.01 else 0
                eta = (self.total - self.done) * (now - self.start) / self.done if self.done else 0
                payload = dict(
                    event="progress",
                    phase=self.phase,
                    file=self.name,
                    path=self.path,
                    fraction=self.done / max(1, self.total),
                    speed=speed,
                    eta=eta,
                    bytes=self.done,
                    total=self.total,
                )
                if self.file_count > 0:
                    payload["fileIndex"] = self.file_index
                    payload["fileCount"] = self.file_count
                if self.bottleneck:
                    payload["bottleneck"] = self.bottleneck
                emit(**payload)
                if elapsed > 0.45:
                    self.old = self.done
                    self.last = now


def checkpoint(v):
    require(volume(v["path"]) == v, "The device changed. Reconnect it and scan again.")


def makeplan(doc, groups, s):
    v = doc["vol"]
    photo_groups = [g for g in groups if g["kind"] == "photo"]
    video_groups = [g for g in groups if g["kind"] == "video"]
    if video_groups:
        require(not doc.get("videoError"), doc.get("videoError"))
    ix = s.call("index", list({g["files"][0]["sig"][2] for g in photo_groups})) if photo_groups else {}
    inbox_names = s.call("listdir", INBOX) if photo_groups else {}

    # Validate every source file before touching destinations.
    seen = set()
    existing_video_files = []
    video_dir_cache = {}
    for g in groups:
        for f in g["files"]:
            with parent(v, f):
                pass
            require(f["rel"] not in seen, "Ambiguous source files")
            seen.add(f["rel"])
            if g["kind"] == "video":
                require(
                    f.get("dest") == target(g) + "/" + display(f)
                    or (
                        f.get("exists")
                        and f.get("dest", "").casefold() == (target(g) + "/" + display(f)).casefold()
                    ),
                    "Invalid video destination",
                )
                if f["exists"]:
                    existing_video_files.append(f)
                else:
                    dest_parent = f["dest"].rsplit("/", 1)[0]
                    if dest_parent not in video_dir_cache:
                        video_dir_cache[dest_parent] = s.call("listdir", dest_parent)

    if existing_video_files:
        vhmap = {}
        for batch in _byte_batches(existing_video_files, lambda item: item["sig"][2]):
            vhmap.update(s.call("hash_many", [item["dest"] for item in batch], False))
        for f in existing_video_files:
            entry = vhmap.get(f["dest"])
            require(
                f.get("hash") and entry and entry[0] == f["hash"],
                f"Video changed on {server_name()}. Scan again.",
            )
    for g in video_groups:
        for f in g["files"]:
            if not f["exists"]:
                dest_parent, dest_name = f["dest"].rsplit("/", 1)
                require(
                    dest_name.casefold() not in video_dir_cache[dest_parent],
                    "Destination changed. Scan again.",
                )

    if photo_groups:
        photo_items = [(g["files"][0], g["day"]) for g in photo_groups]
        matches = match_batch(s, ix, v, photo_items, "photo", "Checking existing photos")
        pending = {}
        for g in photo_groups:
            f = g["files"][0]
            p = matches.get(f["rel"])
            if p:
                f.update(exists=True, dest=p)
                continue
            require(not f.get("exists"), "A verified photo is no longer on the server. Scan again.")
            name = leaf(display(f))
            dest = INBOX + "/" + name
            if dest.casefold() in pending or name.casefold() in inbox_names:
                raise Problem("Another file uses " + dest + ". Wait for sorting, then rescan.")
            pending[dest.casefold()] = True
            f.update(exists=False, dest=dest)


def sorted_photos(files, s, timeout=480):
    remain = [f for f in files if f["dest"].startswith(INBOX + "/")]
    if not remain:
        return
    total = len(remain)
    end = time.monotonic() + timeout
    mtimes = {}
    known_by_size = defaultdict(list)
    known_sets = defaultdict(set)
    while remain:
        emit(
            event="progress",
            phase=f"Waiting for photo sorting on {server_name()}",
            file=display(remain[0]),
            fraction=1 - len(remain) / total,
            sorted=total - len(remain),
            sortTotal=total,
        )
        sizes = list({f["sig"][2] for f in remain})
        res = s.call("index_since", sizes, mtimes)
        mtimes = res["mtimes"]
        for sz, paths in res["matches"].items():
            for p in paths:
                if sorted_photo(p) and p not in known_sets[sz]:
                    known_sets[sz].add(p)
                    known_by_size[sz].append(p)
        path_sizes = {}
        for f in remain:
            for p in known_by_size.get(str(f["sig"][2]), []):
                path_sizes.setdefault(p, f["sig"][2])
        hmap = {}
        for batch in _byte_batches(list(path_sizes.keys()), lambda p: path_sizes[p]):
            hmap.update(s.call("hash_many", batch, False))
        for f in list(remain):
            for p in known_by_size.get(str(f["sig"][2]), []):
                entry = hmap.get(p)
                if entry and entry[0] == f["hash"]:
                    f["dest"] = p
                    remain.remove(f)
                    break
        if remain:
            # Fail fast if the server's sorter moved an uploaded file into quarantine/.
            q_names = s.call("listdir", "quarantine")
            if q_names:
                in_names = s.call("listdir", INBOX)
                for f in remain:
                    key = display(f).casefold()
                    if key in q_names and key not in in_names:
                        raise Problem(
                            f"{display(f)} was moved to quarantine on {server_name()}. Check sorter logs."
                        )
            require(
                time.monotonic() < end,
                "No exact sorted copy of "
                + display(remain[0])
                + f". Check {INBOX}, quarantine or metadata changes.",
            )
            time.sleep(3)


def logpath():
    d = Path.home() / "Library/Application Support/Move & Copy/Receipts"
    d.mkdir(parents=True, exist_ok=True)
    return d / (time.strftime("%Y-%m-%d_%H%M%S") + "_" + uuid.uuid4().hex[:7] + ".jsonl")


def record(log, sync=True, **obj):
    log.write(json.dumps(obj, ensure_ascii=True) + "\n")
    log.flush()
    if sync:
        os.fsync(log.fileno())


def removable(v, f):
    with parent(v, f) as (fd, name):
        source = os.stat(name, dir_fd=fd, follow_symlinks=False)
        flags = stat.UF_IMMUTABLE | stat.SF_IMMUTABLE | stat.UF_APPEND | stat.SF_APPEND
        protected = (source.st_flags | os.fstat(fd).st_flags) & flags
        require(
            not protected and (source.st_mode & 0o222) and os.access(".", os.W_OK | os.X_OK, dir_fd=fd),
            "Protected file or folder: " + f["rel"] + ". Use Copy to keep originals.",
        )


def _visible_entries(dir_fd):
    return [n for n in os.listdir(dir_fd) if not n.startswith(".")]


def _open_stage(v, parent_rel):
    fd = os.open(v["path"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    staging = "MC-Recovery-" + uuid.uuid4().hex
    made = False
    try:
        if parent_rel and parent_rel != ".":
            for part in parent_rel.split("/"):
                n = os.open(leaf(part), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = n
        require(os.fstat(fd).st_dev == v["dev"], "Unexpected cleanup parent")
        os.mkdir(staging, 0o700, dir_fd=fd)
        made = True
        stagefd = os.open(staging, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            require(
                os.fstat(stagefd).st_dev == v["dev"] and not _visible_entries(stagefd),
                "Unexpected cleanup directory",
            )
        except Exception:
            os.close(stagefd)
            raise
        return fd, staging, stagefd
    except Exception:
        if made:
            try:
                os.rmdir(staging, dir_fd=fd)
            except OSError:
                pass
        os.close(fd)
        raise


def _close_stage(fd, staging, stagefd):
    empty = False
    try:
        try:
            if not _visible_entries(stagefd):
                for dot in os.listdir(stagefd):
                    try:
                        os.unlink(dot, dir_fd=stagefd)
                    except OSError:
                        pass
                empty = not os.listdir(stagefd)
        except OSError:
            empty = False
    finally:
        os.close(stagefd)
        try:
            if empty:
                os.rmdir(staging, dir_fd=fd)
        except OSError:
            pass
        os.close(fd)


def retire(v, f, log, live_check, stage=None):
    """Claim a source entry before unlinking. Never unlink at a reusable camera filename."""
    with parent(v, f) as (fd, name):
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as original:
            require(stamp(os.fstat(original.fileno())) == f["sig"], "Source changed before cleanup")
            # exFAT on macOS has no RENAME_EXCL. Use a fresh empty directory and
            # a random target, then compare the captured entry to the open file.
            owns_stage = stage is None
            if owns_stage:
                staging = "MC-Recovery-" + uuid.uuid4().hex
                os.mkdir(staging, 0o700, dir_fd=fd)
                stagefd = os.open(staging, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            else:
                staging, stagefd = stage
            leafname = uuid.uuid4().hex + "-" + name if len(name.encode()) < 200 else uuid.uuid4().hex
            location = str(Path(f["rel"]).parent / staging / leafname)
            record(log, claim=f["rel"], recovery=location)
            moved = False
            try:
                require(
                    os.fstat(stagefd).st_dev == v["dev"] and not _visible_entries(stagefd),
                    "Unexpected cleanup directory",
                )
                require(
                    stamp(os.stat(name, dir_fd=fd, follow_symlinks=False)) == f["sig"],
                    "Original changed before removal",
                )
                os.rename(name, leafname, src_dir_fd=fd, dst_dir_fd=stagefd)
                moved = True
                captured = stamp(os.stat(leafname, dir_fd=stagefd, follow_symlinks=False))
                require(
                    captured[:4] == f["sig"][:4] and stamp(os.fstat(original.fileno())) == captured,
                    "File changed during removal",
                )
                live_check()
                require(
                    stamp(os.stat(leafname, dir_fd=stagefd, follow_symlinks=False)) == captured,
                    "File changed during removal",
                )
                os.unlink(leafname, dir_fd=stagefd)
                moved = False
            except Exception as exc:
                if moved:
                    raise Problem(f"{exc}. File preserved on the device in {location}") from exc
                raise
            finally:
                if owns_stage:
                    if not moved:
                        _close_stage(os.dup(fd), staging, stagefd)
                    else:
                        os.close(stagefd)


def _bottleneck_label(stats):
    cw = stats.get("card_waits", 0)
    nw = stats.get("net_waits", 0)
    if cw + nw < 3:
        return ""
    if cw > nw * 1.5:
        return "card"
    if nw > cw * 1.5:
        return "network"
    return ""


def transfer(doc, mode, move, s, receipt, authorize, timeout=480):
    transfer_start = time.monotonic()
    v = doc["vol"]
    checkpoint(v)
    require(mode in ("photo", "video", "both"), "Invalid media type")
    require(v.get("uuid") or not move, "Drive has no stable identifier. Choose Copy instead.")
    groups = [g for g in doc["groups"] if mode == "both" or g["kind"] == mode]
    require(groups and (not move or v["writable"]), "No eligible files or read-only storage")
    entries, bad = check_entries(doc)
    files = list(walkgroups(groups))
    require(
        len(files) == len({(f["sig"][0], f["sig"][1]) for f in files}),
        "Two source files have the same identity",
    )
    if move:
        for f in files:
            removable(v, f)
    s.call("lock")
    makeplan(doc, groups, s)
    copies = [f for f in files if not f["exists"]]
    require(
        len(copies) == len({f["dest"].casefold() for f in copies}), "Two new files share a destination"
    )
    prepare = os.getenv("MC_PREPARE", "")
    skip_dir = Path.home() / "Library/Application Support/Move & Copy/Lightroom/skip"
    if prepare == "0":
        skip_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    copied_bytes = sum(f["sig"][2] for f in copies)
    meter = Meter(copied_bytes, "Copying")
    meter.file_count = len(copies)
    io_stats = {"card_waits": 0, "net_waits": 0}
    if type(s) is Server:
        s._stats = io_stats
    with open(receipt, "x", encoding="utf8") as log:
        record(
            log,
            device=v["name"],
            model=doc.get("model", ""),
            library=REMOTE, sorted=SORTED, clips=CLIPS, prepare=prepare,
            server=server_name(),
            operation="Move" if move else "Copy",
            selection=mode,
            count=len(files),
        )
        extra = None
        if type(s) is Server and len(copies) >= 4:
            try:
                extra = Server()
                extra._stats = io_stats
            except Exception:
                extra = None
        if extra is not None:
            idx_lock = threading.Lock()
            log_lock = threading.Lock()
            next_idx = [0]
            uploaded_count = [0]
            active_workers = [2]
            abort_event = threading.Event()
            error_box = []

            def upload_worker(srv):
                try:
                    while not abort_event.is_set():
                        with idx_lock:
                            if next_idx[0] >= len(copies):
                                return
                            idx = next_idx[0]
                            f = copies[idx]
                            next_idx[0] += 1
                        with meter.lock:
                            meter.name = display(f)
                            meter.path = f["dest"].rsplit("/", 1)[0] + "/"
                            meter.file_index = idx + 1
                            meter.bottleneck = _bottleneck_label(io_stats)
                        meter.report(force=True)
                        f["hash"] = srv.upload(v, f, f["dest"], meter.report)
                        if prepare == "0" and f["dest"].startswith(INBOX + "/"):
                            (skip_dir / (str(f["sig"][2]) + "-" + f["hash"])).touch(mode=0o600)
                        with log_lock:
                            uploaded_count[0] += 1
                            do_sync = (uploaded_count[0] % 16 == 0) or (uploaded_count[0] == len(copies))
                            record(log, sync=do_sync, uploaded=f["dest"], sha256=f["hash"])
                        wait_for_resume(meter, abort_event=abort_event, active_workers=active_workers)
                except Exception as exc:
                    with log_lock:
                        error_box.append(exc)
                    abort_event.set()
                finally:
                    with meter.lock:
                        active_workers[0] = max(0, active_workers[0] - 1)
                        if (
                            paused
                            and not abort_event.is_set()
                            and active_workers[0] > 0
                            and meter.pause_waiters >= active_workers[0]
                            and not meter.paused_active
                        ):
                            meter.paused_active = True
                            meter.pause_start = time.monotonic()
                            emit(
                                event="progress",
                                phase="Paused",
                                fraction=meter.done / max(1, meter.total),
                                bytes=meter.done,
                                total=meter.total,
                            )

            with extra:
                t1 = threading.Thread(target=upload_worker, args=(s,), daemon=True)
                t2 = threading.Thread(target=upload_worker, args=(extra,), daemon=True)
                t1.start()
                t2.start()
                t1.join()
                t2.join()
            if error_box:
                raise error_box[0]
        else:
            for idx, f in enumerate(copies, 1):
                with meter.lock:
                    meter.name = display(f)
                    meter.path = f["dest"].rsplit("/", 1)[0] + "/"
                    meter.file_index = idx
                    meter.bottleneck = _bottleneck_label(io_stats)
                meter.report(force=True)
                f["hash"] = s.upload(v, f, f["dest"], meter.report)
                if prepare == "0" and f["dest"].startswith(INBOX + "/"):
                    # Match only complete uploads by size and content, even after renames.
                    (skip_dir / (str(f["sig"][2]) + "-" + f["hash"])).touch(mode=0o600)
                record(log, sync=(idx % 16 == 0 or idx == len(copies)), uploaded=f["dest"], sha256=f["hash"])
                wait_for_resume(meter)

        sorted_photos(files, s, timeout)

        # Run Mac SD-card original recheck simultaneously with Tower NVMe verification on Move.
        recheck_abort = threading.Event()
        recheck_err = []
        recheck_thread = None
        recheck_meter = None
        if move:
            recheck_meter = Meter(sum(f["sig"][2] for f in files), "Rechecking originals", silent=True)

            def run_recheck():
                try:
                    checkpoint(v)
                    for f in files:
                        if recheck_abort.is_set():
                            return
                        with recheck_meter.lock:
                            recheck_meter.name = display(f)
                        recheck_meter.report(force=True)
                        h = readfile(
                            v,
                            f,
                            report=recheck_meter.report,
                            abort=recheck_abort,
                            nocache=True,
                        )
                        require(h == f["hash"], "Original changed. No files removed.")
                except Exception as exc:
                    if not recheck_abort.is_set():
                        recheck_err.append(exc)

            recheck_thread = threading.Thread(target=run_recheck, daemon=True)
            recheck_thread.start()

        checked = []
        verified_so_far = 0
        try:
            for batch in _byte_batches(files, lambda item: item["sig"][2]):
                first = batch[0]
                emit(
                    event="progress",
                    phase=f"Verifying on {server_name()}",
                    verified=verified_so_far,
                    count=len(files),
                    file=display(first),
                    path=first["dest"].rsplit("/", 1)[0] + "/",
                    fraction=verified_so_far / len(files),
                )
                hmap = s.call("hash_many", [f["dest"] for f in batch], True)
                for f in batch:
                    entry = hmap.get(f["dest"])
                    require(entry is not None, "Missing verified file: " + display(f))
                    h, meta = entry
                    require(h == f["hash"] and meta[2] == f["sig"][2], "Final checksum mismatch: " + display(f))
                    checked.append([f["dest"], meta])
                    verified_so_far += 1
                    record(
                        log,
                        sync=(verified_so_far % 16 == 0 or verified_so_far == len(files)),
                        verified=f["rel"],
                        path=f["dest"],
                        sha256=h,
                        existing=f["exists"],
                    )
        except Exception:
            recheck_abort.set()
            if recheck_thread is not None:
                recheck_thread.join()
            raise

        if move and recheck_thread is not None:
            if recheck_thread.is_alive():
                with recheck_meter.lock:
                    recheck_meter.silent = False
                recheck_meter.report(force=True)
            recheck_thread.join()
            if recheck_err:
                raise recheck_err[0]
            checkpoint(v)

        require(s.call("check", checked), "Library changed")
        removed = 0
        if move:
            checkpoint(v)
            for f in files:
                removable(v, f)
            record(log, allVerified=True)
            authorize()
            require(s.call("check", checked), f"Verification lost on {server_name()}")
            # Keep the clip discoverable if removal of its companions is interrupted.
            verify_map = {f["rel"]: item for f, item in zip(files, checked)}
            cleanup = [(f, g) for g in groups for f in reversed(g["files"])]
            stages = {}
            try:
                for step_idx, (f, g) in enumerate(cleanup):
                    if step_idx % 16 == 0:
                        slice_checks = []
                        seen_paths = set()
                        for _, g_s in cleanup[step_idx : step_idx + 16]:
                            for item in g_s["files"]:
                                pair = verify_map[item["rel"]]
                                if pair[0] not in seen_paths:
                                    seen_paths.add(pair[0])
                                    slice_checks.append(pair)
                        require(
                            s.call("check", slice_checks),
                            f"Verification lost on {server_name()}",
                        )
                    for entry in g["files"]:
                        if entry is f:
                            break
                        removable(v, entry)
                    removable(v, f)
                    n = display(f)
                    parent_rel = str(Path(f["rel"]).parent)
                    if parent_rel not in stages:
                        if len(stages) >= 32:
                            old_key = next(iter(stages))
                            _close_stage(*stages.pop(old_key))
                        stages[parent_rel] = _open_stage(v, parent_rel)
                    _, staging_name, stagefd = stages[parent_rel]

                    def live_check():
                        require(
                            s.call("check", [verify_map[item["rel"]] for item in g["files"]]),
                            f"Verification lost on {server_name()}",
                        )

                    retire(v, f, log, live_check, stage=(staging_name, stagefd))
                    removed += 1
                    record(log, sync=(removed % 16 == 0 or removed == len(files)), removed=f["rel"])
                    emit(
                        event="progress",
                        phase="Removing verified originals",
                        file=n,
                        fraction=removed / len(files),
                        removed=removed,
                    )
            finally:
                for pfd, sname, sfd in stages.values():
                    _close_stage(pfd, sname, sfd)
        elapsed_secs = round(time.monotonic() - transfer_start, 1)
        record(log, complete=True, removed=removed, bytes=copied_bytes, elapsed=elapsed_secs)
    if prepare == "1":
        requests = {}
        for g in groups:
            if g["kind"] == "photo":
                f = g["files"][0]
                relative = f["dest"].split("/", 1)[1]
                token = hashlib.sha256((relative + f["hash"]).encode()).hexdigest()
                requests[relative] = token
        if requests:
            try:
                directory = Path.home() / "Library/Application Support/Move & Copy/Lightroom/requests"
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                temp = directory / (Path(receipt).stem + ".tmp")
                temp.write_text(json.dumps(requests))
                temp.replace(temp.with_suffix(".json"))
            except OSError:
                # The transfer has already completed. Preserve its successful receipt.
                pass
    # Return the next review only after a successful receipt. Failed or interrupted
    # transfers cannot reuse a plan that might now be only partly accurate.
    if move:
        for f in files:
            del entries[f["rel"].casefold()]
        doc["fingerprint"] = fingerprint(entries, bad)
        doc["groups"] = [g for g in doc["groups"] if mode != "both" and g["kind"] != mode]
    else:
        for f in files:
            f["exists"] = True
    return dict(
        event="done",
        doc=doc,
        removed=removed,
        count=len(files),
        new=len(copies),
        existing=len(files) - len(copies),
        bytes=copied_bytes,
        elapsed=elapsed_secs,
        photos=sorted({g["files"][0]["dest"] for g in groups if g["kind"] == "photo"}),
        videos=sum(g["kind"] == "video" for g in groups),
        folders=sorted(set(str(Path(f["dest"]).parent) for f in files)),
        receipt=str(receipt),
    )


def authorize():
    emit(event="commit")
    require(sys.stdin.readline().strip() == "commit", "Cancelled before cleanup")


def main():
    cmd = sys.argv[1]
    if cmd == "self-test":
        version = subprocess.check_output(
            ["/usr/bin/perl", EXIFTOOL, "-config", "", "-ver"],
            env={"PATH": "/usr/bin:/bin"}, text=True, timeout=15
        ).strip()
        require(version == "13.68", "Unexpected ExifTool version")
        require(sys.version_info[:3] == (3, 14, 11) and sys.flags.isolated, "Unexpected Python")
        require(hashlib.sha256(b"test").hexdigest().startswith("9f86d081"), "SHA-256 failed")
        require(ET.fromstring("<ok/>").tag == "ok", "XML parser failed")
        require(plistlib.loads(plistlib.dumps({"ok": True}))["ok"], "Plist parser failed")
        emit(event="self-test", python=sys.version.split()[0], exiftool=version)
        return
    if cmd in ("probe", "identify"):
        try:
            v = volume(sys.argv[2], inspect=True) if cmd == "identify" else volume(sys.argv[2])
        except Exception:
            return
        emit(event="device", vol=v)
        return
    if cmd == "health":
        with Server() as s:
            ok = s.call("ping")
            sp = s.call("space") if ok else {"free": 0, "total": 0}
            emit(event="health", reachable=ok, free=sp.get("free", 0), total=sp.get("total", 0))
        return
    obj = json.loads(sys.stdin.readline())
    if cmd == "eject":
        checkpoint(obj)
        require(obj.get("card") and re.fullmatch(r"disk[0-9]+(?:s[0-9]+)?",obj["node"]),
                "Use Finder to eject this drive.")
        subprocess.run(["/usr/sbin/diskutil", "eject", obj["node"]], check=True,
                       stdout=subprocess.DEVNULL, timeout=30)
        emit(event="ejected")
        return
    if cmd == "scan":
        checkpoint(obj)
        emit(event="scan", doc=scan(obj))
        return
    if cmd == "check-videos":
        checkpoint(obj["vol"])
        check_entries(obj)
        emit(event="scan", doc=_check_all(obj))
        return
    require(cmd in ("move", "copy"), "Unknown action")
    minutes = int(os.getenv("MC_SORT_MINUTES", "8"))
    require(1 <= minutes <= 120, "Invalid sorter wait time")
    require(cmd != "move" or os.getenv("MC_COPY_ONLY") != "1", "Move is disabled in Settings.")
    signal.signal(signal.SIGUSR1, set_pause)
    signal.signal(signal.SIGUSR2, set_pause)
    receipt = logpath()
    emit(event="receipt", receipt=str(receipt))
    with Server() as s:
        emit(**transfer(obj, sys.argv[2], cmd == "move", s, receipt, authorize, timeout=minutes * 60))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Exception as e:
        emit(event="error", message=str(e) or type(e).__name__)
        sys.exit(1)
