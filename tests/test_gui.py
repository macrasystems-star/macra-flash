"""The window against a pretend pkexec that plays back what the helper prints."""
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from PySide6.QtGui import QFontDatabase      # noqa: E402
from PySide6.QtWidgets import QApplication      # noqa: E402

from macraflash import drives, gui      # noqa: E402

SHOTS = os.environ.get("SHOTS")
USB = drives.Drive("/dev/sdz", 16 * 10 ** 9, "SanDisk Ultra", "-42", ["DATA"])
app = QApplication.instance() or QApplication([])
app.setStyle("Fusion")
gui.glyph_font.family = QFontDatabase.applicationFontFamilies(
    QFontDatabase.addApplicationFont(os.path.join(gui.ASSETS, "fa-solid-900.ttf")))[0]


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.found = [USB]
        for target, value in ((drives, "list_drives"),):
            p = mock.patch.object(target, value, lambda: self.found)
            p.start()
            self.addCleanup(p.stop)
        self.image = self.dir / "macraos-0.1.img"
        self.image.write_bytes(bytes(450) + b"\x83" + bytes(59) + b"\x55\xaa" + bytes(40000))
        self.w = gui.Window()
        self.w.show()
        self.addCleanup(self.w.close)
        self.w.confirm = lambda *a: True
        self.wait(lambda: self.w.picker.drive())

    def wait(self, cond, seconds=15):
        end = time.time() + seconds
        while not cond():
            self.assertLess(time.time(), end, "timed out")
            app.processEvents()
            time.sleep(0.01)

    def shot(self, name):
        if SHOTS:
            app.processEvents()
            self.w.grab().save(f"{SHOTS}/{name}.png")

    def pkexec(self, script):
        (self.dir / "pkexec").write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > {self.dir}/args\n{script}\n')
        (self.dir / "pkexec").chmod(0o755)
        p = mock.patch.dict(os.environ, PATH=f"{self.dir}:{os.environ['PATH']}")
        p.start()
        self.addCleanup(p.stop)

    def load(self):
        self.w.load_image(str(self.image))
        self.wait(lambda: self.w.start.isEnabled())

    def test_success(self):
        self.shot("1-empty")
        self.load()
        self.shot("2-ready")
        self.pkexec("""echo '{"event":"stage","stage":"write"}'
echo '{"event":"progress","done":0,"total":8000000000}'; sleep 3.3
echo '{"event":"progress","done":2400000000,"total":8000000000}'; sleep 1; echo '{"event":"done"}'""")
        self.w.start_create()
        self.wait(lambda: "left" in self.w.speed.text())
        self.assertIn("30%", self.w.percent.text())
        self.shot("3-writing")
        self.wait(lambda: self.w.pages.currentIndex() == 3)
        self.assertIn("ready", self.w.result_title.text())
        self.shot("4-done")
        args = (self.dir / "args").read_text().splitlines()
        self.assertEqual(args[1], "raw")
        self.assertIn("--serial=-42", args)
        self.assertIn(f"--image={self.image}", args)

    def test_cancel(self):
        self.load()
        self.pkexec("""echo '{"event":"stage","stage":"write"}'; read line
[ "$line" = cancel ] && echo '{"event":"cancelled"}'; exit 1""")
        self.w.start_create()
        self.wait(lambda: "Writing" in self.w.stage.text())
        self.w.cancel()
        self.wait(lambda: self.w.pages.currentIndex() == 3)
        self.assertEqual(self.w.result_title.text(), "Cancelled")

    def test_password_window_closed(self):
        self.load()
        self.pkexec("exit 126")
        self.w.start_create()
        self.wait(lambda: self.w.pages.currentIndex() == 0)

    def test_helper_crash(self):
        self.load()
        self.pkexec("echo boom >&2; exit 3")
        self.w.start_create()
        self.wait(lambda: self.w.pages.currentIndex() == 3)
        self.assertEqual(self.w.result_text.text(), "boom")
        self.assertFalse(self.w.eject.isVisible())

    def test_restore(self):
        self.w.show_page(1)
        self.shot("5-restore")
        self.pkexec("""echo '{"event":"done"}'""")
        self.w.start_restore()
        self.wait(lambda: self.w.pages.currentIndex() == 3)
        self.assertIn("--filesystem=exfat", (self.dir / "args").read_text())

    def test_format_choices(self):
        self.w.show_page(1)
        self.w.fs.setCurrentIndex(self.w.fs.findData("fat"))
        self.assertFalse(self.w.restore_start.isEnabled())       # the test USB is 16 GB
        self.assertIn("4 GB or less", self.w.restore_hint.text())
        self.w.fs.setCurrentIndex(self.w.fs.findData("ntfs"))
        self.assertEqual(self.w.fs_name.maxLength(), 32)
        self.w.fs.setCurrentIndex(self.w.fs.findData("ext4"))
        self.assertTrue(self.w.restore_start.isEnabled())
        self.assertEqual(self.w.fs_name.maxLength(), 16)
        self.w.check_usb.setChecked(True)
        self.shot("8-format-ext4")
        self.pkexec("""echo '{"event":"done"}'""")
        self.w.start_restore()
        self.wait(lambda: self.w.pages.currentIndex() == 3)
        args = (self.dir / "args").read_text()
        self.assertIn("--filesystem=ext4", args)
        self.assertIn("--check", args)
        self.assertIn("no bad sectors", self.w.result_text.text())

    def test_hash(self):
        (self.dir / "macraos-0.1.img.sha256").write_text("0" * 64 + "  macraos-0.1.img\n")
        self.load()
        self.assertEqual(self.w.hash_edit.text(), "0" * 64)
        self.w.check_hash()
        self.wait(lambda: self.w.hash_state == "bad")
        self.w.toggle_theme()
        self.shot("6-light-bad-hash")
        self.w.resize(600, 640)
        self.shot("7-narrow")

    def test_never_guesses_between_drives(self):
        self.found = [USB, drives.Drive("/dev/sdy", 32 * 10 ** 9, "Other")]
        self.w.picker.shown = None
        self.w.picker.combo.setCurrentIndex(-1)
        self.w.picker.update_list(self.found)
        self.assertIsNone(self.w.picker.drive())
        self.assertFalse(self.w.start.isEnabled())

    def test_unplugged(self):
        self.load()
        self.w.picker.update_list([])
        self.assertFalse(self.w.start.isEnabled())


if __name__ == "__main__":
    unittest.main()
