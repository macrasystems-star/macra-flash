"""Run: python3 -m unittest discover tests      (no root; virtual drives in ~/.cache, mounted through udisks)"""
import bz2
import errno
import gzip
import hashlib
import lzma
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["PATH"] += ":/usr/sbin:/sbin"

from macraflash import drives, engine, images      # noqa: E402

MIB = 1024 ** 2
PART = 1 * MIB


def udisks(*args):
    return subprocess.run(["udisksctl", *args, "--no-user-interaction"], capture_output=True, text=True, check=True).stdout


class UdisksEnv(engine.Env):
    """Mounts through udisks, and makes file systems on a plain file instead of a partition device."""

    def __init__(self):
        self.loops = {}

    def _loop(self, path, *args):
        loop = re.search(r"/dev/loop\d+", udisks("loop-setup", "-f", path, *args))[0]
        for _ in range(20):
            try:
                where = re.search(r" at (/\S.*)", udisks("mount", "-b", loop))[1].rstrip(".")
            except subprocess.CalledProcessError as e:      # the desktop may have mounted it first
                m = re.search(r"already mounted at [`'](.+?)'", e.stderr)
                if not m:
                    time.sleep(0.3)
                    continue
                where = m[1]
            self.loops[where] = loop
            return where
        raise AssertionError("could not mount")

    def mount_image(self, path):
        return self._loop(path, "-r")

    def mount_part(self, target, readonly=False):
        return self._loop(target, "--offset", str(PART), *(["-r"] if readonly else []))

    def unmount(self, where):
        loop = self.loops.pop(where)
        for attempt in range(20):      # like Env.unmount: the desktop may be looking at the new drive
            try:
                udisks("unmount", "-b", loop)
                break
            except subprocess.CalledProcessError as e:
                if "busy" not in e.stderr or attempt == 19:
                    raise AssertionError(e.stderr) from e
                time.sleep(0.5)
        subprocess.run(["udisksctl", "loop-delete", "-b", loop], capture_output=True)
        time.sleep(0.3)

    def make_fs(self, target, offset, size, cmd, job):
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(target)) as f:
            f.truncate(size)
            job.run([*cmd, f.name])
            subprocess.run(["dd", f"if={f.name}", f"of={target}", "bs=1M", f"seek={offset // MIB}",
                            "conv=notrunc,sparse", "status=none"], check=True)


class Base(unittest.TestCase):
    def setUp(self):
        cache = pathlib.Path.home() / ".cache"
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="macra-flash-test-", dir=cache))
        self.addCleanup(shutil.rmtree, self.dir)
        self.events = []
        self.job = engine.Job(lambda **kw: self.events.append(kw))

    def file(self, name, data=b""):
        p = self.dir / name
        p.write_bytes(data)
        return str(p)

    def usb(self, mib):
        """A virtual drive full of old data."""
        return self.file("usb.img", b"\xAA" * (mib * MIB))

    def image(self, size=9 * MIB + 700, boot=True):
        data = bytearray(os.urandom(size))
        data[446:510] = bytes(64)
        data[450] = 0x83
        data[510:512] = b"\x55\xaa" if boot else b"\0\0"
        data[:8] = bytes(8)
        return bytes(data)


class RawTests(Base):
    def check(self, name, pack):
        data = self.image()
        src, usb = self.file(name), self.usb(16)
        pack(src, data)
        info = images.inspect(src)
        self.assertEqual(info.mode, "raw")
        self.assertEqual(info.warnings, [])
        engine.write_raw(src, usb, self.job)
        got = pathlib.Path(usb).read_bytes()
        self.assertEqual(hashlib.sha256(got[:len(data)]).digest(), hashlib.sha256(data).digest())
        self.assertEqual(got[-MIB:], bytes(MIB))
        self.assertEqual(len(got), 16 * MIB)
        self.assertIn("verify", [e.get("stage") for e in self.events])
        for e in self.events:
            if e["event"] == "progress":
                self.assertLessEqual(e["done"], e["total"])

    def test_plain(self):
        self.check("a.img", lambda p, d: pathlib.Path(p).write_bytes(d))

    def test_xz(self):
        self.check("a.img.xz", lambda p, d: pathlib.Path(p).write_bytes(lzma.compress(d, preset=0)))

    def test_gz(self):
        self.check("a.img.gz", lambda p, d: pathlib.Path(p).write_bytes(gzip.compress(d, 1)))

    def test_bz2(self):
        self.check("a.img.bz2", lambda p, d: pathlib.Path(p).write_bytes(bz2.compress(d, 1)))

    def test_zst(self):
        self.check("a.img.zst", lambda p, d: subprocess.run(["zstd", "-qfo", p], input=d, check=True))

    def test_zip(self):
        def pack(p, d):
            with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("readme.txt", "hi")
                z.writestr("a.img", d)
        self.check("a.zip", pack)

    def test_damaged_file_leaves_the_drive_alone(self):
        small = self.image(3 * MIB)
        for name, data in (("a.gz", gzip.compress(small, 1)[:-9000]), ("a.xz", lzma.compress(small, preset=0)[:-9000]),
                           ("a.gz", gzip.compress(small, 1)[:5000] + b"x" * 9000)):
            src, usb = self.file(name, data), self.usb(8)
            with self.assertRaises(images.ImageError):
                engine.write_raw(src, usb, self.job)
            self.assertEqual(pathlib.Path(usb).read_bytes(), b"\xAA" * (8 * MIB))

    def test_damaged_zst(self):
        src = self.file("a.zst")
        subprocess.run(["zstd", "-qfo", src], input=self.image(), check=True)
        os.truncate(src, 5 * MIB)
        with self.assertRaises(images.ImageError):
            engine.write_raw(src, self.usb(16), self.job)

    def test_too_small_is_refused_before_writing(self):
        usb = self.usb(8)
        with self.assertRaisesRegex(engine.FlashError, "too small"):
            engine.write_raw(self.file("a.img", self.image()), usb, self.job)
        self.assertEqual(pathlib.Path(usb).read_bytes(), b"\xAA" * (8 * MIB))

    def test_too_small_unknown_size(self):
        with self.assertRaisesRegex(engine.FlashError, "too small"):
            engine.write_raw(self.file("a.gz", gzip.compress(self.image(), 1)), self.usb(8), self.job)

    def test_verify_notices_bad_data(self):
        usb, real = self.usb(16), engine.Target.drop_cache

        def corrupt(t):
            with open(usb, "r+b") as f:
                f.seek(5 * MIB)
                f.write(b"bad")
            real(t)
        with mock.patch.object(engine.Target, "drop_cache", corrupt), \
                self.assertRaisesRegex(engine.FlashError, "check failed"):
            engine.write_raw(self.file("a.img", self.image()), usb, self.job)

    def test_cancel(self):
        def emit(**kw):
            if kw["event"] == "progress":
                self.job.cancel.set()
        self.job.emit = emit
        with self.assertRaises(engine.Cancelled):
            engine.write_raw(self.file("a.img", self.image()), self.usb(16), self.job)

    def test_unplugged(self):
        with mock.patch.object(engine, "_write_all", side_effect=OSError(errno.EIO, "x")), \
                self.assertRaisesRegex(engine.FlashError, "stopped responding"):
            engine.write_raw(self.file("a.img", self.image()), self.usb(16), self.job)


class ImageTests(Base):
    def test_refuses_other_formats(self):
        for data in (b"QFI\xfb" + bytes(9000), b"vhdxfile" + bytes(9000), b""):
            with self.assertRaises(images.ImageError):
                images.inspect(self.file("x.img", data))

    def test_warns_when_not_bootable(self):
        self.assertTrue(images.inspect(self.file("x.img", self.image(boot=False))).warnings)

    def test_zip_with_two_images(self):
        with zipfile.ZipFile(self.dir / "a.zip", "w") as z:
            z.writestr("a.iso", "1")
            z.writestr("b.iso", "2")
        with self.assertRaises(images.ImageError):
            images.inspect(str(self.dir / "a.zip"))


class FilesTests(Base):
    def iso(self, windows=True):
        src = self.dir / "tree"
        (src / "efi/boot").mkdir(parents=True)
        (src / "sources/Deep Folder").mkdir(parents=True)
        (src / "efi/boot/bootx64.efi").write_bytes(os.urandom(100000))
        (src / "sources/Deep Folder/A long file name with spaces.dll").write_bytes(os.urandom(MIB))
        if windows:
            (src / "bootmgr").write_bytes(b"x")
            data = self.dir / "wim"
            data.mkdir()
            for i in range(6):
                (data / f"f{i}").write_bytes(os.urandom(2 * MIB))
            subprocess.run(["wimlib-imagex", "capture", data, src / "sources/install.wim", "T", "--compress=none"],
                           check=True, capture_output=True)
        iso = str(self.dir / "win.iso")
        subprocess.run(["xorriso", "-as", "mkisofs", "-V", "CCCOMA_X64FRE_EN", "-J", "-R", "-o", iso, src],
                       check=True, capture_output=True)
        return iso, src

    def read_back(self, usb):
        env = UdisksEnv()
        where = env.mount_part(usb, True)
        try:
            return {os.path.relpath(p, where): p.read_bytes() for p in pathlib.Path(where).rglob("*") if p.is_file()}
        finally:
            env.unmount(where)

    def test_windows_split(self):
        iso, src = self.iso()
        info = images.inspect(iso)
        self.assertEqual((info.mode, info.windows), ("files", True))
        usb = self.usb(300)
        with mock.patch.object(engine, "FAT_MAX_FILE", 5 * MIB), mock.patch.object(engine, "SPLIT_MB", 5):
            engine.write_files(iso, usb, self.job, UdisksEnv(), label=info.label)
        got = self.read_back(usb)
        self.assertNotIn("sources/install.wim", got)
        self.assertIn("sources/install.swm", got)
        self.assertIn("sources/install2.swm", got)
        name = "sources/Deep Folder/A long file name with spaces.dll"
        self.assertEqual(got[name], (src / name).read_bytes())
        self.assertIn("verify_windows", [e.get("stage") for e in self.events])

    def test_uefi_only_linux(self):
        iso, src = self.iso(windows=False)
        info = images.inspect(iso)
        self.assertEqual((info.mode, info.windows), ("files", False))
        usb = self.usb(100)
        engine.write_files(iso, usb, self.job, UdisksEnv())
        self.assertEqual(self.read_back(usb)["efi/boot/bootx64.efi"], (src / "efi/boot/bootx64.efi").read_bytes())

    def test_too_small(self):
        iso, _ = self.iso()
        usb = self.usb(70)
        with self.assertRaisesRegex(engine.FlashError, "too small"):
            engine.write_files(iso, usb, self.job, UdisksEnv())
        self.assertEqual(pathlib.Path(usb).read_bytes(), b"\xAA" * (70 * MIB))


class RestoreTests(Base):
    def blkid(self, usb):
        return subprocess.run(["blkid", "-p", "-O", str(PART), usb], capture_output=True, text=True).stdout

    def test_all(self):
        for fs, kind in (("fat32", "vfat"), ("fat", "vfat"), ("exfat", "exfat"), ("ntfs", "ntfs"),
                         ("ext4", "ext4"), ("ext3", "ext3"), ("ext2", "ext2")):
            with self.subTest(fs):
                usb = self.usb(100)
                engine.restore(usb, fs, "My USB", self.job, UdisksEnv(), owner=(os.getuid(), os.getgid()))
                out = self.blkid(usb)
                self.assertIn(f'TYPE="{kind}"', out)
                self.assertIn('LABEL="MY USB"' if fs.startswith("fat") else 'LABEL="My USB"', out)
                if fs == "fat":
                    self.assertIn('VERSION="FAT16"', out)
                self.assertIn('PTTYPE="dos"', subprocess.run(["blkid", "-p", usb], capture_output=True, text=True).stdout)
                kind_byte = pathlib.Path(usb).read_bytes()[450]
                self.assertEqual(kind_byte, engine.FORMATS[fs][0])

    def test_ext_belongs_to_the_user(self):
        usb = self.usb(100)
        engine.restore(usb, "ext4", "", self.job, UdisksEnv(), owner=(os.getuid(), os.getgid()))
        out = subprocess.run(["debugfs", "-R", "stat /", f"{usb}?offset={PART}"], capture_output=True, text=True).stdout
        self.assertRegex(out, rf"User:\s+{os.getuid()}\s+Group:\s+{os.getgid()}\b")
        self.assertIn('LABEL="USB"', self.blkid(usb))

    def test_long_labels(self):
        self.assertEqual(engine.clean_label("A very long name for my USB", "ntfs"), "A very long name for my USB")
        self.assertEqual(engine.clean_label("A very long name for my USB", "ext4"), "A very long name")
        self.assertEqual(engine.clean_label("Kazi ya ofisi", "fat"), "KAZI YA OFI")
        self.assertEqual(engine.clean_label("--", "exfat"), "--")
        self.assertEqual(engine.clean_label("ébè", "exfat"), "b")

    def test_fat_needs_a_small_usb(self):
        usb = self.usb(10)
        with open(usb, "r+b") as f:
            f.truncate(5 * 1024 ** 3)
        with self.assertRaisesRegex(engine.FlashError, "4 GB or less"):
            engine.restore(usb, "fat", "", self.job, UdisksEnv())

    def test_check_passes_on_a_good_usb(self):
        usb = self.usb(70)
        events = []
        engine.restore(usb, "exfat", "", engine.Job(lambda **kw: events.append(kw)), UdisksEnv(), check=True)
        stages = [e["stage"] for e in events if e["event"] == "stage"]
        self.assertEqual(stages[:3], ["test_write", "test_read", "format"])
        self.assertIn('TYPE="exfat"', self.blkid(usb))

    def test_check_finds_a_fake_size(self):
        usb = self.usb(70)
        real = os.pread
        half = 32 * MIB

        def wraps(fd, n, pos):      # a drive that is really 32 MB: past that, it hands back the start again
            return real(fd, n, pos % half) if pos >= half else real(fd, n, pos)
        with mock.patch.object(engine.os, "pread", wraps):
            with self.assertRaisesRegex(engine.FlashError, r"fake size.*errors start at 33\.6 MB"):
                engine.restore(usb, "exfat", "", self.job, UdisksEnv(), check=True)

    def test_check_cancel(self):
        usb = self.usb(70)
        job = engine.Job()
        job.cancel.set()
        with self.assertRaises(engine.Cancelled):
            engine.restore(usb, "exfat", "", job, UdisksEnv(), check=True)


class DriveTests(unittest.TestCase):
    def disk(self, **kw):
        return {"name": "sdb", "path": "/dev/sdb", "size": 16 * 10 ** 9, "type": "disk", "tran": "usb", "rm": True,
                "ro": False, "model": "Ultra", "vendor": "SanDisk ", "serial": "1", "maj:min": "8:16",
                "mountpoints": [None], **kw}

    def found(self, sd=False, **kw):
        return drives.parse({"blockdevices": [self.disk(**kw)]}, lambda n: sd)

    def part(self, *mounts):
        return [{"name": "sdb1", "mountpoints": list(mounts), "maj:min": "8:17", "label": "DATA"}]

    def test_usb(self):
        d = self.found(children=self.part("/media/me/DATA"))[0]
        self.assertEqual(d.title, "SanDisk Ultra, 16.0 GB [DATA] (/dev/sdb)")
        self.assertEqual(d.devnums, ["8:16", "8:17"])

    def test_refused(self):
        self.assertFalse(self.found(tran="nvme", rm=False))
        self.assertFalse(self.found(tran="sata", rm=False))
        self.assertFalse(self.found(ro=True))
        self.assertFalse(self.found(size=0))
        self.assertFalse(self.found(type="rom"))
        for m in ("/", "/boot/efi", "[SWAP]", "/home", "/run/live/medium"):      # running from this USB
            self.assertFalse(self.found(children=self.part(m)), m)

    def test_nested_system(self):
        crypt = [{"name": "sdb1", "mountpoints": [None], "children": [{"name": "luks", "mountpoints": ["/"]}]}]
        self.assertFalse(self.found(children=crypt))

    def test_sd_but_not_emmc(self):
        self.assertTrue(self.found(sd=True, name="mmcblk0", tran="mmc"))
        self.assertFalse(self.found(sd=False, name="mmcblk0", tran="mmc"))

    def test_this_computer(self):
        for d in drives.list_drives():
            self.assertNotIn("/", d.mounts)


if __name__ == "__main__":
    unittest.main()
