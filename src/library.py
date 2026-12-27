"""Short-lived, unprivileged helper. Paths in the protocol are relative to the share."""

import concurrent.futures
import contextlib
import ctypes
import datetime
import errno
import fcntl
import hashlib
import json
import os
import re
try:
    import sqlite3
except ImportError:
    sqlite3 = None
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
CACHE_SCHEMA = 2
CACHE_TTL_SEC = 30 * 86400
CACHE_MAX_ROWS = 250_000

_CACHE_LOCK = threading.Lock()
_DB_LOCK = threading.Lock()
_HASH_CACHE = {}
_QUICK_CACHE = {}
_PENDING = {}
_DB = None
_DB_FAILED = False
_LOCK_FD = None
_LOCK_FILE = ".move-copy.lock"


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _valid_hex64(val):
    return isinstance(val, str) and bool(_HEX64.match(val))


def _s64(v):
    return v - (1 << 64) if v >= (1 << 63) else v


def _db_key(key):
    return tuple(_s64(int(x)) for x in key)


def _unlink_db_files(db_path):
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            os.unlink(db_path + suffix)
        except OSError:
            pass


def _open_cache_dir(uid):
    cache_dir = f"/tmp/move-copy-cache-{uid}"
    try:
        os.mkdir(cache_dir, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(cache_dir)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid or (st.st_mode & 0o077) != 0:
        return None
    return cache_dir


def _rebuild_corrupt_db(cache_dir, db_path):
    lock_path = os.path.join(cache_dir, ".maint.lock")
    lock_fd = None
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _unlink_db_files(db_path)
        return True
    except OSError:
        return False
    finally:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass


def _get_db():
    global _DB, _DB_FAILED
    if _DB is not None or _DB_FAILED or sqlite3 is None:
        return _DB
    try:
        uid = os.getuid()
        cache_dir = _open_cache_dir(uid)
        if cache_dir is None:
            _DB_FAILED = True
            return None
        lib_id = hashlib.sha256(os.path.realpath(".").encode("utf-8", "surrogateescape")).hexdigest()[:12]
        db_path = os.path.join(cache_dir, f"lib-{lib_id}.sqlite3")
        for attempt in (0, 1):
            conn = None
            try:
                if os.path.lexists(db_path):
                    st = os.lstat(db_path)
                    if (
                        not stat.S_ISREG(st.st_mode)
                        or st.st_uid != uid
                        or (st.st_mode & 0o077) != 0
                        or st.st_nlink != 1
                    ):
                        _DB_FAILED = True
                        return None
                else:
                    try:
                        fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                        os.close(fd)
                    except FileExistsError:
                        st = os.lstat(db_path)
                        if (
                            not stat.S_ISREG(st.st_mode)
                            or st.st_uid != uid
                            or (st.st_mode & 0o077) != 0
                            or st.st_nlink != 1
                        ):
                            _DB_FAILED = True
                            return None
                conn = sqlite3.connect(db_path, timeout=0.25, check_same_thread=False, isolation_level=None)
                conn.execute("PRAGMA busy_timeout=250")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("BEGIN IMMEDIATE")
                ver = conn.execute("PRAGMA user_version").fetchone()[0]
                if ver not in (0, CACHE_SCHEMA):
                    raise sqlite3.DatabaseError("schema mismatch")
                if ver == 0:
                    tbl = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='hashes'"
                    ).fetchone()
                    if tbl is not None:
                        raise sqlite3.DatabaseError("unversioned legacy schema")
                qc = conn.execute("PRAGMA quick_check").fetchone()
                if not qc or qc[0] != "ok":
                    raise sqlite3.DatabaseError("corrupt cache")
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS hashes (
                        path BLOB PRIMARY KEY,
                        dev INTEGER NOT NULL,
                        ino INTEGER NOT NULL,
                        size INTEGER NOT NULL,
                        mtime_ns INTEGER NOT NULL,
                        ctime_ns INTEGER NOT NULL,
                        quick TEXT,
                        sha256 TEXT,
                        last_seen INTEGER NOT NULL
                    )"""
                )
                conn.execute(f"PRAGMA user_version = {CACHE_SCHEMA}")
                now = int(time.time())
                conn.execute("DELETE FROM hashes WHERE last_seen < ?", (now - CACHE_TTL_SEC,))
                cnt = conn.execute("SELECT COUNT(*) FROM hashes").fetchone()[0]
                if cnt > CACHE_MAX_ROWS:
                    conn.execute(
                        "DELETE FROM hashes WHERE path IN ("
                        "SELECT path FROM hashes ORDER BY last_seen ASC LIMIT ?)",
                        (cnt - CACHE_MAX_ROWS,),
                    )
                conn.execute("COMMIT")
                _DB = conn
                return _DB
            except sqlite3.OperationalError:
                # Never unlink a live database on SQLITE_BUSY / lock contention; fall back cleanly.
                if conn is not None:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                    try:
                        conn.close()
                    except Exception:
                        pass
                return None
            except sqlite3.DatabaseError:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                if attempt == 0 and _rebuild_corrupt_db(cache_dir, db_path):
                    continue
                _DB_FAILED = True
                _DB = None
                return None
            except Exception:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                _DB_FAILED = True
                _DB = None
                return None
    except Exception:
        _DB_FAILED = True
        _DB = None
    return _DB


def _cache_get(p, key, kind):
    mem = _QUICK_CACHE if kind == "quick" else _HASH_CACHE
    with _CACHE_LOCK:
        cached = mem.get(p)
        if cached and cached[0] == key:
            return cached[1]
    with _DB_LOCK:
        db = _get_db()
        if db is None:
            return None
        try:
            row = db.execute(
                "SELECT quick, sha256 FROM hashes "
                "WHERE path=? AND dev=? AND ino=? AND size=? AND mtime_ns=? AND ctime_ns=?",
                (os.fsencode(p), *_db_key(key)),
            ).fetchone()
        except Exception:
            return None
    if not row:
        return None
    qval, hval = row
    qok = qval if _valid_hex64(qval) else None
    hok = hval if _valid_hex64(hval) else None
    with _CACHE_LOCK:
        if qok:
            _QUICK_CACHE[p] = (key, qok)
        if hok:
            _HASH_CACHE[p] = (key, hok)
    return qok if kind == "quick" else hok


def _cache_put(p, key, quick=None, sha256=None, commit=True):
    with _CACHE_LOCK:
        if quick is not None:
            _QUICK_CACHE[p] = (key, quick)
        if sha256 is not None:
            _HASH_CACHE[p] = (key, sha256)
        prev = _PENDING.get(p)
        if prev and prev[0] == key:
            _PENDING[p] = (key, quick if quick is not None else prev[1], sha256 if sha256 is not None else prev[2])
        else:
            _PENDING[p] = (key, quick, sha256)
    if commit:
        _cache_commit()


def _cache_commit():
    with _CACHE_LOCK:
        if not _PENDING:
            return
        batch = list(_PENDING.items())
        _PENDING.clear()
    now = int(time.time())
    rows = [(os.fsencode(p), *_db_key(key), qval, hval, now) for p, (key, qval, hval) in batch]
    with _DB_LOCK:
        db = _get_db()
        if db is None:
            return
        try:
            db.execute("BEGIN IMMEDIATE")
            db.executemany(
                """INSERT INTO hashes (path, dev, ino, size, mtime_ns, ctime_ns, quick, sha256, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    quick = CASE
                        WHEN excluded.quick IS NOT NULL THEN excluded.quick
                        WHEN hashes.dev=excluded.dev AND hashes.ino=excluded.ino
                             AND hashes.size=excluded.size AND hashes.mtime_ns=excluded.mtime_ns
                             AND hashes.ctime_ns=excluded.ctime_ns THEN hashes.quick
                        ELSE NULL
                    END,
                    sha256 = CASE
                        WHEN excluded.sha256 IS NOT NULL THEN excluded.sha256
                        WHEN hashes.dev=excluded.dev AND hashes.ino=excluded.ino
                             AND hashes.size=excluded.size AND hashes.mtime_ns=excluded.mtime_ns
                             AND hashes.ctime_ns=excluded.ctime_ns THEN hashes.sha256
                        ELSE NULL
                    END,
                    dev=excluded.dev, ino=excluded.ino, size=excluded.size,
                    mtime_ns=excluded.mtime_ns, ctime_ns=excluded.ctime_ns,
                    last_seen=excluded.last_seen""",
                rows,
            )
            db.execute("COMMIT")
        except Exception:
            try:
                db.execute("ROLLBACK")
            except Exception:
                pass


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


_COLD_CACHE = {"key": None, "val": None}


def _cold_root():
    env = os.environ.get("MC_COLD_ROOT", "")
    key = (os.getcwd(), env)
    if _COLD_CACHE["key"] == key:
        return _COLD_CACHE["val"]
    val = None
    if env:
        try:
            real = os.path.realpath(env)
            if os.path.isdir(real) and not os.path.islink(env):
                val = real
        except OSError:
            val = None
    elif sys.platform.startswith("linux"):
        try:
            cwd = os.path.realpath(".")
            parts = cwd.split("/")
            if len(parts) == 4 and parts[0] == "" and parts[1] == "mnt" and parts[2] not in ("user", "user0", "disks", "remotes"):
                cand = f"/mnt/user0/{parts[3]}"
                if os.path.isdir(cand) and not os.path.islink(cand) and os.path.realpath(cand) == cand:
                    val = cand
        except OSError:
            val = None
    _COLD_CACHE["key"] = key
    _COLD_CACHE["val"] = val
    return val


def _load_cold_index():
    idx_path = os.path.join(".panel", "cold-index.json")
    try:
        st = os.lstat(idx_path)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > 64 * 1024 * 1024:
            return None
        with open(idx_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            return None
        out = {}
        for rel, meta in raw.items():
            if not isinstance(rel, str) or rel.startswith("/") or ".." in rel.split("/"):
                continue
            if isinstance(meta, list) and len(meta) >= 1 and isinstance(meta[0], int) and meta[0] > 0:
                out[rel] = meta[0]
        return out
    except (OSError, ValueError):
        return None


@contextlib.contextmanager
def folder(path, make=False, base="."):
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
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


@contextlib.contextmanager
def _open_sorted_file(parent, name):
    def _open_on(base):
        dir_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        try:
            dev = os.fstat(dir_fd).st_dev
            for part in parent.split("/"):
                leaf(part)
                sub = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = sub
                require(os.fstat(dir_fd).st_dev == dev, "Nested mount in library")
            s = fingerprint(os.stat(name, dir_fd=dir_fd, follow_symlinks=False))
            return dir_fd, s
        except Exception:
            os.close(dir_fd)
            raise

    try:
        fd, s = _open_on(".")
    except FileNotFoundError:
        cold = _cold_root()
        if not cold or not (parent == SORTED or parent.startswith(SORTED + "/")):
            raise
        fd, s = _open_on(cold)
    try:
        yield fd, s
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


def quick_check(p, commit=True):
    parent, name = checkpath(p)
    with _open_sorted_file(parent, name) as (fd, s):
        key = tuple(s)
        cached = _cache_get(p, key, "quick")
        if cached is not None:
            return [cached, s]
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as f:
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
            digest = quick_digest_file(f, s[2])
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
        require(
            fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False)) == s, "Library file changed"
        )
        _cache_put(p, key, quick=digest, commit=commit)
        return [digest, s]


def _rolling_quick_and_full(f, size):
    """Single-pass full SHA-256 + quick fingerprint matching quick_digest_file(f, size)."""
    full = hashlib.sha256()
    quick = hashlib.sha256(str(size).encode("ascii") + b":")
    if size <= QUICK_CHUNK * 3:
        pos = 0
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            full.update(chunk)
            quick.update(chunk)
            pos += len(chunk)
        require(pos == size, "Short read during fingerprint")
        return full.hexdigest(), quick.hexdigest()
    mid = (size - QUICK_CHUNK) // 2
    end_start = size - QUICK_CHUNK
    regions = [(0, QUICK_CHUNK), (mid, mid + QUICK_CHUNK), (end_start, size)]
    captured = [bytearray(), bytearray(), bytearray()]
    pos = 0
    while True:
        chunk = f.read(CHUNK)
        if not chunk:
            break
        cend = pos + len(chunk)
        full.update(chunk)
        for ri, (rs, re_) in enumerate(regions):
            lo = max(pos, rs)
            hi = min(cend, re_)
            if lo < hi:
                captured[ri].extend(chunk[lo - pos : hi - pos])
        pos = cend
    require(pos == size, "Short read during fingerprint")
    for part in captured:
        require(len(part) == QUICK_CHUNK, "Short read during fingerprint")
        quick.update(part)
    return full.hexdigest(), quick.hexdigest()


def check_with_quick(p, sync=True, commit=True):
    """Uncached single-pass authoritative SHA-256 + quick digest from the exact same read."""
    parent, name = checkpath(p)
    with _open_sorted_file(parent, name) as (fd, s):
        key = tuple(s)
        with os.fdopen(
            os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as f:
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
            sha_digest, quick_digest = _rolling_quick_and_full(f, s[2])
            require(fingerprint(os.fstat(f.fileno())) == s, "Library file changed")
            if sync and sys.platform.startswith("linux"):
                os.fsync(f.fileno())
                os.fsync(fd)
        require(
            fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False)) == s, "Library file changed"
        )
        _cache_put(p, key, quick=quick_digest, sha256=sha_digest, commit=commit)
        return [sha_digest, s, quick_digest]


def hash_quick_many(paths, sync=True):
    unique = list(dict.fromkeys(paths))
    if not unique:
        return {}

    def one(p):
        try:
            return p, check_with_quick(p, sync, commit=False)
        except (FileNotFoundError, ValueError, OSError):
            if sync:
                raise
            return p, None

    if len(unique) == 1:
        p, val = one(unique[0])
        _cache_commit()
        return {p: val} if val is not None else {}
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(HASH_WORKERS, len(unique))) as pool:
        for p, val in pool.map(one, unique):
            if val is not None:
                out[p] = val
    _cache_commit()
    return out


def check(p, read=True, sync=True, commit=True):
    parent, name = checkpath(p)
    with _open_sorted_file(parent, name) as (fd, s):
        if not read:
            return s
        key = tuple(s)
        if not sync:
            cached = _cache_get(p, key, "sha256")
            if cached is not None:
                return [cached, s]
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
        _cache_put(p, key, sha256=digest, commit=commit)
        return [digest, s]


def quick_many(paths):
    unique = list(dict.fromkeys(paths))
    if not unique:
        return {}

    def one(p):
        try:
            return p, quick_check(p, commit=False)
        except (FileNotFoundError, ValueError, OSError):
            return p, None

    if len(unique) == 1:
        p, val = one(unique[0])
        _cache_commit()
        return {p: val} if val is not None else {}
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(QUICK_WORKERS, len(unique))) as pool:
        for p, val in pool.map(one, unique):
            if val is not None:
                out[p] = val
    _cache_commit()
    return out


def hash_many(paths, sync=False):
    unique = list(dict.fromkeys(paths))
    if not unique:
        return {}

    def one(p):
        try:
            return p, check(p, True, sync, commit=False)
        except (FileNotFoundError, ValueError, OSError):
            if sync:
                raise
            return p, None

    if len(unique) == 1:
        p, val = one(unique[0])
        _cache_commit()
        return {p: val} if val is not None else {}
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(HASH_WORKERS, len(unique))) as pool:
        for p, val in pool.map(one, unique):
            if val is not None:
                out[p] = val
    _cache_commit()
    return out


def _scan_dir(path, sizes, result, prefix=None):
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
                        sub_prefix = f"{prefix}/{name}" if prefix is not None else None
                        _scan_dir(entry.path, sizes, result, prefix=sub_prefix)
                    elif entry.is_file(follow_symlinks=False):
                        s = entry.stat(follow_symlinks=False)
                        if s.st_size in sizes and stat.S_ISREG(s.st_mode):
                            norm = f"{prefix}/{name}" if prefix is not None else entry.path
                            result[str(s.st_size)].append(norm)
                except FileNotFoundError:
                    continue
    except FileNotFoundError:
        return


def index(sizes, days=None):
    sizes = set(sizes)
    result = defaultdict(list)
    with folder(SORTED):
        pass
    day_set = set(dict.fromkeys(days)) if days else None
    if day_set:
        for day in day_set:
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
    cold = _cold_root()
    if cold:
        seen = {p for paths in result.values() for p in paths}
        cold_idx = _load_cold_index()
        if cold_idx is not None:
            for rel, sz in cold_idx.items():
                if sz not in sizes:
                    continue
                if day_set and rel.split("/", 1)[0] not in day_set:
                    continue
                norm = f"{SORTED}/{rel}"
                if norm not in seen:
                    result[str(sz)].append(norm)
                    seen.add(norm)
        else:
            cold_tmp = defaultdict(list)
            cold_sorted = os.path.join(cold, SORTED)
            if day_set:
                for day in day_set:
                    target = os.path.join(cold_sorted, day)
                    try:
                        st = os.lstat(target)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        _scan_dir(target, sizes, cold_tmp, prefix=f"{SORTED}/{day}")
            else:
                _scan_dir(cold_sorted, sizes, cold_tmp, prefix=SORTED)
            for sz_k, paths in cold_tmp.items():
                for norm in paths:
                    if norm not in seen:
                        result[sz_k].append(norm)
                        seen.add(norm)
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
    out = {}
    try:
        with folder(parent) as fd:
            out = {n.casefold(): n for n in os.listdir(fd) if not n.startswith(".")}
    except FileNotFoundError:
        out = {}
    if parent.startswith(SORTED + "/"):
        cold = _cold_root()
        if cold:
            cold_idx = _load_cold_index()
            if cold_idx is not None:
                sub = parent[len(SORTED) + 1:] + "/"
                for rel in cold_idx:
                    if rel.startswith(sub):
                        rest = rel[len(sub):]
                        if "/" not in rest and not rest.startswith("."):
                            out.setdefault(rest.casefold(), rest)
            else:
                try:
                    with folder(parent, base=cold) as fd:
                        for n in os.listdir(fd):
                            if not n.startswith("."):
                                out.setdefault(n.casefold(), n)
                except FileNotFoundError:
                    pass
    return out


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


def _verify_primary_lock(token):
    require(isinstance(token, str) and bool(_HEX64.match(token) or re.fullmatch(r"[0-9a-f]{32}", token)), "Invalid lock token")
    fd = os.open(_LOCK_FILE, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raw = os.read(fd, 128).decode("ascii", "ignore").strip()
            require(raw == token, "Primary library lock lost")
            return
        fcntl.flock(fd, fcntl.LOCK_UN)
        raise ValueError("Primary library lock lost")
    finally:
        os.close(fd)


def store(p, size, stamp, stream, lock_token=None):
    parent, name = p.rsplit("/", 1)
    leaf(name)
    if parent != INBOX:
        require(re.fullmatch(re.escape(SORTED) + r"/\d{4}-\d\d-\d\d/" + re.escape(CLIPS), parent), "Invalid video destination")
        datetime.date.fromisoformat(parent.split("/")[1])
    require(0 < size < 2**50, "Invalid media length")
    if lock_token is not None:
        _verify_primary_lock(lock_token)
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
                if lock_token is not None:
                    _verify_primary_lock(lock_token)
                publish(fd, tmp, name)
                os.fsync(fd)
                if p.startswith(SORTED + "/"):
                    try:
                        s_after = fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False))
                        if s_after[:4] == s[:4]:
                            _cache_put(p, tuple(s_after), sha256=expected, commit=True)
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
    global _LOCK_FD
    os.umask(0o002)
    stream = sys.stdin.buffer
    try:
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
                elif op == "hash_quick_many":
                    ans = hash_quick_many(args[0], args[1] if len(args) > 1 else True)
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
                    if not ans and parent.startswith(SORTED + "/"):
                        ans = name.casefold() in listdir(parent)
                elif op == "store":
                    ans = store(args[0], args[1], args[2], stream, args[3] if len(args) > 3 else None)
                elif op == "lock":
                    if _LOCK_FD is not None:
                        try:
                            os.close(_LOCK_FD)
                        except OSError:
                            pass
                        _LOCK_FD = None
                    try:
                        lock = os.open(_LOCK_FILE, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                    except OSError as exc:
                        if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                            raise
                        # Fall back to locking the library directory itself when root is read-only.
                        lock = os.open(".", os.O_DIRECTORY | os.O_RDONLY)
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except Exception:
                            os.close(lock)
                            raise
                        _LOCK_FD = lock
                        ans = True
                    else:
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            token = uuid.uuid4().hex
                            os.ftruncate(lock, 0)
                            os.lseek(lock, 0, os.SEEK_SET)
                            os.write(lock, (token + "\n").encode("ascii"))
                            os.fsync(lock)
                        except Exception:
                            os.close(lock)
                            raise
                        _LOCK_FD = lock
                        ans = token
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
    finally:
        if _LOCK_FD is not None:
            try:
                os.close(_LOCK_FD)
            except OSError:
                pass
            _LOCK_FD = None
        _cache_commit()
        with _DB_LOCK:
            if _DB is not None:
                try:
                    _DB.close()
                except Exception:
                    pass


if __name__ == "__main__":
    if len(sys.argv) > 1:
        INBOX, SORTED, CLIPS = map(leaf, sys.argv[1:])
    serve()
