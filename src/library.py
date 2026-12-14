"""Short-lived, unprivileged helper. Paths in the protocol are relative to the share."""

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
import uuid
from collections import defaultdict

INBOX, SORTED, CLIPS = "incoming", "sorted", "video"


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


def check(p, read=True):
    parent, name = checkpath(p)
    with folder(parent) as fd:
        s = fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False))
        if not read:
            return s
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as f:
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
            if sys.platform.startswith("linux"):
                os.fsync(f.fileno())
                os.fsync(fd)
        require(
            fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False)) == s, "Library file changed"
        )
        return [digest, s]


def fail(e):
    raise e


def index(sizes):
    sizes = set(sizes)
    result = defaultdict(list)
    with folder(SORTED):
        pass
    for root, dirs, names in os.walk(SORTED, onerror=fail):
        dirs[:] = [
            d for d in dirs if not d.startswith(".") and not os.path.islink(os.path.join(root, d))
        ]
        for name in names:
            if name.startswith("."):
                continue
            p = os.path.join(root, name)
            try:
                s = os.lstat(p)
            except FileNotFoundError:
                continue
            if s.st_size in sizes and stat.S_ISREG(s.st_mode):
                result[str(s.st_size)].append(p)
    return result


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
                while remain:
                    data = stream.read(min(1024 * 1024, remain))
                    if not data:
                        raise EOFError("Transfer interrupted")
                    dest.write(data)
                    remain -= len(data)
                expected = stream.readline(66).strip().decode("ascii")
                dest.flush()
                os.utime(dest.fileno(), ns=(stamp, stamp))
                os.fsync(dest.fileno())
                s = fingerprint(os.fstat(dest.fileno()))
                require(s[2] == size, "Short write")
                with os.fdopen(os.open(tmp, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd), "rb") as test:
                    require(
                        fingerprint(os.fstat(test.fileno())) == s
                        and hashlib.file_digest(test, "sha256").hexdigest() == expected,
                        "Staging checksum mismatch",
                    )
                require(
                    fingerprint(os.stat(tmp, dir_fd=fd, follow_symlinks=False)) == s,
                    "Staging file changed",
                )
                dest.flush()
                publish(fd, tmp, name)
                os.fsync(fd)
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
                ans = index(*args)
            elif op == "hash":
                ans = check(*args)
            elif op == "check":
                for p, s in args[0]:
                    require(check(p, False) == s, "Changed on Unraid: " + p)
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
