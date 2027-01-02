"""Optional Tk smoke/integration tests for GUI stage 1.

Each scenario runs in its own Python process (one Tk root per process), which
also keeps macOS Tk 8.6 happy.  Skipped when Tk/a display is unavailable.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _tk_importable() -> bool:
    try:
        import tkinter  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


@unittest.skipUnless(_tk_importable(), "модуль tkinter недоступен")
class TkGuiStage1Tests(unittest.TestCase):
    def _run_scenario(self, scenario: str) -> None:
        code = (
            f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
            "from tests.gui_tk_scenarios import main; raise SystemExit(main())"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        with tempfile.TemporaryDirectory() as tmp:
            try:
                res = subprocess.run(
                    [sys.executable, "-c", code, scenario],
                    cwd=tmp,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except subprocess.TimeoutExpired:
                self.fail(f"GUI scenario {scenario!r} timed out (Tk hang?)")
        if res.returncode == 77:
            self.skipTest(res.stdout.strip() or "Tk/дисплей недоступен")
        self.assertEqual(
            res.returncode,
            0,
            msg=f"GUI scenario {scenario!r} failed:\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}",
        )

    def test_real_mode_hides_experimental_tab_until_expert(self):
        self._run_scenario("real")

    def test_sim_mode_full_stage1_flow(self):
        self._run_scenario("sim")

    def test_gui_can_start_on_live_tab(self):
        self._run_scenario("live")

    def test_program_wizard_sim_flow(self):
        self._run_scenario("wizard")

    def test_open_image_auto_check_and_checksum_fix_offer(self):
        self._run_scenario("openfix")

    def test_firmware_editor_tab_flow(self):
        self._run_scenario("editor")

    def test_donation_dialog_and_link(self):
        self._run_scenario("donate")

    def test_j2534_adapter_selection(self):
        self._run_scenario("j2534")

    def test_gui_program_live_backup_flow(self):
        self._run_scenario("backup_gui")

    def test_gui_read_mt35e_flash_button(self):
        self._run_scenario("mt35e_read")

    def test_gui_recovery_mode_with_fresh_backup(self):
        self._run_scenario("recovery_gui")

    def test_gui_english_interface_has_no_russian_leftovers(self):
        self._run_scenario("language_en")

    def test_gui_language_toggle_saves_setting_and_relaunches(self):
        self._run_scenario("language_toggle")

    def test_gui_english_program_wizard_flow(self):
        self._run_scenario("wizard_en")


if __name__ == "__main__":
    unittest.main()
