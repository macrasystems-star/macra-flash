"""Work out what an image file is and how it must be written. Runs without any privileges."""
import bz2
import gzip
import lzma
import os
import re
import shutil
import struct
import subprocess
import zipfile
from dataclasses import dataclass, field

COMPRESSED = {b"\xfd7zXZ\x00": "xz", b"\x1f\x8b": "gz", b"BZh": "bz2", b"\x28\xb5\x2f\xfd": "zst", b"PK\x03\x04": "zip"}
UNSUPPORTED = {b"QFI\xfb": "a QEMU virtual disk (qcow2)", b"conectix": "a VirtualPC disk (VHD)",
               b"vhdxfile": "a Hyper-V disk (VHDX)", b"KDMV": "a VMware disk (VMDK)", b"Rar!": "a RAR archive",
               b"7z\xbc\xaf": "a 7-Zip archive", b"MSWIM": "a Windows WIM file, not a full ISO"}
IMAGE_EXT = (".iso", ".img", ".raw", ".bin", ".dd", ".usb")
FILTER = "Disk images (*.iso *.img *.raw *.bin *.dd *.usb *.xz *.gz *.bz2 *.zst *.zip);;All files (*)"


class ImageError(Exception):
    """A problem with the image, worded for the user."""


@dataclass
class ImageInfo:
    path: str
    mode: str = "raw"               # raw: copy byte for byte; files: format the USB and copy the files
    kind: str = "Disk image"
    label: str = ""
    size: int = 0                   # size of the file
    written: int = 0                # bytes that go on the USB, 0 when it is not known beforehand
    windows: bool = False
    warnings: list = field(default_factory=list)


class Stream:
    """The image as plain bytes, whatever it is compressed with. position() counts bytes of the file itself."""

    def __init__(self, path):
        self.raw = open(path, "rb")
        try:
            self._open(path)
        except BaseException:
            self.raw.close()
            raise

    def _open(self, path):
        self.file_size = os.fstat(self.raw.fileno()).st_size
        head = os.pread(self.raw.fileno(), 8, 0)      # pread: zstd is given this descriptor and must start at 0
        self.format = next((v for k, v in COMPRESSED.items() if head.startswith(k)), "")
        self.size, self.proc, self._zip = None, None, None
        if self.format == "xz":
            self.reader, self.size = lzma.open(self.raw), _xz_size(path)
        elif self.format == "gz":
            self.reader = gzip.open(self.raw)
        elif self.format == "bz2":
            self.reader = bz2.open(self.raw)
        elif self.format == "zst":
            if not shutil.which("zstd"):
                raise ImageError("The zstd program is needed to open .zst files. Install the package zstd.")
            self.proc = subprocess.Popen(["zstd", "-dcq"], stdin=self.raw, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL)
            self.reader = self.proc.stdout
        elif self.format == "zip":
            try:
                self._zip = zipfile.ZipFile(self.raw)
            except zipfile.BadZipFile as e:
                raise ImageError("The compressed file is damaged. Download it again.") from e
            images = [i for i in self._zip.infolist() if i.filename.lower().endswith(IMAGE_EXT)]
            if len(images) != 1:
                raise ImageError("This ZIP file must contain exactly one image (.iso or .img). "
                                 f"It contains {len(images)}.")
            self.reader, self.size = self._zip.open(images[0]), images[0].file_size
        else:
            self.reader, self.size = self.raw, self.file_size

    def read(self, n):
        """Exactly n bytes, or fewer only at the end."""
        parts, left = [], n
        try:
            while left:
                data = self.reader.read(left)
                if not data:
                    break
                parts.append(data)
                left -= len(data)
        except (OSError, EOFError, lzma.LZMAError, zipfile.BadZipFile, ValueError) as e:
            if isinstance(e, OSError) and e.errno:
                raise ImageError(f"The image file could not be read: {e.strerror}.") from e
            raise ImageError("The compressed file is damaged. Download it again.") from e
        except Exception as e:      # zlib.error has no useful base class
            if type(e).__name__ == "error":
                raise ImageError("The compressed file is damaged. Download it again.") from e
            raise
        if left and self.proc and self.proc.wait():
            raise ImageError("The compressed file is damaged. Download it again.")
        return b"".join(parts)

    def position(self):
        # zstd shares our file offset, so lseek sees how far it has read
        return os.lseek(self.raw.fileno(), 0, os.SEEK_CUR) if self.format else self.raw.tell()

    def close(self):
        if self.proc:
            self.proc.kill()
            self.proc.stdout.close()
            self.proc.wait()
        self.raw.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _xz_size(path):
    try:
        out = subprocess.run(["xz", "--robot", "-l", "--", path], capture_output=True, text=True, timeout=20).stdout
        return int(next(line for line in out.splitlines() if line.startswith("totals")).split("\t")[4])
    except (OSError, StopIteration, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def _has_partitions(head):
    """True when the image starts with a partition table, so it boots when copied to a USB as it is."""
    return head[510:512] == b"\x55\xaa" and any(head[446 + 16 * i + 4] for i in range(4))


def _list_files(path):
    """{lower case path: size} of the files in an ISO, or None when it cannot be listed."""
    try:
        out = subprocess.run(["7z", "l", "-slt", "-ba", "--", os.path.abspath(path)], capture_output=True, text=True,
                             errors="replace", stdin=subprocess.DEVNULL, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    files = {}
    for block in out.split("\n\n"):
        name, size = re.search(r"^Path = (.+)$", block, re.M), re.search(r"^Size = (\d+)$", block, re.M)
        if name:
            files[name[1].replace("\\", "/").lower()] = int(size[1]) if size else 0
    return files or None


def inspect(path):
    with Stream(path) as s:
        size, fmt, total = s.file_size, s.format, s.size
        if not size:
            raise ImageError("This file is empty.")
        head = s.read(0x8800)
    for magic, what in UNSUPPORTED.items():
        if head.startswith(magic):
            raise ImageError(f"This file is {what}. Macra Flash needs an ISO or a raw disk image.")
    info = ImageInfo(path=path, size=size, written=total or 0)
    iso = head[0x8001:0x8006] in (b"CD001", b"BEA01")
    if head[0x8001:0x8006] == b"CD001":
        info.label = head[0x8028:0x8048].decode("ascii", "replace").strip(" \0")
        sectors = struct.unpack_from("<I", head, 0x8050)[0]
        # Only a plain ISO 9660 volume says how long the file should be; a Windows ISO describes a small stub here
        if not fmt and sectors * 2048 > size:
            info.warnings.append("This ISO is shorter than it should be. The download may be incomplete.")
    if iso:
        info.kind = "ISO image"
    if fmt:
        info.kind += f", compressed ({fmt})"
    hybrid = _has_partitions(head)

    files = _list_files(path) if iso and not fmt else None
    if files:
        info.windows = any(f"sources/{n}" in files for n in ("install.wim", "install.esd", "install.swm", "boot.wim")) \
            and "bootmgr" in files
        uefi = any(re.fullmatch(r"efi/boot/boot\w+\.efi", f) for f in files)
        if info.windows:
            info.kind = "Windows installer"
            if not uefi:
                raise ImageError("This version of Windows has no UEFI startup files. "
                                 "Macra Flash supports Windows 8 and newer, 64-bit.")
        if info.windows or (uefi and not hybrid):
            info.mode, info.written = "files", sum(files.values())
            return info
    elif iso and not fmt and not hybrid:
        raise ImageError("The files in this ISO could not be listed. Install the package 7zip, or check the download.")
    if not hybrid:
        info.warnings.append("This image does not look bootable from USB. It will be copied as it is"
                             + (", so unpack it first if it is a Windows ISO." if fmt else "."))
    return info
