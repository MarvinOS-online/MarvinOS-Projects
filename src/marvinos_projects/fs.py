"""Confined, symlink-free file access and atomic writes."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import os
import secrets
import stat

from .errors import ProjectsError, conflict, forbidden, invalid, not_found

META = ".marvinos-project"
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
SYSTEM_ROOTS = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/root", "/run",
                "/sbin", "/sys", "/usr", "/var", "/opt", "/snap", "/srv")


def within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def split_rel(rel, *, allow_empty=False, allow_hidden=False) -> list[str]:
    """Validate a project-relative path and return its parts."""
    if not isinstance(rel, str):
        raise invalid("A path must be text")
    if "\x00" in rel or len(rel) > 4096:
        raise invalid("That path is not valid")
    if rel.startswith("/") or rel.startswith("~"):
        raise forbidden("Use a path inside the project")
    if "\\" in rel:
        raise invalid("Backslashes are not allowed in paths")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    for p in parts:
        if p == "..":
            raise forbidden("'..' is not allowed in paths")
        if len(p.encode("utf-8", "surrogatepass")) > 255:
            raise invalid("A file or folder name is too long")
        if p.startswith(".") and not allow_hidden:
            raise forbidden(f"Hidden files and folders such as '{p}' are off limits")
    if not parts and not allow_empty:
        raise invalid("A path is required")
    return parts


def os_error(exc: OSError, what: str) -> ProjectsError:
    if exc.errno == errno.ENOENT:
        return not_found(f"{what} was not found")
    if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
        return forbidden(f"{what} is a link or not a regular path, so it is off limits")
    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return forbidden(f"Permission denied for {what}")
    if exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return ProjectsError(507, "There is not enough disk space")
    if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
        return conflict(f"{what} already exists")
    if exc.errno == errno.EXDEV:
        return conflict(f"{what} is on another disk and cannot be moved there")
    return conflict(f"Cannot access {what}: {exc.strerror or exc}")


@contextlib.contextmanager
def open_dir(root: str, parts=(), create=False):
    """Open a folder below root without following any symlink."""
    what = "/".join(parts) or os.path.basename(root)
    try:
        fd = os.open(root, _DIR)
    except OSError as exc:
        raise os_error(exc, what) from None
    try:
        # Roots are resolved paths. A difference means a parent folder was swapped for a link.
        try:
            real = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            real = root
        if real != root and root.startswith("/") and os.path.normpath(root) == root:
            raise forbidden(f"{what} is reached through a link, so it is off limits")
        for p in parts:
            try:
                try:
                    nxt = os.open(p, _DIR, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(p, 0o755, dir_fd=fd)
                    nxt = os.open(p, _DIR, dir_fd=fd)
            except OSError as exc:
                raise os_error(exc, what) from None
            os.close(fd)
            fd = nxt
        yield fd
    finally:
        os.close(fd)


def open_file(root: str, parts):
    """Return a binary file object for a regular file below root."""
    what = "/".join(parts)
    with open_dir(root, parts[:-1]) as dfd:
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        except OSError as exc:
            raise os_error(exc, what) from None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise invalid(f"{what} is not a regular file")
    return os.fdopen(fd, "rb")


def lstat(root: str, parts):
    with open_dir(root, parts[:-1]) as dfd:
        try:
            st = os.stat(parts[-1], dir_fd=dfd, follow_symlinks=False)
        except OSError as exc:
            raise os_error(exc, "/".join(parts)) from None
    if stat.S_ISLNK(st.st_mode):
        raise forbidden(f"{'/'.join(parts)} is a link, so it is off limits")
    return st


def read_bytes(root, parts, limit: int) -> bytes:
    with open_file(root, parts) as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise ProjectsError(413, f"{'/'.join(parts)} is too large")
    return data


def hash_file(root, parts) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with open_file(root, parts) as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _write_tmp(dfd, source, mode, limit=None):
    tmp = f".mp-{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=dfd)
    h = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            if isinstance(source, str):
                source = source.encode("utf-8", "replace")
            chunks = [source] if isinstance(source, (bytes, bytearray)) else iter(lambda: source.read(1 << 20), b"")
            for chunk in chunks:
                size += len(chunk)
                if limit is not None and size > limit:
                    raise ProjectsError(413, "That file is too large")
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dfd)
        raise
    return tmp, h.hexdigest(), size


def replace(root, parts, data, mode=0o644, create=True):
    """Atomically replace a file. Only for files this service owns."""
    what = "/".join(parts)
    with open_dir(root, parts[:-1], create=create) as dfd:
        try:
            tmp, _, _ = _write_tmp(dfd, data, mode)
            try:
                os.replace(tmp, parts[-1], src_dir_fd=dfd, dst_dir_fd=dfd)
            except BaseException:
                os.unlink(tmp, dir_fd=dfd)
                raise
            os.fsync(dfd)
        except OSError as exc:
            raise os_error(exc, what) from None


def rename_noreplace(sfd, src, dfd, dst):
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "renameat2", None)
    if fn is None:
        raise OSError(errno.ENOSYS, "renameat2 unavailable")
    if fn(sfd, os.fsencode(src), dfd, os.fsencode(dst), 1) != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e))


def numbered(name: str, n: int) -> str:
    if n == 1:
        return name
    stem, ext = os.path.splitext(name)
    return f"{stem}-{n}{ext}"


def publish(root, folder, name, source, *, limit=None, mode=0o644, exact=False):
    """Create a new file, never replacing one. Returns (name, sha256, size)."""
    what = "/".join([*folder, name])
    with open_dir(root, folder, create=True) as dfd:
        try:
            tmp, sha, size = _write_tmp(dfd, source, mode, limit)
            try:
                for n in range(1, 10000):
                    cand = numbered(name, n)
                    try:
                        try:
                            os.link(tmp, cand, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
                        except OSError as exc:
                            if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.EMLINK, errno.ENOSYS):
                                raise
                            rename_noreplace(dfd, tmp, dfd, cand)
                        os.fsync(dfd)
                        return cand, sha, size
                    except FileExistsError:
                        if exact:
                            raise
                raise conflict(f"Too many files named {name}")
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp, dir_fd=dfd)
        except OSError as exc:
            raise os_error(exc, what) from None


def append_line(root, parts, line: str):
    with open_dir(root, parts[:-1]) as dfd:
        try:
            fd = os.open(parts[-1], os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         0o644, dir_fd=dfd)
        except OSError as exc:
            raise os_error(exc, "/".join(parts)) from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise forbidden("The asset record is not a regular file")
            if st.st_nlink > 1:
                raise forbidden("The asset record is hard-linked to another file, so it is off limits")
            data = (line.rstrip("\n") + "\n").encode("utf-8", "replace")
            if st.st_size and os.pread(fd, 1, st.st_size - 1) != b"\n":
                data = b"\n" + data  # close off a torn line
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        except OSError as exc:
            raise os_error(exc, "/".join(parts)) from None
        finally:
            os.close(fd)


def listdir(root, parts=()):
    """Visible, non-symlink entries as (name, stat)."""
    out = []
    with open_dir(root, parts) as dfd:
        with os.scandir(dfd) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                try:
                    e.name.encode("utf-8")
                    st = e.stat(follow_symlinks=False)
                except (OSError, UnicodeEncodeError):
                    continue
                if stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode):
                    out.append((e.name, st))
    out.sort(key=lambda x: x[0].lower())
    return out


def walk(root, parts=(), *, skip=None, limit=20000):
    """Yield (parts, stat) for visible files. skip(parts) prunes folders."""
    stack = [list(parts)]
    seen = 0
    while stack:
        cur = stack.pop()
        try:
            entries = listdir(root, cur)
        except ProjectsError:
            continue
        for name, st in entries:
            p = [*cur, name]
            if stat.S_ISDIR(st.st_mode):
                if len(p) < 32 and not (skip and skip(p)):
                    stack.append(p)
            else:
                seen += 1
                if seen > limit:
                    return
                yield p, st


def safe_filename(name: str, fallback="file") -> str:
    """Reduce any text to one harmless, visible file name."""
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = "".join(c for c in name if c.isprintable() and c not in '/:*?"<>|')
    name = " ".join(name.split()).lstrip(" .~").strip(" .")
    stem, ext = os.path.splitext(name)
    if len(ext) > 12 or " " in ext:
        stem, ext = name, ""
    stem = stem.encode("utf-8")[:150].decode("utf-8", "ignore").strip(" .")
    return (stem or fallback) + ext


def atomic_write(path: str, data, mode=0o600):
    d, n = os.path.split(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    replace(os.path.realpath(d), [n], data, mode=mode)
