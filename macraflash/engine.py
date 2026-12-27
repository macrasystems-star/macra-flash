"""Writes to the drive. Standard library and system tools only, because this part runs as administrator.

The target is a block device, or a plain file standing in for one in the tests. Env does the few things
that need root (mounting, partition devices) so the tests can replace it.
"""
import errno
import fcntl
import hashlib
import os
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import time

from macraflash.images import ImageError, Stream

MIB = 1024 ** 2
CHUNK = 4 * MIB
SYNC_EVERY = 32 * MIB           # flush this often, so the progress is what reached the drive and not the cache
FAT_MAX_FILE = 4 * 1024 ** 3 - 1
SPLIT_MB = 3800
BLKRRPART, BLKFLSBUF, BLKSSZGET = 0x125F, 0x1261, 0x1268


class FlashError(Exception):
    """A failure, worded for the user."""


class Cancelled(Exception):
    pass


class Job:
    """Carries progress out and the cancel request in."""

    def __init__(self, emit=lambda **kw: None):
        self.emit, self.cancel = emit, threading.Event()
        self._last = 0.0

    def check(self):
        if self.cancel.is_set():
            raise Cancelled

    def stage(self, name):
        self.check()
        self._last = 0.0
        self.emit(event="stage", stage=name)

    def progress(self, done, total):
        self.check()
        now = time.monotonic()
        if now - self._last >= 0.2 or done >= total:
            self._last = now
            self.emit(event="progress", done=done, total=total)

    def run(self, cmd, poll=None):
        """Run a tool to the end. Cancelling kills it."""
        with tempfile.TemporaryFile() as log:
            try:
                p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            except FileNotFoundError:
                raise FlashError(f"The program {cmd[0]} is missing.") from None
            try:
                while True:
                    try:
                        p.wait(0.5)
                        break
                    except subprocess.TimeoutExpired:
                        self.check()
                        if poll:
                            poll()
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
            if p.returncode:
                log.seek(0)
                text = log.read()[-2000:].decode(errors="replace").strip()
                raise FlashError(f"{os.path.basename(cmd[0])} failed: {text.splitlines()[-1] if text else p.returncode}")


class Env:
    """The real thing: needs root."""

    def mount_image(self, path):
        for fs in ("udf", "iso9660"):      # UDF first: a Windows ISO shows only a README through ISO 9660
            try:
                return self._mount(["-t", fs, "-o", "ro,loop,nosuid,nodev,noexec", "--", path])
            except FlashError as e:
                error = e
        raise FlashError(f"The ISO could not be opened. {error}")

    def mount_part(self, target, readonly=False):
        opts = "nosuid,nodev,noexec,utf8=1," + ("ro" if readonly else "rw")
        return self._mount(["-t", "vfat", "-o", opts, "--", self.part_node(target)])

    def _mount(self, args):
        where = tempfile.mkdtemp(prefix="macra-flash-", dir="/run")
        r = subprocess.run(["mount", *args, where], capture_output=True, text=True)
        if r.returncode:
            os.rmdir(where)
            raise FlashError(r.stderr.strip() or "mount failed")
        return where

    def unmount(self, where):
        for _ in range(20):
            r = subprocess.run(["umount", where], capture_output=True, text=True)
            if not r.returncode:
                os.rmdir(where)
                return
            time.sleep(0.5)
        raise FlashError(f"Could not unmount: {r.stderr.strip()}")

    def part_node(self, target):
        node = target + ("p1" if target[-1].isdigit() else "1")
        for _ in range(50):
            if os.path.exists(node) and stat.S_ISBLK(os.stat(node).st_mode):
                return node
            time.sleep(0.2)
        raise FlashError("The new partition did not appear. Unplug the USB, plug it in and try again.")

    def make_fs(self, target, offset, size, cmd, job):
        """Run a mkfs command on the partition."""
        job.run([*cmd, self.part_node(target)])


# ----- the drive ---------------------------------------------------------------------------------------
def _open(target, flags):
    try:
        return os.open(target, flags | os.O_CLOEXEC)
    except OSError as e:
        if e.errno == errno.EBUSY:
            raise FlashError("The USB is in use by another program. Close it, or unplug the USB and try again.") from e
        if e.errno in (errno.ENOMEDIUM, errno.ENOENT, errno.ENXIO):
            raise FlashError("The USB was removed.") from e
        if e.errno == errno.EROFS:
            raise FlashError("The USB is write protected. Check for a lock switch on it.") from e
        raise


def _is_block(fd):
    return stat.S_ISBLK(os.fstat(fd).st_mode)


def _ioctl(fd, request):
    if _is_block(fd):
        fcntl.ioctl(fd, request)


class Target:
    """The drive, locked: while it is, udev does not look at it and the desktop does not mount it half written."""

    def __init__(self, path):
        self.path = path
        self.lock = _open(path, os.O_RDONLY)
        try:
            for _ in range(50):
                try:
                    fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.2)
            else:
                raise FlashError("The USB is in use by another program. Try again in a moment.")
            self.size = os.lseek(self.lock, 0, os.SEEK_END)
            self.sector = 512
            if _is_block(self.lock):
                self.sector = struct.unpack("i", fcntl.ioctl(self.lock, BLKSSZGET, b"\0" * 4))[0]
        except BaseException:
            os.close(self.lock)
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        os.close(self.lock)

    def open_for_writing(self):
        """Exclusive: the kernel refuses when any partition is mounted."""
        fd = _open(self.path, os.O_RDWR)
        block = _is_block(fd)
        os.close(fd)
        return _open(self.path, os.O_RDWR | (os.O_EXCL if block else 0))

    def drop_cache(self):
        """Make the next read come from the drive itself."""
        os.posix_fadvise(self.lock, 0, 0, os.POSIX_FADV_DONTNEED)
        _ioctl(self.lock, BLKFLSBUF)


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _device_error(e):
    if e.errno in (errno.EIO, errno.ENODEV, errno.ENXIO, errno.ENOMEDIUM):
        return FlashError("The USB stopped responding. It was unplugged, or it is failing. "
                          "Try another USB port, then another USB.")
    if e.errno == errno.ENOSPC:
        return FlashError("The USB is too small for this image.")
    return e


def _partition(t, kind):
    """One partition over the whole drive, from 1 MiB. Returns (offset, size) in bytes."""
    start = MIB // t.sector
    count = min(t.size // t.sector - start, 2 ** 32 - 1 - start)
    count -= count % (MIB // t.sector)
    if count * t.sector < 64 * MIB:
        raise FlashError("The USB is too small.")
    chs = b"\xfe\xff\xff"
    table = bytearray(512)
    table[440:444] = os.urandom(4)
    table[446:462] = struct.pack("<B3sB3sII", 0x80, chs, kind, chs, start, count)
    table[510:512] = b"\x55\xaa"
    fd = t.open_for_writing()
    try:
        # Old partition tables and file systems leave marks at both ends
        os.pwrite(fd, bytes(2 * MIB), 0)
        os.pwrite(fd, bytes(MIB), t.size - MIB)
        os.pwrite(fd, table, 0)
        os.fsync(fd)
        _ioctl(fd, BLKRRPART)
    finally:
        os.close(fd)
    return start * t.sector, count * t.sector


def fat_label(text, default="MACRAFLASH"):
    clean = "".join(c if c.isascii() and (c.isalnum() or c in "_- ") else "_" for c in text.upper())
    return clean.strip(" _")[:11].strip() or default


def _make_fat(t, env, label, job):
    offset, size = _partition(t, 0x0C)
    sectors = str(offset // t.sector)
    env.make_fs(t.path, offset, size, ["mkfs.fat", "-F", "32", "-S", str(t.sector), "-h", sectors, "-n", label], job)


# ----- copy an image byte for byte ---------------------------------------------------------------------
def write_raw(image, target, job, verify=True):
    with Stream(image) as src, Target(target) as t:
        if src.size and src.size > t.size:
            raise FlashError("The USB is too small for this image.")
        digest, done, pending = hashlib.sha256(), 0, 0
        job.stage("write")
        first = src.read(CHUNK)        # before the drive is touched: a damaged file should not cost the user their data
        if not first:
            raise FlashError("This image is empty.")
        fd = t.open_for_writing()
        try:
            os.pwrite(fd, bytes(MIB), t.size - MIB)      # a backup partition table from the old contents
            data = first
            while data:
                if done + len(data) > t.size:
                    raise FlashError("The USB is too small for this image.")
                digest.update(data)
                done += len(data)
                pending += len(data)
                _write_all(fd, data + bytes(-len(data) % t.sector))
                if pending >= SYNC_EVERY:
                    os.fdatasync(fd)
                    pending = 0
                job.progress(done if src.size else src.position(), src.size or src.file_size)
                data = src.read(CHUNK)
            job.stage("finish")
            os.fsync(fd)
            if verify:
                job.stage("verify")
                t.drop_cache()
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                check, left = hashlib.sha256(), done
                os.lseek(fd, 0, os.SEEK_SET)
                while left:
                    data = os.read(fd, min(CHUNK, left))
                    if not data:
                        break
                    check.update(data)
                    left -= len(data)
                    job.progress(done - left, done)
                if check.digest() != digest.digest():
                    raise FlashError("The check failed: what is on the USB differs from the image. "
                                     "The USB may be faulty or have a fake size. Try another one.")
            try:
                _ioctl(fd, BLKRRPART)
            except OSError:
                pass        # the image has no partitions, or the desktop was faster
        except OSError as e:
            raise _device_error(e) from e
        finally:
            os.close(fd)


# ----- format the drive and copy the files (Windows) ---------------------------------------------------
def _plan(root):
    """What to copy: (folders, [(relative path, size)], install.wim path that must be split or None)."""
    folders, files, split = [], [], None
    for base, dirs, names in os.walk(root):
        rel = os.path.relpath(base, root)
        folders += [os.path.normpath(os.path.join(rel, d)) for d in dirs if not os.path.islink(os.path.join(base, d))]
        for name in names:
            path, rel_path = os.path.join(base, name), os.path.normpath(os.path.join(rel, name))
            if not os.path.isfile(path) or os.path.islink(path):
                continue
            size = os.path.getsize(path)
            if size > FAT_MAX_FILE:
                if rel_path.lower() != "sources/install.wim":
                    raise FlashError(f"The ISO contains {rel_path}, which is over 4 GB and cannot be split. "
                                     "Use an ISO downloaded from Microsoft that contains install.wim.")
                split = rel_path
            files.append((rel_path, size))
    return folders, files, split


def _copy(src, dst, job, advance):
    digest, pending = hashlib.sha256(), 0
    with open(src, "rb") as i, open(dst, "wb", buffering=0) as o:
        while data := i.read(CHUNK):
            digest.update(data)
            _write_all(o.fileno(), data)
            pending += len(data)
            if pending >= SYNC_EVERY:
                os.fdatasync(o.fileno())
                pending = 0
            advance(len(data))
    return digest.digest()


def write_files(image, target, job, env=None, verify=True, label=""):
    env = env or Env()
    job.stage("prepare")
    root = env.mount_image(image)
    try:
        folders, files, split = _plan(root)
        total = sum(size for _, size in files)
        if not any(p.lower().startswith("efi/boot/boot") for p, _ in files):
            raise FlashError("This ISO has no UEFI startup files, so it cannot be made bootable this way.")
        if split and not shutil.which("wimlib-imagex"):
            raise FlashError("The package wimtools is needed for this Windows ISO.")
        with Target(target) as t:
            if total * 1.01 + 64 * MIB > t.size:
                raise FlashError(f"The USB is too small. This image needs {total * 1.01 / 1e9 + 0.1:.1f} GB.")
            try:
                _make_fat(t, env, fat_label(label), job)
                hashes = _fill(env, root, t, folders, files, split, total, job)
                if verify:
                    job.stage("verify")
                    t.drop_cache()
                    _verify_files(env, t, hashes, split, total, job)
            except OSError as e:
                raise _device_error(e) from e
    finally:
        env.unmount(root)


def _fill(env, root, t, folders, files, split, total, job):
    done, hashes = 0, {}

    def advance(n):
        nonlocal done
        done += n
        job.progress(done, total)

    usb = env.mount_part(t.path)
    try:
        job.stage("write")
        for d in folders:
            os.makedirs(os.path.join(usb, d), exist_ok=True)
        for rel, size in files:
            if rel != split:
                hashes[rel] = _copy(os.path.join(root, rel), os.path.join(usb, rel), job, advance)
        if split:
            folder = os.path.join(usb, os.path.dirname(split))

            def poll():
                subprocess.run(["sync", "-f", folder], stderr=subprocess.DEVNULL)
                with os.scandir(folder) as it:
                    parts = sum(e.stat().st_size for e in it if e.name.lower().endswith(".swm"))
                job.progress(min(done + parts, total), total)

            job.run(["wimlib-imagex", "split", os.path.join(root, split), os.path.join(folder, "install.swm"),
                     str(SPLIT_MB)], poll)
        job.stage("finish")
        job.run(["sync", "-f", usb])
    finally:
        env.unmount(usb)
    return hashes


def _verify_files(env, t, hashes, split, total, job):
    usb, done = env.mount_part(t.path, readonly=True), 0
    try:
        for rel, expected in hashes.items():
            digest = hashlib.sha256()
            with open(os.path.join(usb, rel), "rb") as f:
                while data := f.read(CHUNK):
                    digest.update(data)
                    done += len(data)
                    job.progress(done, total)
            if digest.digest() != expected:
                raise FlashError(f"The check failed: {rel} on the USB differs from the image. "
                                 "The USB may be faulty or have a fake size. Try another one.")
        if split:
            folder = os.path.join(usb, os.path.dirname(split))
            job.emit(event="stage", stage="verify_windows")
            job.run(["wimlib-imagex", "verify", os.path.join(folder, "install.swm"),
                     "--ref=" + os.path.join(folder, "install*.swm")])
    finally:
        env.unmount(usb)


# ----- format: back to normal storage ------------------------------------------------------------------
# name: (MBR partition type, longest label, largest partition or None)
FORMATS = {
    "fat32": (0x0C, 11, None),
    "fat": (0x06, 11, 4 * 1024 ** 3),
    "exfat": (0x07, 11, None),
    "ntfs": (0x07, 32, None),
    "ext4": (0x83, 16, None),
    "ext3": (0x83, 16, None),
    "ext2": (0x83, 16, None),
}
STAMP = 4096


def _human(n):
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1000


def clean_label(text, filesystem, default="USB"):
    if filesystem in ("fat", "fat32"):
        return fat_label(text, default)
    keep = "".join(c for c in text if c.isascii() and (c.isalnum() or c in "_- ")).strip()
    return keep[:FORMATS[filesystem][1]].strip() or default


def _pattern(base, pos, n):
    """Different at every 4 KiB, so a drive that wraps around (a fake size) cannot pass."""
    block = bytearray(base[:n])
    for i in range(0, n - 7, STAMP):
        struct.pack_into("<Q", block, i, pos + i)
    return block


def check_drive(t, job):
    """Write the whole drive, then read it all back. Finds bad sectors and drives that lie about their size."""
    base = os.urandom(CHUNK)        # new every time, so what was on the drive before cannot pass
    fd = t.open_for_writing()
    pos = 0
    try:
        job.stage("test_write")
        pending = 0
        while pos < t.size:
            n = min(CHUNK, t.size - pos)
            os.pwrite(fd, _pattern(base, pos, n), pos)
            pos += n
            pending += n
            if pending >= SYNC_EVERY:
                os.fdatasync(fd)
                pending = 0
            job.progress(pos, t.size)
        os.fsync(fd)
        job.stage("test_read")
        t.drop_cache()
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        pos = 0
        while pos < t.size:
            n = min(CHUNK, t.size - pos)
            data = os.pread(fd, n, pos)
            want = _pattern(base, pos, n)
            if data != want:
                bad = next((i for i in range(0, n, t.sector) if data[i:i + t.sector] != want[i:i + t.sector]), 0)
                raise FlashError(f"This USB is faulty or has a fake size. It says {_human(t.size)}, but errors "
                                 f"start at {_human(pos + bad)}. Do not trust it with your files.")
            pos += n
            job.progress(pos, t.size)
    except OSError as e:
        if e.errno in (errno.EIO, errno.ENOSPC):
            raise FlashError(f"This USB is faulty or has a fake size. It says {_human(t.size)}, but it failed "
                             f"at {_human(pos)}. Do not trust it with your files.") from e
        raise
    finally:
        os.close(fd)


def restore(target, filesystem, label, job, env=None, check=False, owner=None):
    """Erase the drive and make one partition with the chosen file system. owner (uid, gid) gets the top
    folder of a Linux file system, which would otherwise belong to the administrator."""
    if filesystem not in FORMATS:
        raise FlashError(f"Unknown format: {filesystem}")
    env = env or Env()
    kind, _, largest = FORMATS[filesystem]
    label = clean_label(label, filesystem)
    with Target(target) as t:
        if largest and t.size - MIB > largest:
            raise FlashError("FAT works only on USBs of 4 GB or less. Choose FAT32 or exFAT.")
        try:
            if check:
                check_drive(t, job)
            job.stage("format")
            offset, size = _partition(t, kind)
            if filesystem in ("fat", "fat32"):
                cmd = ["mkfs.fat", "-F", "32" if filesystem == "fat32" else "16", "-S", str(t.sector),
                       "-h", str(offset // t.sector), "-n", label]
            elif filesystem == "exfat":
                cmd = ["mkfs.exfat", "-L", label]
            elif filesystem == "ntfs":
                cmd = ["mkfs.ntfs", "-Q", "-F", "-L", label]
            else:
                cmd = [f"mkfs.{filesystem}", "-F", "-q", "-m", "0", "-L", label]
                if owner:
                    cmd += ["-E", f"root_owner={owner[0]}:{owner[1]}"]
            env.make_fs(t.path, offset, size, cmd, job)
            job.stage("finish")
            fd = _open(t.path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as e:
            raise _device_error(e) from e


__all__ = ["Cancelled", "Env", "FlashError", "FORMATS", "ImageError", "Job", "check_drive", "clean_label", "restore",
           "write_files", "write_raw"]
