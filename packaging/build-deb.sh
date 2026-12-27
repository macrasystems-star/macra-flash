#!/usr/bin/env bash
# Build dist/macra-flash_VERSION_all.deb. No root needed.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
umask 022
V=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' macraflash/__init__.py)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
chmod 755 "$T"
L="$T/usr/lib/macra-flash"
install -d "$L/macraflash" "$L/assets" "$T/usr/bin" "$T/DEBIAN" "$T/usr/share/doc/macra-flash"
install -m 644 macraflash/*.py "$L/macraflash/"
chmod 755 "$L/macraflash/helper.py"
install -m 644 assets/macra-flash.png assets/fa-solid-900.ttf "$L/assets/"
install -m 644 README.md THIRD_PARTY_NOTICES.md "$T/usr/share/doc/macra-flash/"
install -m 644 LICENSE "$T/usr/share/doc/macra-flash/copyright"
install -m 644 assets/FONT-AWESOME-LICENSE.txt "$T/usr/share/doc/macra-flash/"
install -Dm644 packaging/macra-flash.desktop "$T/usr/share/applications/macra-flash.desktop"
install -Dm644 packaging/org.macrasystems.flash.policy "$T/usr/share/polkit-1/actions/org.macrasystems.flash.policy"
install -Dm644 assets/macra-flash.png "$T/usr/share/icons/hicolor/256x256/apps/macra-flash.png"
install -Dm644 assets/macra-flash.svg "$T/usr/share/icons/hicolor/scalable/apps/macra-flash.svg"
printf '#!/bin/sh\nPYTHONPATH=/usr/lib/macra-flash exec /usr/bin/python3 -m macraflash "$@"\n' > "$T/usr/bin/macra-flash"
chmod 755 "$T/usr/bin/macra-flash"
cat > "$T/DEBIAN/control" <<C
Package: macra-flash
Version: $V
Section: utils
Priority: optional
Architecture: all
Maintainer: Macra Systems <227773152+macrasystems-star@users.noreply.github.com>
Depends: python3 (>= 3.10), python3-pyside6.qtcore, python3-pyside6.qtgui, python3-pyside6.qtwidgets, libxcb-cursor0, pkexec, polkitd, util-linux, mount, udisks2, dosfstools, exfatprogs, ntfs-3g, e2fsprogs, wimtools, 7zip, xz-utils, zstd
Description: Make bootable USB drives from ISO and disk images
 Writes Linux, MacraOS and Windows images to USB drives and SD cards,
 checks them afterwards, and turns them back into normal storage.
C
mkdir -p dist
dpkg-deb --root-owner-group -b "$T" "dist/macra-flash_${V}_all.deb"
