"""Short-lived, unprivileged helper. Paths in the protocol are relative to the share."""

import concurrent.futures
import contextlib
import ctypes
import datetime
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import threading
import time
import uuid
from collections import defaultdict

INBOX, SORTED, CLIPS = "incoming", "sorted", "video"
CHUNK = 4 * 1024 * 1024
QUICK_CHUNK = 65536
HASH_WORKERS = min(4, os.cpu_count() or 4)
QUICK_WORKERS = min(8, os.cpu_count() or 4)
HOT_DIR_NS = 2_000_000_000

_CACHE_LOCK = threading.Lock()
_HASH_CACHE = {}
_QUICK_CACHE = {}


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def fingerprint(s):
    require(stat.S_ISREG(s.st_mode) and s.st_size > 0, "Expected a non-empty regular file")
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def leaf(x):
    require(
        isinstance(x, str)
        and 0 < len(x.encode()) <= 255
        and not x.startswith(".")
        and not re.search(r"[\x00-\x1f/\\:]", x),
        "Invalid filename",
    )
    return x


@contextlib.contextmanager
def folder(path, make=False):
    fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
    try:
        dev = os.fstat(fd).st_dev
        for part in path.split("/"):
            leaf(part)
            if make:
                try:
                    os.mkdir(part, 0o775, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            sub = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = sub
            require(os.fstat(fd).st_dev == dev, "Nested mount in library")
        yield fd
    finally:
        os.close(fd)


def checkpath(p):
    require(p.startswith(SORTED + "/") and len(p.split("/")) >= 3, "Outside sorted library")
    return p.rsplit("/", 1)[0], leaf(p.split("/")[-1])


def quick_digest_file(f, size):
    h = hashlib.sha256(str(size).encode("ascii") + b":")
    if size <= QUICK_CHUNK * 3:
        f.seek(0)
        chunk = f.read(size)
        require(len(chunk) == size, "Short read during fingerprint")
        h.update(chunk)
    else:
        for offset in (0, (size - QUICK_CHUNK) // 2, size - QUICK_CHUNK):
            f.seek(offset)
            chunk = f.read(QUICK_CHUNK)
            require(len(chunk) == QUICK_CHUNK, "Short read during fingerprint")
            h.update(chunk)
    return h.hexdigest()


def quick_check(p):
    parent, name = checkpath(p)
    with folder(parent) as fd:
        s = fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False))
        key = tuple(s)
        with _CACHE_LOCK:
            cached = _QUICK_CACHE.get(p)
        if cached and cached[0] == key:
            return [cached[1], s]
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as f:
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
            digest = quick_digest_file(f, s[2])
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
        require(
            fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False)) == s, "Library file changed"
        )
        with _CACHE_LOCK:
            _QUICK_CACHE[p] = (key, digest)
        return [digest, s]


def check(p, read=True, sync=True):
    parent, name = checkpath(p)
    with folder(parent) as fd:
        s = fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False))
        if not read:
            return s
        key = tuple(s)
        if not sync:
            with _CACHE_LOCK:
                cached = _HASH_CACHE.get(p)
            if cached and cached[0] == key:
                return [cached[1], s]
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as f:
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
            if sync and sys.platform.startswith("linux"):
                os.fsync(f.fileno())
                os.fsync(fd)
        require(
            fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False)) == s, "Library file changed"
        )
        with _CACHE_LOCK:
            _HASH_CACHE[p] = (key, digest)
        return [digest, s]


def quick_many(paths):
    unique = list(dict.fromkeys(paths))
    if not unique:
        return {}

    def one(p):
        try:
            return p, quick_check(p)
        except (FileNotFoundError, ValueError, OSError):
            return p, None

    if len(unique) == 1:
        p, val = one(unique[0])
        return {p: val} if val is not None else {}
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(QUICK_WORKERS, len(unique))) as pool:
        for p, val in pool.map(one, unique):
            if val is not None:
                out[p] = val
    return out


def hash_many(paths, sync=False):
    unique = list(dict.fromkeys(paths))
    if not unique:
        return {}

    def one(p):
        try:
            return p, check(p, True, sync)
        except (FileNotFoundError, ValueError, OSError):
            if sync:
                raise
            return p, None

    if len(unique) == 1:
        p, val = one(unique[0])
        return {p: val} if val is not None else {}
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(HASH_WORKERS, len(unique))) as pool:
        for p, val in pool.map(one, unique):
            if val is not None:
                out[p] = val
    return out


def _scan_dir(path, sizes, result):
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                name = entry.name
                if name.startswith("."):
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        _scan_dir(entry.path, sizes, result)
                    elif entry.is_file(follow_symlinks=False):
                        s = entry.stat(follow_symlinks=False)
                        if s.st_size in sizes and stat.S_ISREG(s.st_mode):
                            result[str(s.st_size)].append(entry.path)
                except FileNotFoundError:
                    continue
    except FileNotFoundError:
        return


def index(sizes, days=None):
    sizes = set(sizes)
    result = defaultdict(list)
    with folder(SORTED):
        pass
    if days:
        for day in dict.fromkeys(days):
            leaf(day)
            target = os.path.join(SORTED, day)
            try:
                st = os.lstat(target)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(st.st_mode):
                _scan_dir(target, sizes, result)
    else:
        _scan_dir(SORTED, sizes, result)
    return result


def index_since(sizes, prev_mtimes=None):
    sizes = set(sizes)
    prev = prev_mtimes or {}
    result = defaultdict(list)
    new_mtimes = {}
    now_ns = time.time_ns()
    with folder(SORTED):
        pass

    def walk(cur, depth):
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(st.st_mode):
            return
        mtime = st.st_mtime_ns
        cold = (now_ns - mtime) >= HOT_DIR_NS
        if cold:
            new_mtimes[cur] = mtime
        if depth >= 2 and cold and prev.get(cur) == mtime:
            return
        try:
            with os.scandir(cur) as entries:
                for entry in entries:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            walk(entry.path, depth + 1)
                        elif entry.is_file(follow_symlinks=False):
                            s = entry.stat(follow_symlinks=False)
                            if s.st_size in sizes and stat.S_ISREG(s.st_mode):
                                result[str(s.st_size)].append(entry.path)
                    except FileNotFoundError:
                        continue
        except FileNotFoundError:
            return

    walk(SORTED, 0)
    return {"matches": result, "mtimes": new_mtimes}


def listdir(parent):
    require(
        isinstance(parent, str)
        and (parent == INBOX or parent == "quarantine" or parent.startswith(SORTED + "/")),
        "Invalid folder",
    )
    try:
        with folder(parent) as fd:
            return {n.casefold(): n for n in os.listdir(fd) if not n.startswith(".")}
    except FileNotFoundError:
        return {}


def space():
    st = os.statvfs(".")
    return {"free": st.f_bavail * st.f_frsize, "total": st.f_blocks * st.f_frsize}


def publish(fd, a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    fn = libc.renameat2 if sys.platform.startswith("linux") else libc.renameatx_np
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(fd, os.fsencode(a), fd, os.fsencode(b), 1 if sys.platform.startswith("linux") else 4):
        n = ctypes.get_errno()
        raise OSError(n, os.strerror(n), b)


def send(obj):
    print(json.dumps(obj, ensure_ascii=True), flush=True)


def store(p, size, stamp, stream):
    parent, name = p.rsplit("/", 1)
    leaf(name)
    if parent != INBOX:
        require(re.fullmatch(re.escape(SORTED) + r"/\d{4}-\d\d-\d\d/" + re.escape(CLIPS), parent), "Invalid video destination")
        datetime.date.fromisoformat(parent.split("/")[1])
    require(0 < size < 2**50, "Invalid media length")
    with folder(parent, parent != INBOX) as fd:
        tmp = ".tmp.move-copy-" + uuid.uuid4().hex + ".part"
        with os.fdopen(
            os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o664, dir_fd=fd), "wb"
        ) as dest:
            try:
                send("ready")
                remain = size
                h = hashlib.sha256()
                while remain:
                    data = stream.read(min(CHUNK, remain))
                    if not data:
                        raise EOFError("Transfer interrupted")
                    h.update(data)
                    dest.write(data)
                    remain -= len(data)
                expected = stream.readline(66).strip().decode("ascii")
                require(h.hexdigest() == expected, "Staging checksum mismatch")
                dest.flush()
                os.utime(dest.fileno(), ns=(stamp, stamp))
                os.fsync(dest.fileno())
                s = fingerprint(os.fstat(dest.fileno()))
                require(s[2] == size, "Short write")
                require(
                    fingerprint(os.stat(tmp, dir_fd=fd, follow_symlinks=False)) == s,
                    "Staging file changed",
                )
                publish(fd, tmp, name)
                os.fsync(fd)
                if p.startswith(SORTED + "/"):
                    try:
                        s_after = fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False))
                        with _CACHE_LOCK:
                            _HASH_CACHE[p] = (tuple(s_after), expected)
                    except OSError:
                        pass
                return expected
            finally:
                try:
                    if os.path.samestat(
                        os.stat(tmp, dir_fd=fd, follow_symlinks=False), os.fstat(dest.fileno())
                    ):
                        os.unlink(tmp, dir_fd=fd)
                except FileNotFoundError:
                    pass


def serve():
    os.umask(0o002)
    stream = sys.stdin.buffer
    for line in stream:
        try:
            op, *args = json.loads(line)
            if op == "index":
                ans = index(args[0], args[1] if len(args) > 1 else None)
            elif op == "index_since":
                ans = index_since(args[0], args[1] if len(args) > 1 else None)
            elif op == "hash":
                ans = check(args[0], True, args[1] if len(args) > 1 else True)
            elif op == "hash_many":
                ans = hash_many(args[0], args[1] if len(args) > 1 else False)
            elif op == "quick":
                ans = quick_check(args[0])
            elif op == "quick_many":
                ans = quick_many(args[0])
            elif op == "listdir":
                ans = listdir(args[0])
            elif op == "space":
                ans = space()
            elif op == "check":
                for p, s in args[0]:
                    require(check(p, False) == s, "File changed: " + p)
                ans = True
            elif op == "exists":
                p = args[0]
                parent, name = p.rsplit("/", 1)
                leaf(name)
                require(parent == INBOX or parent.startswith(SORTED + "/"), "Invalid folder")
                try:
                    with folder(parent) as fd:
                        ans = any(n.casefold() == name.casefold() for n in os.listdir(fd))
                except FileNotFoundError:
                    ans = False
            elif op == "store":
                ans = store(*args, stream)
            elif op == "lock":
                lock = os.open(".", os.O_DIRECTORY | os.O_RDONLY)
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                ans = True
            elif op == "ping":
                with folder(INBOX), folder(SORTED):
                    pass
                ans = True
            else:
                raise ValueError("Unknown library request")
            send(ans)
        except Exception as e:
            send({"error": str(e) or type(e).__name__})
            return


if __name__ == "__main__":
    if len(sys.argv) > 1:
        INBOX, SORTED, CLIPS = map(leaf, sys.argv[1:])
    serve()
