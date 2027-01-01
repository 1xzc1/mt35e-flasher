"""Tests for selecting J2534-1 DLL adapters (CHIPSOFT or third-party)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.j2534 import (
    J2534DllDevice,
    J2534DllInfo,
    is_chipsoft_info,
    is_chipsoft_path,
    pick_j2534_dll,
)
from mt35e_flasher.transport import TransportError


class PickJ2534DllTests(unittest.TestCase):
    def test_chipsoft_detection_helpers(self):
        chip = J2534DllInfo("CHIPSOFT J2534", "C:/CHIPSOFT_J2534_Pro_Driver/j2534_interface.dll", "CHIPSOFT")
        other = J2534DllInfo("Tactrix OpenPort 2.0", "C:/Tactrix/openport.dll", "Tactrix")
        self.assertTrue(is_chipsoft_info(chip))
        self.assertFalse(is_chipsoft_info(other))
        self.assertTrue(is_chipsoft_path("C:/Program Files/CHIPSOFT/j2534_interface.dll"))
        self.assertFalse(is_chipsoft_path("C:/Tactrix/openport.dll"))

    def test_explicit_path(self):
        self.assertTrue(
            pick_j2534_dll("/opt/j2534/vendor.dll", dlls=[], chipsoft=None, exists=lambda p: p == "/opt/j2534/vendor.dll")
            .endswith("vendor.dll")
        )
        with self.assertRaises(TransportError):
            pick_j2534_dll("/missing/vendor.dll", dlls=[], chipsoft=None, exists=lambda p: False)

    def test_chipsoft_is_preferred_when_present(self):
        chip = J2534DllInfo("CHIPSOFT J2534", "/opt/chipsoft/j2534_interface.dll", "CHIPSOFT")
        other = J2534DllInfo("Tactrix OpenPort 2.0", "/opt/tactrix/openport.dll", "Tactrix")
        chosen = pick_j2534_dll(dlls=[other, chip], chipsoft=chip, exists=lambda p: True)
        self.assertEqual(chosen, chip.library)

    def test_single_third_party_dll_is_selected_automatically(self):
        other = J2534DllInfo("Tactrix OpenPort 2.0", "/opt/tactrix/openport.dll", "Tactrix")
        chosen = pick_j2534_dll(dlls=[other], chipsoft=None, exists=lambda p: True)
        self.assertEqual(chosen, other.library)

    def test_multiple_third_party_dlls_require_explicit_choice(self):
        a = J2534DllInfo("Adapter A", "/opt/a/a.dll", "Vendor A")
        b = J2534DllInfo("Adapter B", "/opt/b/b.dll", "Vendor B")
        with self.assertRaises(TransportError) as cm:
            pick_j2534_dll(dlls=[a, b], chipsoft=None, exists=lambda p: True)
        msg = str(cm.exception)
        self.assertIn("несколько J2534 DLL", msg)
        self.assertIn("Adapter A", msg)
        self.assertIn("Adapter B", msg)

    def test_no_dll_gives_clear_guidance(self):
        with self.assertRaises(TransportError) as cm:
            pick_j2534_dll(dlls=[], chipsoft=None, exists=lambda p: False)
        msg = str(cm.exception)
        self.assertIn("J2534 DLL не найдена", msg)
        self.assertIn("--dll", msg)
        self.assertIn("--transport native", msg)


@unittest.skipIf(sys.platform == "win32", "stub test builds a POSIX shared library")
class NotAJ2534LibraryTests(unittest.TestCase):
    def test_library_without_passthru_exports_is_rejected_clearly(self):
        cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
        if not cc:
            self.skipTest("C compiler not found")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "notj2534.c"
            src.write_text("int dummy_symbol(void) { return 1; }\n")
            lib = Path(tmp) / ("notj2534.dylib" if sys.platform == "darwin" else "notj2534.so")
            subprocess.run([cc, "-shared", "-fPIC", str(src), "-o", str(lib)], check=True)
            with self.assertRaises(TransportError) as cm:
                J2534DllDevice(str(lib))
            self.assertIn("не J2534-1 DLL", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
