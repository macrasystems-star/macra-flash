# Macra Flash

Make bootable USB drives from ISO and disk images. For MacraOS and other Debian based Linux systems.

- Linux, MacraOS and other images: ISO, IMG, and XZ, GZ, BZ2, ZST or ZIP compressed
- Windows 8, 10 and 11 installers (64-bit, UEFI), with install.wim files over 4 GB split automatically
- Checks the USB after writing, and the SHA-256 of the download before
- Format USB: exFAT, FAT32, NTFS, FAT (FAT16), ext4, ext3 or ext2. Also turns a bootable USB back into normal storage
- Optional full check before formatting: writes to the whole USB and reads it back, to find bad sectors and fake sizes
- Only offers USB drives and SD cards, never the drive the system runs from

![Macra Flash](assets/screenshot.png)

**Early release.** It is tested on virtual and emulated USB drives, including a Windows 11 installer that starts in a
virtual machine, but it has had little use on real USB sticks. Writing erases the whole drive, so check the drive
name and size before you confirm.

## Install

On MacraOS or Debian 13, download the `.deb` from the
[releases page](https://github.com/macrasystems-star/macra-flash/releases), then:

    sudo apt install ./macra-flash_1.1.0_all.deb

Other systems are not tested.

## Run from source

    python3 -m macraflash              # from this folder
    packaging/build-deb.sh             # makes dist/macra-flash_VERSION_all.deb

## Parts

| File | Job |
| --- | --- |
| `macraflash/gui.py` | The window. Runs as the normal user |
| `macraflash/images.py` | Works out what an image is and how to write it |
| `macraflash/drives.py` | Finds the drives that are safe to offer |
| `macraflash/engine.py` | Writes, checks and formats |
| `macraflash/helper.py` | Runs the engine as administrator through pkexec. Checks the drive again itself |

## Tests

    python3 -m unittest discover tests

They use virtual drives, so they need no root and no USB.

## Known limits

- Windows USBs start on UEFI computers only, not in legacy BIOS mode.
- A Windows ISO with an install.esd over 4 GB is refused.
- Drives over 2 TB are not shown.

## License

MIT, see `LICENSE`. Other components are listed in `THIRD_PARTY_NOTICES.md`.
