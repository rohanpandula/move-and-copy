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
import struct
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


_CAMERA_USB_VENDORS = {
    0x054C,  # Sony
    0x04B0,  # Nikon
    0x04A9,  # Canon
    0x04CB,  # Fujifilm
    0x1A98,  # Leica
    0x04DA,  # Panasonic
    0x07B4,  # OM Digital / Olympus
    0x05CA,  # Ricoh / Pentax
    0x22B8,  # Hasselblad
    0x1F3A,  # Sigma
    0x064F,  # Phase One
    0x2CA3,  # DJI
    0x2672,  # GoPro
    0x2E1A,  # Insta360
}
_GENERIC_USB_PRODUCTS = {
    "dsc",
    "mass storage",
    "mass storage device",
    "usb storage",
    "card reader",
    "sd card reader",
    "usb card reader",
    "portable ssd",
    "usb mass storage",
    "generic storage",
    "storage device",
}


def _parse_usb_storage_tree(tree):
    """Map BSD disk names to their deepest (nearest-ancestor) IOUSBHostDevice identity."""
    entries = {}
    group_luns = defaultdict(set)
    group_whole_disks = defaultdict(set)

    def walk(node, active_usb=None, lun=None, dev_product=""):
        if isinstance(node, list):
            for ch in node:
                walk(ch, active_usb, lun, dev_product)
            return
        if not isinstance(node, dict):
            return
        is_usb_device = (
            node.get("IOObjectClass") == "IOUSBHostDevice"
            or (
                "IOObjectClass" not in node
                and "idVendor" in node
                and "idProduct" in node
                and "bInterfaceClass" not in node
            )
        )
        if is_usb_device and "idVendor" in node and "idProduct" in node:
            vendor_id = int(node.get("idVendor") or 0)
            product_id = int(node.get("idProduct") or 0)
            vendor = str(node.get("USB Vendor Name") or node.get("kUSBVendorString") or "").strip()
            product = str(node.get("USB Product Name") or node.get("kUSBProductString") or "").strip()
            serial_raw = str(node.get("USB Serial Number") or node.get("kUSBSerialNumberString") or "").strip()
            loc_id = node.get("locationID")
            serial_or_loc = (
                serial_raw if serial_raw and serial_raw.strip("0") else str(loc_id if loc_id is not None else "")
            )
            usb_key = (
                f"usb:{vendor_id:04x}:{product_id:04x}:{serial_or_loc}:{loc_id}"
                if (serial_raw and serial_raw.strip("0") and loc_id is not None)
                else f"usb:{vendor_id:04x}:{product_id:04x}:{serial_or_loc}"
            )
            active_usb = dict(
                usb_id=usb_key,
                vendor=vendor,
                product=product,
                serial=serial_raw,
                id_vendor=vendor_id,
                id_product=product_id,
            )
            # Reset storage-level attributes beneath a new USB device node.
            lun = None
            dev_product = ""
        pc = node.get("Protocol Characteristics")
        if isinstance(pc, dict) and "SCSI Logical Unit Number" in pc:
            lun = int(pc["SCSI Logical Unit Number"])
        dc = node.get("Device Characteristics")
        if isinstance(dc, dict) and dc.get("Product Name"):
            dev_product = str(dc["Product Name"]).strip()
        bsd = node.get("BSD Name")
        if isinstance(bsd, str) and bsd.startswith("disk") and active_usb is not None:
            usb_id = active_usb["usb_id"]
            if lun is not None:
                group_luns[usb_id].add(lun)
            m = re.match(r"^(disk[0-9]+)", bsd)
            if m:
                group_whole_disks[usb_id].add(m.group(1))
            is_cam = (active_usb["id_vendor"] in _CAMERA_USB_VENDORS) or (
                dev_product.strip().lower() == "dsc"
            )
            entries[bsd] = dict(
                usb_id=usb_id,
                vendor=active_usb["vendor"],
                product=active_usb["product"],
                serial=active_usb["serial"],
                lun=lun if lun is not None else 0,
                is_camera_usb=is_cam,
            )
        for ch in node.get("IORegistryEntryChildren", []):
            walk(ch, active_usb, lun, dev_product)

    walk(tree)
    for bsd, info in entries.items():
        uid = info["usb_id"]
        info["luns"] = sorted(group_luns[uid])
        info["whole_disks"] = sorted(group_whole_disks[uid])
    return entries


def _usb_storage_map(strict=False):
    try:
        raw = subprocess.check_output(
            ["/usr/sbin/ioreg", "-r", "-c", "IOUSBHostDevice", "-l", "-a", "-w0"],
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        return _parse_usb_storage_tree(plistlib.loads(raw))
    except Exception:
        if strict:
            raise
        return {}


def _sibling_mounted_volumes(whole):
    """Return list of (mount_point, vol_name) for mounted partitions on whole disk, or None if unreadable."""
    try:
        info = disk("list", whole)
    except Exception:
        return None
    out = []
    for disk_entry in info.get("AllDisksAndPartitions", []):
        mp = disk_entry.get("MountPoint") or ""
        if mp:
            out.append((mp, str(disk_entry.get("VolumeName") or "")))
        for part in disk_entry.get("Partitions", []) + disk_entry.get("APFSVolumes", []):
            pmp = part.get("MountPoint") or ""
            if pmp:
                out.append((pmp, str(part.get("VolumeName") or "")))
    return out


def _peek_camera_model(root):
    """Best-effort fast camera model lookup from newest DCIM photo or Sony M01.XML."""
    try:
        dcim = root / "DCIM"
        if dcim.is_dir() and not dcim.is_symlink():
            subdirs = []
            for entry in os.scandir(dcim):
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
                    continue
                try:
                    subdirs.append((entry.stat(follow_symlinks=False).st_mtime_ns, Path(entry.path)))
                except OSError:
                    continue
            subdirs.sort(key=lambda item: item[0], reverse=True)
            for _, folder in subdirs[:3]:
                candidates = []
                for entry in os.scandir(folder):
                    if entry.name.startswith(".") or not entry.is_file(follow_symlinks=False):
                        continue
                    p = Path(entry.path)
                    if ext(p) in PHOTO:
                        try:
                            candidates.append((entry.stat(follow_symlinks=False).st_mtime_ns, p))
                        except OSError:
                            continue
                candidates.sort(key=lambda item: item[0], reverse=True)
                for _, p in candidates[:3]:
                    parsed = fast_photo_meta(p)
                    if parsed:
                        model = field(parsed, "Model").strip()
                        if model:
                            return model
    except Exception:
        pass
    try:
        clip_dir = root / "PRIVATE" / "M4ROOT" / "CLIP"
        if clip_dir.is_dir() and not clip_dir.is_symlink():
            xmls = []
            for entry in os.scandir(clip_dir):
                if entry.name.startswith(".") or not entry.is_file(follow_symlinks=False):
                    continue
                if entry.name.lower().endswith("m01.xml"):
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if 0 < st.st_size <= 1024 * 1024:
                            xmls.append((st.st_mtime_ns, Path(entry.path)))
                    except OSError:
                        continue
            xmls.sort(key=lambda item: item[0], reverse=True)
            for _, xp in xmls[:2]:
                raw = xp.read_bytes()
                if b"<!DOCTYPE" in raw.upper():
                    continue
                tree = ET.fromstring(raw)
                if not tree.tag.endswith("NonRealTimeMeta"):
                    continue
                for el in tree.iter():
                    if el.tag.split("}")[-1] == "Device":
                        model = str(el.attrib.get("modelName", "")).strip()
                        if model:
                            return model
    except Exception:
        pass
    return ""


def _count_expected_camera_slots(usb_info, inventory):
    whole_disks = set(usb_info.get("whole_disks") or [])
    if not whole_disks:
        return 1
    count = 0
    for p in inventory:
        if p.get("DeviceIdentifier") not in whole_disks:
            continue
        parts = p.get("Partitions") or []
        if any(
            str(part.get("VolumeName") or "").upper() != "PMHOME"
            and int(part.get("Size") or 0) > 100 * 1024 * 1024
            for part in parts
        ):
            count += 1
    return max(1, count)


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
    usb_map = _usb_storage_map()
    usb_info = usb_map.get(d["DeviceIdentifier"]) or usb_map.get(d.get("ParentWholeDisk") or "")
    camera = ""
    if usb_info and usb_info.get("is_camera_usb"):
        prod = str(usb_info.get("product") or "").strip()
        if prod and prod.lower() not in _GENERIC_USB_PRODUCTS:
            camera = prod
    if not camera and (
        card
        or ((root / "DCIM").is_dir() and not (root / "DCIM").is_symlink())
        or ((root / "PRIVATE").is_dir() and not (root / "PRIVATE").is_symlink())
    ):
        camera = _peek_camera_model(root)
    if card and usb_info and usb_info.get("is_camera_usb"):
        usb_group = usb_info["usb_id"]
        lun = int(usb_info.get("lun") or 0)
        expected_slots = _count_expected_camera_slots(usb_info, inventory)
    else:
        usb_group = ""
        lun = 0
        expected_slots = 1
    return dict(
        path=path,
        card=bool(card),
        uuid=identity,
        node=d["DeviceIdentifier"],
        dev=root.stat().st_dev,
        writable=bool(identity and d.get("WritableVolume", d.get("Writable"))),
        name=d.get("VolumeName") or root.name,
        camera=camera,
        usb_group=usb_group,
        lun=lun,
        expected_slots=expected_slots,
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


def _slots(v):
    slots = v.get("slots")
    return slots if isinstance(slots, list) and slots else [v]


def _is_multi(v):
    return isinstance(v.get("slots"), list) and len(v["slots"]) > 1


def _slot_for(v, f):
    slots = _slots(v)
    idx = f.get("slot")
    if isinstance(idx, int) and 0 <= idx < len(slots):
        return slots[idx]
    return slots[0]


def _disk_rel(f):
    return f.get("disk_rel") or f["rel"]


def _file_path(v, f):
    return Path(_slot_for(v, f)["path"]) / _disk_rel(f)


@contextlib.contextmanager
def parent(vol, f):
    slot = _slot_for(vol, f)
    parts = _disk_rel(f).split("/")
    fd = os.open(slot["path"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for p in parts[:-1]:
            n = os.open(leaf(p), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = n
        name = leaf(parts[-1])
        require(
            os.fstat(fd).st_dev == slot["dev"] == f["sig"][0]
            and stamp(os.stat(name, dir_fd=fd, follow_symlinks=False)) == f["sig"],
            "Source changed: " + name,
        )
        yield fd, name
    finally:
        os.close(fd)


try:
    import _mc_sha256

    _sha256 = _mc_sha256.sha256
except ImportError:
    _sha256 = hashlib.sha256


def quickread(vol, f):
    size = f["sig"][2]
    h = _sha256(str(size).encode("ascii") + b":")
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


class _QuickAccumulator:
    """Compute the exact 192 KB quick fingerprint from streamed chunks with zero extra I/O."""

    def __init__(self, total):
        self.total = total
        self.pos = 0
        if total <= QUICK_CHUNK * 3:
            self.small = True
            self.h = _sha256(str(total).encode("ascii") + b":")
        else:
            self.small = False
            mid = (total - QUICK_CHUNK) // 2
            self.ranges = ((0, QUICK_CHUNK), (mid, mid + QUICK_CHUNK), (total - QUICK_CHUNK, total))
            self.parts = [bytearray(), bytearray(), bytearray()]

    def update(self, buf):
        n = len(buf)
        if self.small:
            self.h.update(buf)
        else:
            start = self.pos
            end = start + n
            for idx, (r_start, r_end) in enumerate(self.ranges):
                lo = start if start > r_start else r_start
                hi = end if end < r_end else r_end
                if lo < hi:
                    self.parts[idx].extend(buf[lo - start : hi - start])
        self.pos += n

    def hexdigest(self):
        if self.pos != self.total:
            return ""
        if self.small:
            return self.h.hexdigest()
        h = _sha256(str(self.total).encode("ascii") + b":")
        for part in self.parts:
            if len(part) != QUICK_CHUNK:
                return ""
            h.update(part)
        return h.hexdigest()


_STATS_LOCK = threading.Lock()


def readfile(vol, f, write=None, report=None, abort=None, nocache=False, stats=None, capture_quick=False):
    h = _sha256()
    total = f["sig"][2]
    q_acc = _QuickAccumulator(total) if capture_quick and not f.get("quick") else None
    with parent(vol, f) as (fd, name):
        raw_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        if nocache and sys.platform == "darwin":
            try:
                fcntl.fcntl(raw_fd, F_NOCACHE, 1)
            except OSError:
                pass
        with os.fdopen(raw_fd, "rb") as data:
            require(stamp(os.fstat(data.fileno())) == f["sig"], "Changed source")
            if total > CHUNK:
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
                                        with _STATS_LOCK:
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
                                with _STATS_LOCK:
                                    stats["card_waits"] = stats.get("card_waits", 0) + 1
                            continue
                        if item is sentinel:
                            break
                        h.update(item)
                        if q_acc is not None:
                            q_acc.update(item)
                        if write is not None:
                            write(item)
                        if report:
                            report(len(item))
                        consumed += len(item)
                    if errors:
                        raise errors[0]
                    require(consumed == total, "Unexpected end of file: " + name)
                finally:
                    stop.set()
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
                    if q_acc is not None:
                        q_acc.update(buf)
                    if write:
                        write(buf)
                    if report:
                        report(len(buf))
                    left -= len(buf)
            require(stamp(os.fstat(data.fileno())) == f["sig"], "Source changed during read")
    if q_acc is not None:
        qhex = q_acc.hexdigest()
        if qhex:
            f["quick"] = qhex
    return h.hexdigest()


def server_name():
    name = HOST.rsplit("@", 1)[-1]
    if not name:
        return "your server"
    return f"{name}:{PORT}" if PORT else name


def server_display():
    name = HOST.rsplit("@", 1)[-1]
    if not name:
        return "your server"
    display = name.capitalize() if (name.islower() and name.isalpha()) else name
    return f"{display}:{PORT}" if PORT else display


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
        try:
            self._buf = bytearray()
            self._stats = None
        except Exception:
            try:
                self.process.kill()
                self.process.wait(timeout=2)
            except Exception:
                pass
            raise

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

    def upload(self, vol, f, p, tick, abort=None, lock_token=None):
        args = ["store", p, f["sig"][2], f["sig"][3]]
        if lock_token is not None:
            args.append(lock_token)
        require(self.call(*args) == "ready", f"File not accepted by {server_name()}")
        # Use F_NOCACHE on large bulk upload reads so big card dumps do not evict macOS working-set caches.
        h = readfile(
            vol,
            f,
            self.process.stdin.write,
            tick,
            abort=abort,
            nocache=f["sig"][2] >= CHUNK,
            stats=self._stats,
            capture_quick=True,
        )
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
    "Warning",
]


def _parse_tiff_exif(buf, base):
    """Parse standard TIFF IFD0 + ExifIFD from an in-memory buffer. Returns dict or None to fall back."""
    end = len(buf)
    if base + 8 > end:
        return None
    order = buf[base : base + 2]
    if order == b"II":
        endian = "<"
    elif order == b"MM":
        endian = ">"
    else:
        return None
    magic, ifd0 = struct.unpack_from(endian + "HI", buf, base + 2)
    if magic != 42:
        return None

    def read_ifd(offset):
        pos = base + offset
        if pos < base or pos + 2 > end:
            return None
        (count,) = struct.unpack_from(endian + "H", buf, pos)
        if count > 256 or pos + 2 + count * 12 > end:
            return None
        tags = {}
        for i in range(count):
            entry = pos + 2 + i * 12
            tag, ftype, cnt, val_off = struct.unpack_from(endian + "HHII", buf, entry)
            if tag not in (0x0110, 0x0132, 0x8769, 0x9003, 0x9004):
                continue
            if tag == 0x8769:
                if ftype not in (4, 13) or cnt != 1:
                    return None
                tags[tag] = val_off
            else:
                if ftype != 2 or not (0 < cnt <= 256):
                    return None
                if cnt <= 4:
                    raw = buf[entry + 8 : entry + 8 + cnt]
                else:
                    spos = base + val_off
                    if spos < base or spos + cnt > end:
                        return None
                    raw = buf[spos : spos + cnt]
                raw = raw.split(b"\x00", 1)[0]
                if any(b >= 128 for b in raw):
                    return None
                text = raw.decode("ascii").strip()
                if text and tag not in tags:
                    tags[tag] = text
        return tags

    ifd = read_ifd(ifd0)
    if ifd is None:
        return None
    exif_tags = {}
    if 0x8769 in ifd:
        exif_tags = read_ifd(ifd[0x8769])
        if exif_tags is None:
            return None
        if 0x9003 not in exif_tags and 0x9004 not in exif_tags:
            return None
    out = {}
    if 0x0110 in ifd:
        out["IFD0:Model"] = ifd[0x0110]
    if 0x0132 in ifd:
        out["IFD0:ModifyDate"] = ifd[0x0132]
    if 0x9003 in exif_tags:
        out["ExifIFD:DateTimeOriginal"] = exif_tags[0x9003]
    if 0x9004 in exif_tags:
        out["ExifIFD:CreateDate"] = exif_tags[0x9004]
    return out


def _parse_jpeg_exif(buf, start=0):
    n = len(buf)
    if start + 4 > n or buf[start : start + 2] != b"\xff\xd8":
        return None
    pos = start + 2
    while pos + 4 <= n:
        if buf[pos] != 0xFF:
            return None
        while pos < n and buf[pos] == 0xFF:
            pos += 1
        if pos >= n:
            return None
        marker = buf[pos]
        pos += 1
        if marker in (0xD9, 0xDA):  # EOI or SOS
            return None
        if marker == 0x01 or (0xD0 <= marker <= 0xD7):
            continue
        if pos + 2 > n:
            return None
        (seg_len,) = struct.unpack_from(">H", buf, pos)
        if seg_len < 2 or pos + seg_len > n:
            return None
        if marker == 0xE1 and seg_len >= 16 and buf[pos + 2 : pos + 8] == b"Exif\x00\x00":
            return _parse_tiff_exif(buf[pos + 8 : pos + seg_len], 0)
        pos += seg_len
    return None


def fast_photo_meta(path):
    """Fast pure-Python EXIF reader for TIFF-based RAWs, JPEGs, and RAFs; returns None to fall back to ExifTool."""
    suffix = ext(path)
    if suffix not in ("arw", "nef", "dng", "cr2", "pef", "srw", "jpg", "jpeg", "raf"):
        return None
    try:
        raw_fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(raw_fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size < 16:
                return None
            head = f.read(131072)
            if len(head) < 16:
                return None
            if suffix in ("jpg", "jpeg"):
                if not head.startswith(b"\xff\xd8"):
                    return None
                f.seek(max(0, st.st_size - 64))
                tail = f.read(64)
                if b"\xff\xd9" not in tail:
                    return None
                parsed = _parse_jpeg_exif(head, 0)
                ftype = "JPEG"
            elif suffix == "raf":
                if not head.startswith(b"FUJIFILMCCD-RAW ") or len(head) < 92:
                    return None
                jpg_off, jpg_len = struct.unpack_from(">II", head, 84)
                if jpg_len < 16 or jpg_off + jpg_len > st.st_size:
                    return None
                parsed = None
                if jpg_off + 16 <= len(head):
                    parsed = _parse_jpeg_exif(head[jpg_off : min(len(head), jpg_off + jpg_len)], 0)
                want = min(jpg_len, 131072)
                if parsed is None and jpg_off + want > len(head):
                    f.seek(jpg_off)
                    jbuf = f.read(want)
                    parsed = _parse_jpeg_exif(jbuf, 0)
                ftype = "RAF"
            else:
                if head[:4] not in (b"II*\x00", b"MM\x00*"):
                    return None
                if suffix == "cr2" and head[8:12] != b"CR\x02\x00":
                    return None
                parsed = _parse_tiff_exif(head, 0)
                ftype = suffix.upper()
    except Exception:
        return None
    if not parsed:
        return None
    if not any(dateval(parsed.get(k, "")) for k in ("ExifIFD:DateTimeOriginal", "ExifIFD:CreateDate")):
        return None
    parsed["File:FileType"] = ftype
    return parsed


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
    zone = field(meta, "TimeZone")
    if re.fullmatch(r"[+-]\d\d:\d\d", zone):
        for qt_tag in ("QuickTime:CreateDate", "QuickTime:MediaCreateDate"):
            qt_val = str(meta.get(qt_tag) or "")
            if qt_val and dateval(qt_val):
                try:
                    utc = dt.datetime.strptime(qt_val[:19], "%Y:%m:%d %H:%M:%S").replace(
                        tzinfo=dt.timezone.utc
                    )
                    return utc.astimezone(dt.datetime.strptime(zone, "%z").tzinfo).date().isoformat()
                except ValueError:
                    pass
    for t in ("CreateDate", "MediaCreateDate"):
        if d := dateval(field(meta, t)):
            return d
    return ""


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
    allfiles = {}
    held = []
    bad = set()
    multi = _is_multi(v)

    def error(e):
        raise e

    for idx, slot in enumerate(_slots(v)):
        root = Path(slot["path"])
        prefix = f"Slot {idx + 1}/" if multi else ""
        for path, dirs, names in os.walk(root, onerror=error, followlinks=False):
            if CAMERA_ONLY and Path(path) == root:
                dirs[:] = [d for d in dirs if d.casefold() in {"dcim", "private"}]
                names = []
            rec_dirs = [d for d in dirs if d.startswith("MC-Recovery-")]
            for rd in rec_dirs:
                rel_dir = prefix + str((Path(path) / rd).relative_to(root))
                held.append(rel_dir + " (interrupted cleanup recovery folder)")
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
                and (Path(path) / d).stat().st_dev == slot["dev"]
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
                disk_rel = str(p.relative_to(root))
                rel = prefix + disk_rel
                if re.search(r"[\x00-\x1f]", n):
                    bad.add(rel.casefold())
                    held.append(prefix + repr(n) + " (unsupported name)")
                    continue
                s = p.lstat()
                if s.st_dev != slot["dev"] or not stat.S_ISREG(s.st_mode) or not s.st_size or s.st_nlink != 1:
                    bad.add(rel.casefold())
                    held.append(prefix + n + " (empty or linked)")
                    continue
                if rel.casefold() in allfiles:
                    raise Problem("Ambiguous case variants: " + rel)
                if multi:
                    allfiles[rel.casefold()] = dict(rel=rel, disk_rel=disk_rel, slot=idx, sig=stamp(s))
                else:
                    allfiles[rel.casefold()] = dict(rel=disk_rel, sig=stamp(s))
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

    # Fast native header pass for TIFF-based RAWs, JPEGs, and RAFs; fall back to ExifTool for everything else.
    meta_by_path = {}
    fallback_photos = []
    total_candidates = len(video_keys) + len(photo_keys)
    done_count = 0
    if photo_keys:
        emit(event="progress", phase="Reading capture dates", file="", fraction=0.0)
        if len(photo_keys) == 1:
            p = _file_path(v, allfiles[photo_keys[0]])
            parsed = fast_photo_meta(p)
            if parsed is not None:
                meta_by_path[str(p)] = parsed
                done_count += 1
            else:
                fallback_photos.append(photo_keys[0])
        else:
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(photo_keys)))
            try:
                futs = {pool.submit(fast_photo_meta, _file_path(v, allfiles[k])): k for k in photo_keys}
                scanned_fast = 0
                for fut in concurrent.futures.as_completed(futs):
                    k = futs[fut]
                    p = _file_path(v, allfiles[k])
                    parsed = fut.result()
                    if parsed is not None:
                        meta_by_path[str(p)] = parsed
                        done_count += 1
                    else:
                        fallback_photos.append(k)
                    scanned_fast += 1
                    if scanned_fast % 32 == 0 or scanned_fast == len(photo_keys):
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

    batches = [video_keys[i : i + 40] for i in range(0, len(video_keys), 40)] + [
        fallback_photos[i : i + 40] for i in range(0, len(fallback_photos), 40)
    ]
    if batches:
        with exif_session():
            if len(batches) == 1:
                emit(
                    event="progress",
                    phase="Reading capture dates",
                    file="",
                    fraction=done_count / max(1, total_candidates),
                )
                meta_by_path.update(metadata([str(_file_path(v, allfiles[k])) for k in batches[0]]))
            else:
                pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(batches)))
                try:
                    futures = {
                        pool.submit(
                            lambda b: dict(metadata([str(_file_path(v, allfiles[k])) for k in b])),
                            batch,
                        ): idx
                        for idx, batch in enumerate(batches)
                    }
                    for fut in concurrent.futures.as_completed(futures):
                        idx = futures[fut]
                        meta_by_path.update(fut.result())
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
    _VALID_PHOTO_TYPES = PHOTO | {"jpeg", "tiff", "heic", "heif", "png"}
    for k in video_keys + photo_keys:
        f = allfiles[k]
        p = _file_path(v, f)
        kind = "video" if ext(p) in VIDEO else "photo"
        meta = meta_by_path.get(str(p), {})
        model = model or field(meta, "DeviceModelName") or field(meta, "Model")
        warn_low = field(meta, "Warning").lower()
        if (
            k in blocked
            or not field(meta, "FileType")
            or "truncat" in warn_low
            or "format error" in warn_low
            or (
                kind == "photo"
                and field(meta, "FileType").lower() not in _VALID_PHOTO_TYPES
            )
            or (
                kind == "video"
                and (
                    not field(meta, "Duration")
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
                        xml_date, camera = sonyxml(_file_path(v, sc), meta)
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
    accounted = set(video_keys) | set(photo_keys) | handled
    for k in sorted(allfiles):
        if k not in accounted:
            held.append(allfiles[k]["rel"] + " (unassigned media file)")
    model = model or v.get("camera", "")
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


_RECEIPT_CACHE = {}
_CARD_MANIFEST_NAME = ".move-copy-manifest.json"
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _support_root():
    custom = os.getenv("MC_SUPPORT_DIR", "").strip()
    if custom:
        return Path(custom)
    return Path.home() / "Library/Application Support"


def _load_card_manifests(slots):
    """Load portable per-card import manifests written during Copy (ignored if missing or wiped)."""
    if os.getenv("MC_CARD_MANIFEST", "1") == "0":
        return {}
    index = {}
    srv_name = server_name()
    for slot in slots or []:
        slot_uuid = slot.get("uuid") or ""
        slot_path = slot.get("path") or ""
        if slot.get("card") is False or not slot_uuid or not slot_path:
            continue
        mp = Path(slot_path) / _CARD_MANIFEST_NAME
        try:
            st = mp.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > 16 * 1024 * 1024:
                continue
            data = json.loads(mp.read_text(encoding="utf8"))
            if (
                not isinstance(data, dict)
                or data.get("version") != 1
                or str(data.get("server") or "").lower() != srv_name.lower()
                or data.get("library") != REMOTE
                or data.get("sorted") != SORTED
                or data.get("vol") != slot_uuid
            ):
                continue
            entries = data.get("entries")
            if not isinstance(entries, dict):
                continue
            for disk_rel, item in entries.items():
                if not isinstance(disk_rel, str) or not isinstance(item, dict):
                    continue
                ino = item.get("ino")
                sz = item.get("size")
                mt = item.get("mtime_ns")
                ct = item.get("ctime_ns")
                q = item.get("quick")
                sha = item.get("sha256")
                if (
                    isinstance(ino, int)
                    and isinstance(sz, int)
                    and sz > 0
                    and isinstance(mt, int)
                    and isinstance(ct, int)
                    and isinstance(q, str)
                    and _HEX64_RE.match(q)
                    and isinstance(sha, str)
                    and _HEX64_RE.match(sha)
                ):
                    index[(slot_uuid, disk_rel, ino, sz, mt, ct, q)] = sha
        except Exception:
            continue
    return index


def _write_manifest_atomic(slot_path, payload):
    """Best-effort atomic write via an exclusive no-follow temp file in the slot root."""
    dir_fd = None
    tmp_name = f".move-copy-manifest.{uuid.uuid4().hex}.tmp"
    created = False
    try:
        dir_fd = os.open(slot_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf8")
        fd = os.open(tmp_name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644, dir_fd=dir_fd)
        created = True
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, _CARD_MANIFEST_NAME, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        created = False
    except OSError:
        if created and dir_fd is not None:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
    finally:
        if dir_fd is not None:
            os.close(dir_fd)


def _write_card_manifests(v, files):
    """Best-effort atomic write of portable per-card import manifest after a completed Copy."""
    if os.getenv("MC_CARD_MANIFEST", "1") == "0":
        return
    srv_name = server_name()
    slots = _slots(v)
    by_slot = defaultdict(list)
    for f in files:
        by_slot[f.get("slot", 0)].append(f)
    for idx, slot in enumerate(slots):
        slot_uuid = slot.get("uuid") or ""
        slot_path = slot.get("path") or ""
        if slot.get("card") is False or not slot.get("writable") or not slot_uuid or not slot_path:
            continue
        slot_files = by_slot.get(idx, [])
        if not slot_files:
            continue
        mp = Path(slot_path) / _CARD_MANIFEST_NAME
        entries = {}
        try:
            if mp.is_file() and not mp.is_symlink() and mp.stat().st_size <= 16 * 1024 * 1024:
                prev = json.loads(mp.read_text(encoding="utf8"))
                if (
                    isinstance(prev, dict)
                    and prev.get("version") == 1
                    and str(prev.get("server") or "").lower() == srv_name.lower()
                    and prev.get("library") == REMOTE
                    and prev.get("sorted") == SORTED
                    and prev.get("vol") == slot_uuid
                    and isinstance(prev.get("entries"), dict)
                ):
                    for k, item in prev["entries"].items():
                        if isinstance(k, str) and isinstance(item, dict) and (Path(slot_path) / k).is_file():
                            entries[k] = item
        except Exception:
            entries = {}
        updated = False
        now_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        for f in slot_files:
            sha = f.get("hash") or ""
            q = f.get("quick") or ""
            dest = f.get("dest") or ""
            if _HEX64_RE.match(sha) and _HEX64_RE.match(q) and dest:
                entries[_disk_rel(f)] = {
                    "ino": int(f["sig"][1]),
                    "size": int(f["sig"][2]),
                    "mtime_ns": int(f["sig"][3]),
                    "ctime_ns": int(f["sig"][4]),
                    "quick": q,
                    "sha256": sha,
                    "dest": dest,
                    "verified_at": now_str,
                }
                updated = True
        if not updated:
            continue
        payload = {
            "version": 1,
            "server": srv_name,
            "library": REMOTE,
            "sorted": SORTED,
            "vol": slot_uuid,
            "updated": now_str,
            "entries": entries,
        }
        _write_manifest_atomic(slot_path, payload)


def _prune_card_manifests(v, removed_files):
    """Remove deleted entries from per-card manifests after Move (unlink manifest when empty)."""
    if os.getenv("MC_CARD_MANIFEST", "1") == "0" or not removed_files:
        return
    srv_name = server_name()
    slots = _slots(v)
    by_slot = defaultdict(set)
    for f in removed_files:
        by_slot[f.get("slot", 0)].add(_disk_rel(f))
    for idx, slot in enumerate(slots):
        slot_path = slot.get("path") or ""
        slot_uuid = slot.get("uuid") or ""
        if slot.get("card") is False or not slot.get("writable") or not slot_path or not slot_uuid:
            continue
        removed_rels = by_slot.get(idx)
        if not removed_rels:
            continue
        mp = Path(slot_path) / _CARD_MANIFEST_NAME
        if not mp.is_file() or mp.is_symlink():
            continue
        try:
            data = json.loads(mp.read_text(encoding="utf8"))
            if (
                not isinstance(data, dict)
                or data.get("version") != 1
                or str(data.get("server") or "").lower() != srv_name.lower()
                or data.get("library") != REMOTE
                or data.get("sorted") != SORTED
                or data.get("vol") != slot_uuid
            ):
                continue
            entries = data.get("entries")
            if not isinstance(entries, dict):
                continue
            for rel in removed_rels:
                entries.pop(rel, None)
            if not entries:
                mp.unlink(missing_ok=True)
            else:
                data["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                _write_manifest_atomic(slot_path, data)
        except Exception:
            pass


def _load_receipt_index(vol_uuids, slots=None):
    """Return exact_index dict from completed local receipts and portable card manifests."""
    if isinstance(vol_uuids, str):
        uuid_set = frozenset([vol_uuids]) if vol_uuids else frozenset()
    else:
        uuid_set = frozenset(u for u in vol_uuids if isinstance(u, str) and u)
    card_exact = _load_card_manifests(slots) if slots else {}
    exact_index = {}
    if uuid_set:
        try:
            receipt_dir = _support_root() / "Move & Copy/Receipts"
            if receipt_dir.is_dir():
                dir_mtime = receipt_dir.stat().st_mtime_ns
                srv_name = server_name()
                cache_key = (tuple(sorted(uuid_set)), srv_name, REMOTE, SORTED, dir_mtime)
                if cache_key in _RECEIPT_CACHE:
                    exact_index = _RECEIPT_CACHE[cache_key]
                else:
                    files = sorted(
                        receipt_dir.glob("*.jsonl"),
                        key=lambda p: p.stat().st_mtime_ns if p.exists() else 0,
                        reverse=True,
                    )[:50]
                    built_exact = {}
                    for path in files:
                        try:
                            lines = path.read_text(encoding="utf8").splitlines()
                            if len(lines) < 2:
                                continue
                            header = json.loads(lines[0])
                            tail = json.loads(lines[-1])
                            if (
                                not tail.get("complete")
                                or header.get("library") != REMOTE
                                or str(header.get("server") or "").lower() != srv_name.lower()
                                or header.get("sorted") != SORTED
                            ):
                                continue
                        except Exception:
                            continue
                        for raw in lines[1:-1]:
                            try:
                                row = json.loads(raw)
                                if not isinstance(row, dict):
                                    continue
                                ver = row.get("verified")
                                sha = row.get("sha256")
                                if not isinstance(ver, str) or not isinstance(sha, str) or not _HEX64_RE.match(sha):
                                    continue
                                sig = row.get("sig")
                                row_vol = row.get("vol")
                                q = row.get("quick")
                                if (
                                    row.get("source") == "card-full"
                                    and isinstance(q, str)
                                    and _HEX64_RE.match(q)
                                    and isinstance(sig, list)
                                    and len(sig) >= 5
                                    and row_vol in uuid_set
                                ):
                                    built_exact.setdefault(
                                        (row_vol, ver, sig[1], sig[2], sig[3], sig[4], q), sha
                                    )
                            except Exception:
                                continue
                    _RECEIPT_CACHE.clear()
                    _RECEIPT_CACHE[cache_key] = built_exact
                    exact_index = built_exact
        except OSError:
            pass
    if card_exact:
        merged = dict(exact_index)
        for k, sha in card_exact.items():
            merged.setdefault(k, sha)
        return merged
    return exact_index


def match_batch(server, index, v, items, kind, phase, allow_hints=True, quick_only=False):
    """Distributed Mac (4-thread) + server (8-thread) matcher with Stage-1 quick pre-filter."""
    if not items:
        return {}

    # Pre-filter server index once per size (eliminates O(N^2) per-file regex/sort overhead).
    video_re = (
        re.compile(re.escape(SORTED) + r"/\d{4}-\d\d-\d\d/" + re.escape(CLIPS) + r"/[^/]+")
        if kind == "video"
        else None
    )
    filtered_by_size = {}
    video_by_size_name = {}
    candidates = []
    for f, day in items:
        sz = str(f["sig"][2])
        if kind == "video":
            if sz not in video_by_size_name:
                by_name = defaultdict(list)
                for p in index.get(sz, []):
                    if video_re.fullmatch(p):
                        by_name[Path(p).name.casefold()].append(p)
                video_by_size_name[sz] = by_name
            opts = video_by_size_name[sz].get(display(f).casefold(), [])
        else:
            if sz not in filtered_by_size:
                filtered_by_size[sz] = [p for p in index.get(sz, []) if sorted_photo(p)]
            opts = filtered_by_size[sz]
        candidates.append((f, day, opts))

    # Stage 1: Simultaneous 192 KB quick partial-hash pre-filter (Mac 4-thread + Tower 8-thread).
    # Run quick pre-filter even when f already has a full hash whenever multiple same-size candidates exist,
    # avoiding O(N) redundant full server hashes on uncompressed RAW shoots.
    need_quick = [
        (f, day, opts)
        for f, day, opts in candidates
        if opts and (not f.get("hash") or len(opts) > 1)
    ]
    if need_quick:
        all_q_paths = list(dict.fromkeys(p for _, _, opts in need_quick for p in opts))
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
            to_qread = [f for f, _, _ in need_quick if not f.get("quick")]
            if len(to_qread) == 1:
                emit(event="progress", phase=phase, file=display(to_qread[0]), fraction=0.0)
                to_qread[0]["quick"] = quickread(v, to_qread[0])
            elif len(to_qread) > 1:
                done_q = 0
                pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(to_qread)))
                try:
                    futs = {pool.submit(quickread, v, f): f for f in to_qread}
                    for fut in concurrent.futures.as_completed(futs):
                        f = futs[fut]
                        f["quick"] = fut.result()
                        done_q += 1
                        if done_q % 8 == 0 or done_q == len(to_qread):
                            emit(
                                event="progress",
                                phase=phase,
                                file=display(f),
                                fraction=done_q / len(to_qread),
                            )
                except Exception:
                    pool.shutdown(wait=True, cancel_futures=True)
                    raise
                else:
                    pool.shutdown(wait=True)
        finally:
            t.join()
        if q_err:
            raise q_err[0]
        qmap = q_box["data"]
        by_size_quick = defaultdict(list)
        if kind == "video":
            by_sz_name_q = defaultdict(list)
            for p, entry in qmap.items():
                by_sz_name_q[(entry[1][2], Path(p).name.casefold(), entry[0])].append(p)
        else:
            for p, entry in qmap.items():
                by_size_quick[(entry[1][2], entry[0])].append(p)
        narrowed = []
        for f, day, opts in candidates:
            if opts and (not f.get("hash") or len(opts) > 1):
                q = f["quick"]
                if kind == "video":
                    opts = by_sz_name_q.get((f["sig"][2], display(f).casefold(), q), [])
                else:
                    opts = by_size_quick.get((f["sig"][2], q), [])
            narrowed.append((f, day, opts))
        candidates = narrowed

    def pick_best_path(f, day, allowed_opts):
        if not allowed_opts:
            return None
        if len(allowed_opts) == 1:
            return allowed_opts[0]
        disp = display(f)
        disp_cf = disp.casefold()
        return min(
            allowed_opts,
            key=lambda p: (
                bool(day and p.split("/")[1] != day),
                Path(p).name.casefold() != disp_cf,
                Path(p).name != disp,
            ),
        )

    if quick_only:
        receipt_hints = (
            _load_receipt_index([s.get("uuid", "") for s in _slots(v)], _slots(v))
            if allow_hints
            else {}
        )
        matches = {}
        for f, day, opts in candidates:
            if not opts:
                continue
            matched = pick_best_path(f, day, opts)
            if matched is not None:
                if not f.get("hash") and f.get("quick"):
                    slot_uuid = _slot_for(v, f).get("uuid", "")
                    key = (slot_uuid, _disk_rel(f), f["sig"][1], f["sig"][2], f["sig"][3], f["sig"][4], f["quick"])
                    if key in receipt_hints:
                        f["hash"] = receipt_hints[key]
                        f["fromReceipt"] = True
                matches[f["rel"]] = matched
        return matches

    # Stage 2: Simultaneous full SHA-256 verification (byte-budgeted on server, indexed join).
    need_full = [(f, day, opts) for f, day, opts in candidates if opts]
    matches = {}
    if need_full:
        receipt_hints = (
            _load_receipt_index([s.get("uuid", "") for s in _slots(v)], _slots(v))
            if allow_hints
            else {}
        )
        hinted = {}
        for f, _, opts in need_full:
            if not f.get("hash") and f.get("quick"):
                slot_uuid = _slot_for(v, f).get("uuid", "")
                key = (slot_uuid, _disk_rel(f), f["sig"][1], f["sig"][2], f["sig"][3], f["sig"][4], f["quick"])
                if key in receipt_hints:
                    hinted[f["rel"]] = receipt_hints[key]

        path_sizes = {}
        for f, _, opts in need_full:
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
            to_read = [f for f, _, _ in need_full if not f.get("hash") and f["rel"] not in hinted]
            for i, f in enumerate(to_read):
                emit(
                    event="progress",
                    phase=phase,
                    file=display(f),
                    fraction=i / max(1, len(to_read)),
                )
                f["hash"] = readfile(v, f, nocache=f["sig"][2] >= CHUNK, capture_quick=True)
                f.pop("fromReceipt", None)
        finally:
            t.join()
        if h_err:
            raise h_err[0]
        hmap = h_box["data"]

        # Group remote verified paths by (size, sha256) and rank only actual matching paths.
        by_size_sha = defaultdict(list)
        for p, entry in hmap.items():
            by_size_sha[(entry[1][2], entry[0])].append(p)

        def best_match(f, day, sha, allowed_opts):
            hit_paths = by_size_sha.get((f["sig"][2], sha), [])
            if not hit_paths:
                return None
            if len(allowed_opts) == 1:
                only = allowed_opts[0]
                return only if only in hit_paths else None
            allowed_set = set(allowed_opts)
            valid = [p for p in hit_paths if p in allowed_set]
            if not valid:
                return None
            if len(valid) == 1:
                return valid[0]
            disp = display(f)
            disp_cf = disp.casefold()
            return min(
                valid,
                key=lambda p: (
                    bool(day and p.split("/")[1] != day),
                    Path(p).name.casefold() != disp_cf,
                    Path(p).name != disp,
                ),
            )

        for f, day, opts in need_full:
            if not f.get("hash") and f["rel"] in hinted:
                expected_sha = hinted[f["rel"]]
                matched_path = best_match(f, day, expected_sha, opts)
                if matched_path is not None:
                    f["hash"] = expected_sha
                    f["fromReceipt"] = True
                    matches[f["rel"]] = matched_path
                    continue
                f["hash"] = readfile(v, f, nocache=f["sig"][2] >= CHUNK, capture_quick=True)
                f.pop("fromReceipt", None)
            matched_path = best_match(f, day, f["hash"], opts)
            if matched_path is not None:
                matches[f["rel"]] = matched_path
    return matches


def plan_videos(doc, server, ix=None, quick_only=False):
    videos = [g for g in doc["groups"] if g["kind"] == "video"]
    if not videos:
        return
    if ix is None:
        ix = server.call("index", [g["files"][0]["sig"][2] for g in videos])
    video_items = [(g["files"][0], g["day"]) for g in videos]
    video_matches = match_batch(
        server,
        ix,
        doc["vol"],
        video_items,
        "video",
        f"Checking videos on {server_display()}",
        quick_only=quick_only,
    )
    dir_cache = {}
    taken = set()
    for i, g in enumerate(videos):
        f = g["files"][0]
        emit(
            event="progress",
            phase=f"Checking videos on {server_display()}",
            file=display(f),
            fraction=i / len(videos),
        )
        exists = video_matches.get(f["rel"])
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
                if quick_only and item["sig"][2] > QUICK_CHUNK * 3:
                    q = item.get("quick") or quickread(doc["vol"], item)
                    item["quick"] = q
                    remote_q = server.call("quick", actual_dest)
                    require(
                        remote_q[0] == q and remote_q[1][2] == item["sig"][2],
                        "Different file already at " + actual_dest + ". No replacement was made.",
                    )
                else:
                    if not item.get("hash"):
                        item["hash"] = readfile(
                            doc["vol"], item, nocache=item["sig"][2] >= CHUNK, capture_quick=True
                        )
                        item.pop("fromReceipt", None)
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
            plan_videos(plan, server, ix=index, quick_only=True)
        else:
            with Server() as srv:
                srv.call("ping")
                plan_videos(plan, srv, ix=index, quick_only=True)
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
            matches = match_batch(
                srv, ix, doc["vol"], items, "photo", f"Checking photos on {server_display()}", quick_only=True
            )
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
            pause_payload = dict(
                event="progress",
                phase="Paused",
                fraction=meter.done / max(1, meter.total),
                bytes=meter.done,
                total=meter.total,
            )
            if meter.file_count > 0:
                pause_payload["fileIndex"] = meter.file_index
                pause_payload["fileCount"] = meter.file_count
            emit(**pause_payload)
    try:
        while paused and not (abort_event and abort_event.is_set()):
            time.sleep(0.15)
    finally:
        with meter.lock:
            meter.pause_waiters = max(0, meter.pause_waiters - 1)
            if meter.paused_active and (not paused or (abort_event and abort_event.is_set()) or meter.pause_waiters == 0):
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


def _vol_identity(d):
    return {k: val for k, val in d.items() if k not in ("expected_slots", "camera")}


def checkpoint(v):
    for slot in _slots(v):
        cur = volume(slot["path"])
        require(
            _vol_identity(cur) == _vol_identity(slot),
            "The device changed. Reconnect it and scan again.",
        )


def makeplan(doc, groups, s, allow_hints=False, fresh_reads=False, quick_existing=False, fast_video_move=False):
    v = doc["vol"]
    photo_groups = [g for g in groups if g["kind"] == "photo"]
    video_groups = [g for g in groups if g["kind"] == "video"]
    if video_groups:
        require(not doc.get("videoError"), doc.get("videoError"))
    ix = s.call("index", list({g["files"][0]["sig"][2] for g in photo_groups})) if photo_groups else {}
    inbox_names = s.call("listdir", INBOX) if photo_groups else {}
    exact_hints = (
        _load_receipt_index([sl.get("uuid", "") for sl in _slots(v)], _slots(v))
        if (allow_hints and video_groups and not quick_existing)
        else {}
    )

    # Validate every source file before touching destinations.
    seen = set()
    existing_video_files = []
    video_dir_cache = {}
    for g in groups:
        for fi, f in enumerate(g["files"]):
            with parent(v, f):
                pass
            require(f["rel"] not in seen, "Ambiguous source files")
            seen.add(f["rel"])
            # Clear stale preview hashes/quick samples so Move always re-validates live against card + server.
            if (not allow_hints and f.get("fromReceipt")) or fresh_reads:
                f.pop("hash", None)
                if fresh_reads:
                    f.pop("quick", None)
                f.pop("fromReceipt", None)
                f.pop("_verify_quick", None)
                f.pop("_quick_video_move", None)
                f.pop("_quick_source", None)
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
                    if quick_existing and not f.get("hash"):
                        f["quick"] = f.get("quick") or quickread(v, f)
                    elif not f.get("hash"):
                        f["quick"] = f.get("quick") or quickread(v, f)
                        hint_sha = None
                        if allow_hints:
                            slot_uuid = _slot_for(v, f).get("uuid", "")
                            drel = _disk_rel(f)
                            hint_sha = exact_hints.get(
                                (slot_uuid, drel, f["sig"][1], f["sig"][2], f["sig"][3], f["sig"][4], f["quick"])
                            )
                        if hint_sha:
                            f["hash"] = hint_sha
                            f["fromReceipt"] = True
                            f["_verify_quick"] = True
                        elif fi == 0 and fast_video_move and f["sig"][2] > QUICK_CHUNK * 3:
                            f["_quick_video_move"] = True
                        else:
                            f["hash"] = readfile(v, f, nocache=f["sig"][2] >= CHUNK, capture_quick=True)
                    existing_video_files.append(f)
                else:
                    dest_parent = f["dest"].rsplit("/", 1)[0]
                    if dest_parent not in video_dir_cache:
                        video_dir_cache[dest_parent] = s.call("listdir", dest_parent)

    if existing_video_files:
        if quick_existing:
            q_need = [f for f in existing_video_files if not f.get("hash")]
            h_need = [f for f in existing_video_files if f.get("hash")]
            if q_need:
                vqmap = {}
                q_paths = [item["dest"] for item in q_need]
                for i in range(0, len(q_paths), 64):
                    vqmap.update(s.call("quick_many", q_paths[i : i + 64]))
                for f in q_need:
                    entry = vqmap.get(f["dest"])
                    require(
                        f.get("quick") and entry and entry[0] == f["quick"] and entry[1][2] == f["sig"][2],
                        f"Video changed on {server_name()}. Scan again.",
                    )
            if h_need:
                vhmap = {}
                for batch in _byte_batches(h_need, lambda item: item["sig"][2]):
                    vhmap.update(s.call("hash_many", [item["dest"] for item in batch], False))
                for f in h_need:
                    entry = vhmap.get(f["dest"])
                    require(
                        f.get("hash") and entry and entry[0] == f["hash"],
                        f"Video changed on {server_name()}. Scan again.",
                    )
        else:
            q_check = [f for f in existing_video_files if f.get("_verify_quick")]
            if q_check:
                vqmap = {}
                q_paths = [item["dest"] for item in q_check]
                for i in range(0, len(q_paths), 64):
                    vqmap.update(s.call("quick_many", q_paths[i : i + 64]))
                for f in q_check:
                    entry = vqmap.get(f["dest"])
                    require(
                        f.get("quick") and entry and entry[0] == f["quick"] and entry[1][2] == f["sig"][2],
                        f"Video changed on {server_name()}. Scan again.",
                    )
            h_verify = [f for f in existing_video_files if f.get("hash")]
            if h_verify:
                vhmap = {}
                for batch in _byte_batches(h_verify, lambda item: item["sig"][2]):
                    vhmap.update(s.call("hash_many", [item["dest"] for item in batch], False))
                for f in h_verify:
                    entry = vhmap.get(f["dest"])
                    if entry and entry[0] == f["hash"]:
                        continue
                    if f.get("fromReceipt"):
                        # Hint went stale on server; fall back cleanly to full card read.
                        f.pop("fromReceipt", None)
                        f.pop("_verify_quick", None)
                        f["hash"] = readfile(v, f, nocache=f["sig"][2] >= CHUNK, capture_quick=True)
                        require(
                            entry and entry[0] == f["hash"],
                            f"Video changed on {server_name()}. Scan again.",
                        )
                    else:
                        raise Problem(f"Video changed on {server_name()}. Scan again.")
            qv_need = [f for f in existing_video_files if f.get("_quick_video_move") and not f.get("hash")]
            if qv_need:
                qvmap = {}
                for batch in _byte_batches(qv_need, lambda item: item["sig"][2]):
                    qvmap.update(s.call("hash_quick_many", [item["dest"] for item in batch], True))
                for f in qv_need:
                    entry = qvmap.get(f["dest"])
                    require(
                        entry
                        and len(entry) >= 3
                        and _HEX64_RE.match(entry[0])
                        and entry[1][2] == f["sig"][2]
                        and f.get("quick")
                        and entry[2] == f["quick"],
                        f"Video changed on {server_name()}. Scan again.",
                    )
                    f["hash"] = entry[0]
                    f["_verified_entry"] = [entry[0], entry[1]]
                    f["_quick_source"] = "quick-video"
                    f.pop("_quick_video_move", None)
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
        matches = match_batch(
            s,
            ix,
            v,
            photo_items,
            "photo",
            "Checking existing photos",
            allow_hints=allow_hints,
            quick_only=quick_existing,
        )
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


def sorted_photos(files, s, timeout=480, initial_quarantine=None):
    remain = [f for f in files if f["dest"].startswith(INBOX + "/")]
    if not remain:
        return
    total = len(remain)
    end = time.monotonic() + timeout
    mtimes = {}
    known_by_size = defaultdict(list)
    known_sets = defaultdict(set)
    baseline_q = set(initial_quarantine or ())
    poll_delay = 0.25
    while remain:
        emit(
            event="progress",
            phase=f"Waiting for photo sorting on {server_display()}",
            file=display(remain[0]),
            fraction=1 - len(remain) / total,
            sorted=total - len(remain),
            sortTotal=total,
        )
        sizes = list({f["sig"][2] for f in remain})
        res = s.call("index_since", sizes, mtimes)
        mtimes = res["mtimes"]
        new_candidates = []
        for sz, paths in res["matches"].items():
            for p in paths:
                if sorted_photo(p) and p not in known_sets[sz]:
                    known_sets[sz].add(p)
                    known_by_size[sz].append(p)
                    new_candidates.append(p)
        # Pre-filter candidate paths using streamed 192 KB quick fingerprint when available.
        cand_paths = {}
        for f in remain:
            for p in known_by_size.get(str(f["sig"][2]), []):
                cand_paths.setdefault(p, f["sig"][2])
        to_hash = list(cand_paths.keys())
        if to_hash and all(f.get("quick") for f in remain):
            want_quicks = {(f["sig"][2], f["quick"]) for f in remain}
            qmap = {}
            for i in range(0, len(to_hash), 64):
                qmap.update(s.call("quick_many", to_hash[i : i + 64]))
            to_hash = [p for p in to_hash if p in qmap and (qmap[p][1][2], qmap[p][0]) in want_quicks]
        # Perform authoritative sync=True verification once on matched sorted destinations.
        hmap = {}
        for batch in _byte_batches(to_hash, lambda p: cand_paths[p]):
            hmap.update(s.call("hash_many", batch, True))
        matched_any = False
        for f in list(remain):
            for p in known_by_size.get(str(f["sig"][2]), []):
                entry = hmap.get(p)
                if entry and entry[0] == f["hash"] and entry[1][2] == f["sig"][2]:
                    f["dest"] = p
                    f["_verified_entry"] = (entry[0], entry[1])
                    remain.remove(f)
                    matched_any = True
                    break
        if remain:
            # Fail fast if the server's sorter moved an uploaded file into quarantine/.
            q_names = s.call("listdir", "quarantine")
            if q_names:
                in_names = s.call("listdir", INBOX)
                for f in remain:
                    key = display(f).casefold()
                    if key in q_names and key not in baseline_q and key not in in_names:
                        raise Problem(
                            f"{display(f)} was moved to quarantine on {server_name()}. Check sorter logs."
                        )
            require(
                time.monotonic() < end,
                "No exact sorted copy of "
                + display(remain[0])
                + f". Check {INBOX}, quarantine or metadata changes.",
            )
            if matched_any or new_candidates:
                poll_delay = 0.25
            time.sleep(poll_delay)
            poll_delay = min(3.0, poll_delay * 2)


def logpath():
    d = _support_root() / "Move & Copy/Receipts"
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
                    if dot != ".DS_Store" and not dot.startswith("._"):
                        continue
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
    slot = _slot_for(v, f)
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
            location = str(Path(_disk_rel(f)).parent / staging / leafname)
            record(log, claim=f["rel"], recovery=location)
            moved = False
            try:
                require(
                    os.fstat(stagefd).st_dev == slot["dev"] and not _visible_entries(stagefd),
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
    require(all(sl.get("uuid") for sl in _slots(v)) or not move, "Drive has no stable identifier. Choose Copy instead.")
    groups = [g for g in doc["groups"] if mode == "both" or g["kind"] == mode]
    require(groups and (not move or all(sl.get("writable") for sl in _slots(v))), "No eligible files or read-only storage")
    entries, bad = check_entries(doc)
    files = list(walkgroups(groups))
    require(
        len(files) == len({(f["sig"][0], f["sig"][1]) for f in files}),
        "Two source files have the same identity",
    )
    if move:
        for f in files:
            removable(v, f)
    lock_token = s.call("lock")
    fast_video_move = os.getenv("MC_FAST_VIDEO_MOVE", "0") == "1"
    makeplan(
        doc,
        groups,
        s,
        allow_hints=move,
        fresh_reads=move,
        quick_existing=(not move),
        fast_video_move=(move and fast_video_move),
    )
    copies = [f for f in files if not f["exists"]]
    require(
        len(copies) == len({f["dest"].casefold() for f in copies}), "Two new files share a destination"
    )
    initial_quarantine = (
        s.call("listdir", "quarantine")
        if any(f["dest"].startswith(INBOX + "/") for f in copies)
        else {}
    )
    prepare = os.getenv("MC_PREPARE", "")
    recheck_move = os.getenv("MC_RECHECK_MOVE", "1") != "0"
    skip_dir = _support_root() / "Move & Copy/Lightroom/skip"
    if prepare == "0":
        skip_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    copied_bytes = sum(f["sig"][2] for f in copies)
    meter = Meter(copied_bytes, "Copying")
    meter.file_count = len(copies)
    io_stats = {"card_waits": 0, "net_waits": 0}
    if type(s) is Server:
        s._stats = io_stats
    with open(receipt, "x", encoding="utf8") as log:
        header_kw = dict(
            device=v.get("camera") or v["name"],
            model=doc.get("model", ""),
            library=REMOTE, sorted=SORTED, clips=CLIPS, prepare=prepare,
            server=server_name(),
            operation="Move" if move else "Copy",
            selection=mode,
            count=len(files),
        )
        if _is_multi(v):
            header_kw["slots"] = len(_slots(v))
        if move:
            header_kw["recheck"] = recheck_move
        record(log, **header_kw)
        emit(event="receipt", receipt=str(receipt))
        # Adaptive byte-aware multi-channel SSH upload (2–4 channels for 10GbE / CFexpress, largest-first).
        # Only fan out to secondary SSH sessions when we have a verifiable lock token.
        target_workers = 1
        if type(s) is Server and isinstance(lock_token, str) and len(copies) >= 2:
            if copied_bytes >= 256 * 1024 * 1024 and len(copies) >= 8:
                target_workers = 4
            elif copied_bytes >= 128 * 1024 * 1024 and len(copies) >= 3:
                target_workers = 3
            elif copied_bytes >= 64 * 1024 * 1024 or len(copies) >= 4:
                target_workers = 2
        upload_queue = (
            sorted(copies, key=lambda item: item["sig"][2], reverse=True)
            if target_workers > 1
            else copies
        )
        with contextlib.ExitStack() as pool_stack:
            workers = [s]
            for _ in range(target_workers - 1):
                srv_extra = None
                try:
                    srv_extra = Server()
                    srv_extra.call("ping")
                    pool_stack.enter_context(srv_extra)
                    srv_extra._stats = io_stats
                    workers.append(srv_extra)
                except Exception:
                    if srv_extra is not None:
                        try:
                            srv_extra.__exit__(None, None, None)
                        except Exception:
                            pass
                    break
            if len(workers) > 1:
                idx_lock = threading.Lock()
                log_lock = threading.Lock()
                next_idx = [0]
                uploaded_count = [0]
                active_workers = [len(workers)]
                abort_event = threading.Event()
                error_box = []

                def upload_worker(srv):
                    try:
                        while not abort_event.is_set():
                            with idx_lock:
                                if next_idx[0] >= len(upload_queue):
                                    return
                                idx = next_idx[0]
                                f = upload_queue[idx]
                                next_idx[0] += 1
                            with meter.lock:
                                meter.name = display(f)
                                meter.path = f["dest"].rsplit("/", 1)[0] + "/"
                                meter.file_index = idx + 1
                                meter.bottleneck = _bottleneck_label(io_stats)
                            meter.report(force=True)
                            if type(srv) is Server:
                                f["hash"] = srv.upload(
                                    v,
                                    f,
                                    f["dest"],
                                    meter.report,
                                    abort=abort_event,
                                    lock_token=(lock_token if srv is not s and isinstance(lock_token, str) else None),
                                )
                            else:
                                f["hash"] = srv.upload(v, f, f["dest"], meter.report)
                            f.pop("fromReceipt", None)
                            if prepare == "0" and f["dest"].startswith(INBOX + "/"):
                                (skip_dir / (str(f["sig"][2]) + "-" + f["hash"])).touch(mode=0o600)
                            with log_lock:
                                uploaded_count[0] += 1
                                do_sync = (uploaded_count[0] % 16 == 0) or (uploaded_count[0] == len(upload_queue))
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
                                pause_payload = dict(
                                    event="progress",
                                    phase="Paused",
                                    fraction=meter.done / max(1, meter.total),
                                    bytes=meter.done,
                                    total=meter.total,
                                )
                                if meter.file_count > 0:
                                    pause_payload["fileIndex"] = meter.file_index
                                    pause_payload["fileCount"] = meter.file_count
                                emit(**pause_payload)

                threads = [
                    threading.Thread(target=upload_worker, args=(srv,), daemon=True)
                    for srv in workers
                ]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join()
                if error_box:
                    raise error_box[0]
                require(s.call("ping"), f"Lost primary connection to {server_name()}.")
            else:
                for idx, f in enumerate(copies, 1):
                    with meter.lock:
                        meter.name = display(f)
                        meter.path = f["dest"].rsplit("/", 1)[0] + "/"
                        meter.file_index = idx
                        meter.bottleneck = _bottleneck_label(io_stats)
                    meter.report(force=True)
                    f["hash"] = s.upload(v, f, f["dest"], meter.report)
                    f.pop("fromReceipt", None)
                    if prepare == "0" and f["dest"].startswith(INBOX + "/"):
                        # Match only complete uploads by size and content, even after renames.
                        (skip_dir / (str(f["sig"][2]) + "-" + f["hash"])).touch(mode=0o600)
                    record(log, sync=(idx % 16 == 0 or idx == len(copies)), uploaded=f["dest"], sha256=f["hash"])
                    wait_for_resume(meter)

        # Pause only applies during Copying; clear any late SIGUSR1 before sorting/verifying.
        global paused
        paused = False
        sorted_photos(files, s, timeout, initial_quarantine=initial_quarantine)

        # Run Mac SD-card original recheck simultaneously with Tower NVMe verification on Move.
        recheck_abort = threading.Event()
        recheck_err = []
        recheck_thread = None
        recheck_meter = None
        if move and recheck_move:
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
                        if f.get("fromReceipt") or f.get("_quick_source") == "quick-video":
                            q = quickread(v, f)
                            require(q == f.get("quick"), "Original changed. No files removed.")
                            continue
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
        quick_verified = 0
        try:
            for batch in _byte_batches(files, lambda item: item["sig"][2]):
                first = batch[0]
                emit(
                    event="progress",
                    phase=f"Verifying on {server_display()}",
                    verified=verified_so_far,
                    count=len(files),
                    file=display(first),
                    path=first["dest"].rsplit("/", 1)[0] + "/",
                    fraction=verified_so_far / len(files),
                )
                quick_skip = [f for f in batch if not move and f["exists"] and not f.get("hash")]
                full_batch = [f for f in batch if f not in quick_skip]
                need_verify = [f for f in full_batch if not f.get("_verified_entry")]
                hmap = s.call("hash_many", [f["dest"] for f in need_verify], True) if need_verify else {}
                qmap_skip = {}
                if quick_skip:
                    q_paths = [f["dest"] for f in quick_skip]
                    for qi in range(0, len(q_paths), 64):
                        qmap_skip.update(s.call("quick_many", q_paths[qi : qi + 64]))
                for f in batch:
                    if f in quick_skip:
                        entry = qmap_skip.get(f["dest"])
                        require(
                            entry is not None and f.get("quick") and entry[0] == f["quick"] and entry[1][2] == f["sig"][2],
                            "Final quick check mismatch: " + display(f),
                        )
                        _, meta = entry
                        checked.append([f["dest"], meta])
                        verified_so_far += 1
                        quick_verified += 1
                        record(
                            log,
                            sync=(verified_so_far % 16 == 0 or verified_so_far == len(files)),
                            skipped_existing=_disk_rel(f),
                            path=f["dest"],
                            quick=f["quick"],
                            existing=True,
                            source="quick",
                            vol=_slot_for(v, f).get("uuid", ""),
                            sig=f["sig"],
                        )
                        continue
                    entry = f.pop("_verified_entry", None) or hmap.get(f["dest"])
                    require(entry is not None, "Missing verified file: " + display(f))
                    h, meta = entry
                    require(h == f["hash"] and meta[2] == f["sig"][2], "Final checksum mismatch: " + display(f))
                    checked.append([f["dest"], meta])
                    verified_so_far += 1
                    row_kw = dict(
                        verified=_disk_rel(f),
                        path=f["dest"],
                        sha256=h,
                        existing=f["exists"],
                        source=f.get("_quick_source") or ("hint" if f.get("fromReceipt") else "card-full"),
                        vol=_slot_for(v, f).get("uuid", ""),
                        sig=f["sig"],
                    )
                    if f.get("quick"):
                        row_kw["quick"] = f["quick"]
                    record(
                        log,
                        sync=(verified_so_far % 16 == 0 or verified_so_far == len(files)),
                        **row_kw,
                    )
        except Exception:
            recheck_abort.set()
            if recheck_thread is not None:
                recheck_thread.join()
            raise

        if move:
            if recheck_thread is not None:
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
            check_entries(doc)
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
                    slot = _slot_for(v, f)
                    disk_parent_rel = str(Path(_disk_rel(f)).parent)
                    stage_key = (f.get("slot", 0), disk_parent_rel)
                    if stage_key not in stages:
                        if len(stages) >= 32:
                            old_key = next(iter(stages))
                            _close_stage(*stages.pop(old_key))
                        stages[stage_key] = _open_stage(slot, disk_parent_rel)
                    _, staging_name, stagefd = stages[stage_key]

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
                        count=len(files),
                    )
            finally:
                for pfd, sname, sfd in stages.values():
                    _close_stage(pfd, sname, sfd)
        elapsed_secs = round(time.monotonic() - transfer_start, 1)
        record(log, complete=True, removed=removed, bytes=copied_bytes, elapsed=elapsed_secs)
    if not move:
        _write_card_manifests(v, files)
    elif removed > 0:
        _prune_card_manifests(v, files)
    lightroom_error = ""
    if prepare == "1":
        photo_items = [g["files"][0] for g in groups if g["kind"] == "photo"]
        verified_meta = {dest: meta for dest, meta in checked}
        prep_hashes = {f["dest"]: f["hash"] for f in photo_items if f.get("hash") and f.get("dest")}
        need_hash = [f for f in photo_items if f.get("dest") and f["dest"] not in prep_hashes]
        if need_hash:
            try:
                hmap_prep = {}
                for batch in _byte_batches(need_hash, lambda item: item["sig"][2]):
                    hmap_prep.update(s.call("hash_many", [item["dest"] for item in batch], False))
                for f in need_hash:
                    entry = hmap_prep.get(f["dest"])
                    expected_meta = verified_meta.get(f["dest"])
                    if (
                        entry
                        and _HEX64_RE.match(entry[0])
                        and (expected_meta is None or entry[1] == expected_meta)
                    ):
                        prep_hashes[f["dest"]] = entry[0]
            except Exception:
                lightroom_error = "Transfer succeeded, but Lightroom preview handoff could not verify server checksums."
        requests = {}
        missing_lr = 0
        for f in photo_items:
            dest = f.get("dest", "")
            sha = prep_hashes.get(dest, "")
            if not sha or "/" not in dest:
                missing_lr += 1
                continue
            relative = dest.split("/", 1)[1]
            token = hashlib.sha256((relative + sha).encode()).hexdigest()
            requests[relative] = token
        if missing_lr and not lightroom_error:
            lightroom_error = "Transfer succeeded, but some photos could not be queued for Lightroom previews."
        if requests:
            try:
                directory = _support_root() / "Move & Copy/Lightroom/requests"
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                temp = directory / (Path(receipt).stem + ".tmp")
                temp.write_text(json.dumps(requests))
                temp.replace(temp.with_suffix(".json"))
            except OSError:
                # The transfer has already completed. Preserve its successful receipt.
                lightroom_error = "Transfer succeeded, but Lightroom preview request could not be written."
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
    out_done = dict(
        event="done",
        doc=doc,
        removed=removed,
        count=len(files),
        quickVerified=quick_verified,
        new=len(copies),
        existing=len(files) - len(copies),
        bytes=copied_bytes,
        elapsed=elapsed_secs,
        photos=sorted({g["files"][0]["dest"] for g in groups if g["kind"] == "photo"}),
        videos=sum(g["kind"] == "video" for g in groups),
        folders=sorted(set(str(Path(f["dest"]).parent) for f in files)),
        receipt=str(receipt),
    )
    if lightroom_error:
        out_done["lightroomError"] = lightroom_error
    return out_done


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
        import _mc_sha256 as _native_sha
        h1 = _native_sha.sha256(b"te")
        h2 = _native_sha.sha256(b"other")
        h1.update(b"st")
        expected_test = hashlib.sha256(b"test").hexdigest()
        require(h1.hexdigest() == expected_test and h1.hexdigest() == expected_test, "Native SHA-256 failed")
        require(h2.hexdigest() == hashlib.sha256(b"other").hexdigest(), "Native SHA-256 context isolation failed")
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
        slots = _slots(obj)
        ejected_nodes = set()
        for slot in slots:
            require(
                slot.get("card") and re.fullmatch(r"disk[0-9]+(?:s[0-9]+)?", slot["node"]),
                "Use Finder to eject this drive.",
            )
            subprocess.run(["/usr/sbin/diskutil", "eject", slot["node"]], check=True,
                           stdout=subprocess.DEVNULL, timeout=30)
            m = re.match(r"^(disk[0-9]+)", slot["node"])
            if m:
                ejected_nodes.add(m.group(1))
        usb_group = obj.get("usb_group") or ""
        if usb_group:
            try:
                usb_map = _usb_storage_map(strict=True)
            except Exception:
                raise Problem(
                    "Couldn’t confirm all slots on this camera were ejected. Eject in Finder before disconnecting."
                )
            reviewed_paths = {sl.get("path", "") for sl in slots if sl.get("path")}
            siblings = set()
            for info in usb_map.values():
                if info.get("usb_id") == usb_group:
                    siblings.update(info.get("whole_disks") or [])
            sibling_failed = []
            for whole in sorted(siblings - ejected_nodes):
                if re.fullmatch(r"disk[0-9]+", whole):
                    mounts = _sibling_mounted_volumes(whole)
                    if mounts is None:
                        raise Problem(
                            "Couldn’t verify other slots on this camera before ejecting. Eject in Finder before disconnecting."
                        )
                    for mp, vname in mounts:
                        if mp not in reviewed_paths and vname.upper() != "PMHOME":
                            raise Problem(
                                "Another card on this camera was not part of this import. Eject in Finder before disconnecting."
                            )
                    try:
                        res = subprocess.run(
                            ["/usr/sbin/diskutil", "eject", whole],
                            check=False,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=15,
                        )
                        if res.returncode != 0:
                            sibling_failed.append(whole)
                    except Exception:
                        sibling_failed.append(whole)
            require(
                not sibling_failed,
                "Couldn’t eject all slots on this camera. Eject in Finder before disconnecting.",
            )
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
    with Server() as s:
        emit(**transfer(obj, sys.argv[2], cmd == "move", s, receipt, authorize, timeout=minutes * 60))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Exception as e:
        emit(event="error", message=str(e) or type(e).__name__)
        sys.exit(1)
