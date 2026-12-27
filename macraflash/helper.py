#!/usr/bin/python3 -I
"""The only part that runs as administrator. Started with pkexec by the app, which it does not trust:
it looks the drive up again itself and refuses anything that is not a removable drive.

Prints one JSON object per line. It stops when "cancel" arrives on stdin, or when stdin closes (the app died).
"""
import argparse
import json
import os
import pwd
import signal
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from macraflash import drives, engine      # noqa: E402


def emit(**message):
    try:
        print(json.dumps(message), flush=True)
    except BrokenPipeError:
        pass


def find_drive(args):
    drive = next((d for d in drives.list_drives() if d.path == args.device), None)
    if not drive:
        raise engine.FlashError("The USB was removed, or it is not a drive that Macra Flash may erase.")
    if drive.size != args.size or drive.serial != args.serial:
        raise engine.FlashError("A different USB is plugged in now. Choose the drive again.")
    return drive


def release(drive):
    """Unmount what the desktop mounted."""
    for where in sorted(drive.mounts, key=len, reverse=True):
        r = subprocess.run(["umount", "--", where], capture_output=True, text=True)
        if r.returncode:
            raise engine.FlashError("The USB is in use. Close the files and folders open on it, then try again.")


def owner():
    """The person who typed the password: pkexec says who it was."""
    try:
        uid = int(os.environ["PKEXEC_UID"])
        return uid, pwd.getpwuid(uid).pw_gid
    except (KeyError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["raw", "files", "restore"])
    ap.add_argument("--device", required=True)
    ap.add_argument("--size", type=int, required=True)
    ap.add_argument("--serial", default="")
    ap.add_argument("--image")
    ap.add_argument("--label", default="")
    ap.add_argument("--filesystem", choices=sorted(engine.FORMATS), default="exfat")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--no-verify", action="store_true")
    args = ap.parse_args()
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    os.environ["LC_ALL"] = "C.UTF-8"
    os.umask(0o077)

    job = engine.Job(emit)
    signal.signal(signal.SIGTERM, lambda *_: job.cancel.set())

    def listen():
        sys.stdin.readline()
        job.cancel.set()
    threading.Thread(target=listen, daemon=True).start()

    # Keep the computer awake. cat ends by itself when this process does, however it ends.
    try:
        awake = subprocess.Popen(["systemd-inhibit", "--what=sleep:idle:handle-lid-switch", "--who=Macra Flash",
                                  "--why=Writing a USB drive", "cat"], stdin=subprocess.PIPE,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        awake = None
    try:
        drive = find_drive(args)
        if args.action != "restore":
            if not args.image or not os.path.isfile(args.image):
                raise engine.FlashError("The image file is gone.")
            if drives.holds_file(drive, args.image):
                raise engine.FlashError("The image is stored on this USB. Copy it to the computer first.")
        release(drive)
        if args.action == "raw":
            engine.write_raw(args.image, drive.path, job, not args.no_verify)
        elif args.action == "files":
            engine.write_files(args.image, drive.path, job, verify=not args.no_verify, label=args.label)
        else:
            engine.restore(drive.path, args.filesystem, args.label, job, check=args.check, owner=owner())
        emit(event="done")
        return 0
    except engine.Cancelled:
        emit(event="cancelled")
    except (engine.FlashError, engine.ImageError) as e:
        emit(event="error", message=str(e))
    except Exception as e:
        emit(event="error", message=f"Unexpected problem: {e}")
    finally:
        if awake:
            awake.stdin.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
