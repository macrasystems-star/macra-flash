"""Find the drives it is safe to offer, and refuse the rest."""
import json
import os
import subprocess
from dataclasses import dataclass, field

LSBLK = ["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TYPE,TRAN,RM,RO,MODEL,VENDOR,SERIAL,LABEL,MAJ:MIN,MOUNTPOINTS"]
# A removable drive is normally mounted here. One mounted anywhere else is part of the running system.
USER_MOUNTS = ("/media/", "/run/media/", "/mnt")
MAX_SIZE = 2 * 1024 ** 4      # the MBR partition table stops at 2 TiB


@dataclass
class Drive:
    path: str
    size: int
    name: str
    serial: str = ""
    labels: list = field(default_factory=list)
    mounts: list = field(default_factory=list)
    devnums: list = field(default_factory=list)
    removable: bool = True

    @property
    def title(self):
        labels = f" [{', '.join(self.labels)}]" if self.labels else ""
        return f"{self.name}, {human(self.size)}{labels} ({self.path})"


def human(n):
    """Sizes the way they are printed on the drive (1 GB = 1000 MB)."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def _walk(node):
    yield node
    for child in node.get("children") or []:
        yield from _walk(child)


def _is_sd_card(name):
    """True for an SD card in a built-in reader. Internal eMMC storage is also mmcblk, but its type is MMC."""
    try:
        with open(f"/sys/block/{name}/device/type") as f:
            return f.read().strip() == "SD"
    except OSError:
        return False


def parse(data, sd_check=_is_sd_card):
    drives = []
    for disk in data.get("blockdevices", []):
        usb, sd = disk.get("tran") == "usb", disk["name"].startswith("mmcblk") and sd_check(disk["name"])
        size = int(disk.get("size") or 0)
        if disk.get("type") != "disk" or not (usb or sd) or disk.get("ro") or not 0 < size <= MAX_SIZE:
            continue
        nodes = list(_walk(disk))
        mounts = [m for n in nodes for m in (n.get("mountpoints") or []) if m]
        if any(not m.startswith(USER_MOUNTS) for m in mounts):
            continue
        name = " ".join(p.strip() for p in (disk.get("vendor"), disk.get("model")) if p and p.strip())
        drives.append(Drive(path=disk["path"], size=size, name=name or ("SD card" if sd else "USB drive"),
                            serial=disk.get("serial") or "", mounts=mounts,
                            labels=[n["label"] for n in nodes if n.get("label")],
                            devnums=[n["maj:min"] for n in nodes if n.get("maj:min")],
                            removable=bool(disk.get("rm")) or sd))
    return drives


def list_drives():
    out = subprocess.run(LSBLK, capture_output=True, text=True, timeout=20, check=True).stdout
    return parse(json.loads(out))


def holds_file(drive, path):
    """True when the file is stored on this drive (it would erase itself)."""
    dev = os.stat(path).st_dev
    return f"{os.major(dev)}:{os.minor(dev)}" in drive.devnums
