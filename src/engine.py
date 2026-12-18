"""Move & Copy. The UI supplies a scan snapshot on stdin after an explicit action."""

import contextlib
import copy
import signal
import datetime as dt
import hashlib
import json
import os
import plistlib
import re
import shlex
import stat
import subprocess
import sys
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


class Problem(Exception):
    pass


def require(x, msg):
    if not x:
        raise Problem(msg)


def emit(**kw):
    print(json.dumps(kw, ensure_ascii=True), flush=True)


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


def readfile(vol, f, write=None, report=None):
    h = hashlib.sha256()
    with parent(vol, f) as (fd, name):
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as data:
            require(stamp(os.fstat(data.fileno())) == f["sig"], "Changed source")
            left = f["sig"][2]
            while left:
                buf = data.read(min(left, 1024 * 1024))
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
        *(["-p", PORT] if PORT else []),
        HOST,
        "cd "
        + shlex.quote(REMOTE)
        + " || exit 1; if [ \"$(id -u)\" = 0 ]; then set -- /usr/bin/setpriv --reuid=nobody --regid=users --clear-groups; else set --; fi; "
        + 'exec "$@" /usr/bin/python3 -I -B -c '
        + shlex.join([script, INBOX, SORTED, CLIPS]),
    ]


def deadline(signum, frame):
    raise Problem(f"No response from {server_name()}. Check the connection and rescan before retrying.")


class Server:
    def __init__(self):
        self.process = subprocess.Popen(
            servercmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None
        )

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

    def reply(self):
        signal.signal(signal.SIGALRM, deadline)
        signal.alarm(600)
        try:
            result = self.process.stdout.readline()
        finally:
            signal.alarm(0)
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
        h = readfile(vol, f, self.process.stdin.write, tick)
        if f.get("hash"):
            require(h == f["hash"], "Source changed during upload")
        self.process.stdin.write(h.encode() + b"\n")
        self.process.stdin.flush()
        require(self.reply() == h, "Upload verification failed")
        return h


def metadata(paths):
    require(EXIFTOOL.is_file(), "Bundled ExifTool is missing. Reinstall Move & Copy.")
    tags = [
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
    for i in range(0, len(paths), 40):
        group = paths[i : i + 40]
        args = (
            ["/usr/bin/perl", EXIFTOOL, "-config", "", "-j", "-G1", "-api", "LargeFileSupport=1"]
            + ["-" + t for t in tags]
            + group
        )
        r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=240, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
        for item in json.loads(r.stdout):
            yield item["SourceFile"], item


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
    candidates = []
    members = defaultdict(list)
    handled = set()
    blocked = set()
    for key, f in allfiles.items():
        p = Path(key)
        if ext(p) in VIDEO:
            candidates.append(key)
    for k in candidates:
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
            candidates.append(key)
    output = []
    model = ""
    for i in range(0, len(candidates), 40):
        keys = candidates[i : i + 40]
        emit(event="progress", phase="Reading capture dates", file="", fraction=i / len(candidates))
        data = dict(metadata([str(root / allfiles[k]["rel"]) for k in keys]))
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


def found(server, index, v, f, kind, progress=None):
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
        return None
    f["hash"] = readfile(v, f, report=progress)
    for p in sorted(opts, key=lambda p: Path(p).name != display(f)):
        if server.call("hash", p)[0] == f["hash"]:
            return p
    return None


def plan_videos(doc, server):
    videos = [g for g in doc["groups"] if g["kind"] == "video"]
    if not videos:
        return
    ix = server.call("index", [g["files"][0]["sig"][2] for g in videos])
    taken = set()
    for i, g in enumerate(videos):
        f = g["files"][0]
        emit(
            event="progress",
            phase=f"Checking videos on {server_name()}",
            file=display(f),
            fraction=i / len(videos),
        )
        exists = found(server, ix, doc["vol"], f, "video")
        if exists:
            g["day"] = exists.split("/")[1]
        for j, item in enumerate(g["files"]):
            dest = target(g) + "/" + leaf(display(item))
            if j == 0 and exists:
                dest = exists
            require(dest.casefold() not in taken, "Two clips use the same destination. Review " + dest)
            taken.add(dest.casefold())
            item["dest"] = dest
            if j == 0 and exists:
                item["exists"] = True
            elif server.call("exists", dest):
                item["hash"] = readfile(doc["vol"], item)
                require(
                    server.call("hash", dest)[0] == item["hash"],
                    "Different file already at " + dest + ". No replacement was made.",
                )
                item["exists"] = True
            else:
                item["exists"] = False


def check_videos(doc):
    if not any(g["kind"] == "video" for g in doc["groups"]):
        return doc
    doc.pop("videoError", None)
    # Do not keep a half-planned destination or hash when the server goes offline.
    plan = dict(doc, groups=copy.deepcopy([g for g in doc["groups"] if g["kind"] == "video"]))
    try:
        with Server() as server:
            server.call("ping")
            plan_videos(plan, server)
    except Exception as e:
        doc["videoError"] = str(e) or f"Could not check videos on {server_name()}."
    else:
        planned = iter(plan["groups"])
        doc["groups"] = [next(planned) if g["kind"] == "video" else g for g in doc["groups"]]
    return doc


def check_photos(doc):
    photos = [g["files"][0] for g in doc["groups"] if g["kind"] == "photo"]
    if not photos:
        return doc
    # This is a preview only. makeplan repeats the lookup under the transfer lock.
    doc.pop("photoError", None)
    try:
        with Server() as server:
            index = server.call("index", [f["sig"][2] for f in photos])
            for i, f in enumerate(photos):
                emit(event="progress", phase=f"Checking photos on {server_name()}",
                     file=display(f), fraction=i / len(photos))
                path = found(server, index, doc["vol"], f, "photo")
                f["exists"] = bool(path)
                if path:
                    f["dest"] = path
                else:
                    f.pop("dest", None)
    except Exception as exc:
        doc["photoError"] = str(exc) or "Photo matches unavailable."
        for f in photos:
            f.pop("exists", None)
            f.pop("dest", None)
    return doc


def scan(vol):
    return check_photos(check_videos(inventory(vol)))


# Pause at a file boundary, never while the server has a partial file.
paused = False


def set_pause(signum, frame):
    global paused
    paused = signum == signal.SIGUSR1


def wait_for_resume(meter):
    if not paused:
        return
    start = time.monotonic()
    emit(event="progress", phase="Paused", fraction=meter.done / max(1, meter.total),
         bytes=meter.done, total=meter.total)
    while paused:
        time.sleep(0.15)
    delay = time.monotonic() - start
    meter.start += delay
    meter.last += delay


class Meter:
    def __init__(self, total, phase):
        self.total = total
        self.phase = phase
        self.done = 0
        self.start = time.monotonic()
        self.last = self.start
        self.old = 0
        self.name = ""
        self.path = ""

    def report(self, n=0, force=False):
        self.done += n
        now = time.monotonic()
        if force or now - self.last > 0.45:
            dt = now - self.last
            speed = (self.done - self.old) / dt if dt > 0.01 else 0
            eta = (self.total - self.done) * (now - self.start) / self.done if self.done else 0
            emit(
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
            if dt > 0.45:
                self.old = self.done
                self.last = now


def checkpoint(v):
    require(volume(v["path"]) == v, "The device changed. Reconnect it and scan again.")


def makeplan(doc, groups, s):
    v = doc["vol"]
    photos = [g for g in groups if g["kind"] == "photo"]
    if any(g["kind"] == "video" for g in groups):
        require(not doc.get("videoError"), doc.get("videoError"))
    ix = s.call("index", [g["files"][0]["sig"][2] for g in photos]) if photos else {}
    pending = {}
    seen = set()
    for i, g in enumerate(groups):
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
                    require(
                        f.get("hash") and s.call("hash", f["dest"])[0] == f["hash"],
                        f"Video changed on {server_name()}. Scan again.",
                    )
                else:
                    require(not s.call("exists", f["dest"]), "Destination changed. Scan again.")
                continue
            emit(
                event="progress",
                phase="Checking existing photos",
                file=display(f),
                fraction=i / len(groups),
            )
            p = found(s, ix, v, f, "photo")
            if p:
                f.update(exists=True, dest=p)
                continue
            require(not f.get("exists"), "A verified photo is no longer on the server. Scan again.")
            name = leaf(display(f))
            dest = INBOX + "/" + name
            if dest.casefold() in pending or s.call("exists", dest):
                raise Problem("Another file uses " + dest + ". Wait for sorting, then rescan.")
            pending[dest.casefold()] = True
            f.update(exists=False, dest=dest)


def sorted_photos(files, s, timeout=480):
    remain = [f for f in files if f["dest"].startswith(INBOX + "/")]
    total = len(remain)
    end = time.monotonic() + timeout
    while remain:
        emit(
            event="progress",
            phase=f"Waiting for photo sorting on {server_name()}",
            file=display(remain[0]),
            fraction=1 - len(remain) / total,
        )
        index = s.call("index", list({f["sig"][2] for f in remain}))
        for f in list(remain):
            for p in index.get(str(f["sig"][2]), []):
                if not sorted_photo(p):
                    continue
                if s.call("hash", p)[0] == f["hash"]:
                    f["dest"] = p
                    remain.remove(f)
                    break
        if remain:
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


def record(log, **obj):
    log.write(json.dumps(obj, ensure_ascii=True) + "\n")
    log.flush()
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


def retire(v, f, log, live_check):
    """Claim a source entry before unlinking. Never unlink at a reusable camera filename."""
    with parent(v, f) as (fd, name):
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as original:
            require(stamp(os.fstat(original.fileno())) == f["sig"], "Source changed before cleanup")
            # exFAT on macOS has no RENAME_EXCL. Use a fresh empty directory and
            # a random target, then compare the captured entry to the open file.
            staging = "MC-Recovery-" + uuid.uuid4().hex
            leafname = uuid.uuid4().hex + "-" + name if len(name.encode()) < 200 else uuid.uuid4().hex
            location = str(Path(f["rel"]).parent / staging / leafname)
            record(log, claim=f["rel"], recovery=location)
            os.mkdir(staging, 0o700, dir_fd=fd)
            stagefd = os.open(staging, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            moved = False
            try:
                require(
                    os.fstat(stagefd).st_dev == v["dev"] and not os.listdir(stagefd),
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
                os.close(stagefd)
                if not moved:
                    os.rmdir(staging, dir_fd=fd)


def transfer(doc, mode, move, s, receipt, authorize, timeout=480):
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
    meter = Meter(sum(f["sig"][2] for f in copies), "Copying")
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
        for f in copies:
            meter.name = display(f)
            meter.path = f["dest"].rsplit("/", 1)[0] + "/"
            meter.report(force=True)
            f["hash"] = s.upload(v, f, f["dest"], meter.report)
            if prepare == "0" and f["dest"].startswith(INBOX + "/"):
                # Match only complete uploads by size and content, even after renames.
                (skip_dir / (str(f["sig"][2]) + "-" + f["hash"])).touch(mode=0o600)
            record(log, uploaded=f["dest"], sha256=f["hash"])
            wait_for_resume(meter)
        sorted_photos(files, s, timeout)
        checked = []
        for i, f in enumerate(files):
            emit(
                event="progress",
                phase=f"Verifying on {server_name()}", verified=i, count=len(files),
                file=display(f),
                path=f["dest"].rsplit("/", 1)[0] + "/",
                fraction=i / len(files),
            )
            h, meta = s.call("hash", f["dest"])
            require(h == f["hash"] and meta[2] == f["sig"][2], "Final checksum mismatch: " + display(f))
            checked.append([f["dest"], meta])
            record(log, verified=f["rel"], path=f["dest"], sha256=h, existing=f["exists"])
        if move:
            checkpoint(v)
            meter = Meter(sum(f["sig"][2] for f in files), "Rechecking originals")
            for f in files:
                meter.name = display(f)
                meter.report(force=True)
                require(
                    readfile(v, f, report=meter.report) == f["hash"],
                    "Original changed. No files removed.",
                )
        require(s.call("check", checked), "Library changed")
        removed = 0
        if move:
            checkpoint(v)
            for f in files:
                removable(v, f)
            record(log, allVerified=True)
            authorize()
            # Keep the clip discoverable if removal of its companions is interrupted.
            verify_map = {f["rel"]: item for f, item in zip(files, checked)}
            cleanup = [(f, g) for g in groups for f in reversed(g["files"])]
            for f, g in cleanup:
                require(
                    s.call("check", [verify_map[item["rel"]] for item in g["files"]]),
                    f"Verification lost on {server_name()}",
                )
                for entry in g["files"]:
                    if entry is f:
                        break
                    removable(v, entry)
                removable(v, f)
                n = display(f)

                def live_check():
                    require(
                        s.call("check", [verify_map[item["rel"]] for item in g["files"]]),
                        f"Verification lost on {server_name()}",
                    )

                retire(v, f, log, live_check)
                removed += 1
                record(log, removed=f["rel"])
                emit(
                    event="progress",
                    phase="Removing verified originals",
                    file=n,
                    fraction=removed / len(files),
                    removed=removed,
                )
        record(log, complete=True, removed=removed)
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
            emit(event="health", reachable=s.call("ping"))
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
        emit(event="scan", doc=check_photos(check_videos(obj)))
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
