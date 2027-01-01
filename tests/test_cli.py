import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mt35e_flasher.cli import configure_stdio, main
from mt35e_flasher.sim import SIM_FLASH_SIZE, build_demo_flash


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class CliSimTests(unittest.TestCase):
    def test_info_sim(self):
        rc, out, _err = run_cli("info", "--sim")
        self.assertEqual(rc, 0)
        self.assertIn("CHIPSOFT J2534 Pro", out)
        self.assertIn("MT35E 2.1", out)
        self.assertIn("W0L0TEST000000001", out)
        self.assertIn("P0171", out)

    def test_read_verify_write_sim_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            stock = Path(d) / "stock.bin"
            rc, out, err = run_cli("read", "--sim", "-o", str(stock))
            self.assertEqual(rc, 0, err)
            self.assertEqual(stock.stat().st_size, SIM_FLASH_SIZE)
            self.assertEqual(stock.read_bytes(), bytes(build_demo_flash()))
            self.assertIn("SHA-256", out)

            rc, out, err = run_cli("verify", "--sim", str(stock))
            self.assertEqual(rc, 0, err)
            self.assertIn("совпадает побайтно", out)

            data = bytearray(stock.read_bytes())
            data[0x2000:0x2040] = bytes(range(0x40))
            mod = Path(d) / "mod.bin"
            mod.write_bytes(data)
            backup = Path(d) / "backup.bin"
            rc, out, err = run_cli(
                "write", "--sim", str(mod), "--backup", str(backup), "--yes"
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("ПРОВЕРКА ПРОЙДЕНА", out)
            self.assertEqual(backup.read_bytes(), stock.read_bytes())
            self.assertIn("Резервная копия сохранена", out)

            # Writing a file that exists must be refused without --overwrite.
            rc, _out, err = run_cli("read", "--sim", "-o", str(stock))
            self.assertEqual(rc, 2)
            self.assertIn("уже существует", err)

    def test_verify_mismatch_sim(self):
        with tempfile.TemporaryDirectory() as d:
            stock = Path(d) / "stock.bin"
            self.assertEqual(run_cli("read", "--sim", "-o", str(stock))[0], 0)
            data = bytearray(stock.read_bytes())
            data[0x10] ^= 0xFF
            mod = Path(d) / "mod.bin"
            mod.write_bytes(data)
            rc, out, _err = run_cli("verify", "--sim", str(mod))
            self.assertEqual(rc, 1)
            self.assertIn("ОБНАРУЖЕНЫ РАЗЛИЧИЯ", out)
            self.assertIn("0x000010", out)

    def test_verify_small_image_sim(self):
        with tempfile.TemporaryDirectory() as d:
            small = Path(d) / "part.bin"
            small.write_bytes(bytes(build_demo_flash())[:4096])
            rc, out, err = run_cli("verify", "--sim", str(small), "--pre", "10 86")
            self.assertEqual(rc, 0, err)
            self.assertIn("OK", out)

    def test_write_sim_wma(self):
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d) / "fw.bin"
            payload = bytes(range(256)) * 2 + b"\xAA" * 128  # 640 bytes
            fw.write_bytes(payload)
            rc, out, err = run_cli("write", "--sim", str(fw), "--method", "wma", "--yes", "--no-verify")
            self.assertEqual(rc, 0, err)
            self.assertIn("Проверка после записи отключена", out)

    def test_write_gates_for_real_adapter(self):
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d) / "fw.bin"
            fw.write_bytes(b"\x00" * 1024)
            rc, _out, err = run_cli("write", str(fw))
            self.assertEqual(rc, 2)
            self.assertIn("ЗАБЛОКИРОВАНА", err)
            rc, _out, err = run_cli("write", str(fw), "--experimental-write")
            self.assertEqual(rc, 2)
            self.assertIn("--backup", err)
            # Not 512 KiB and missing backup: backup complaint comes first.
            rc, _out, err = run_cli("write", str(fw), "--experimental-write", "--backup", "b.bin")
            self.assertEqual(rc, 2)
            self.assertIn("размер прошивки", err.lower())

    def test_raw_and_dtc_sim(self):
        rc, out, _err = run_cli("raw", "--sim", "1A 81")
        self.assertEqual(rc, 0)
        self.assertIn("5A 81 4D 54 33 35 45 20 32 2E 31", out)
        rc, out, _err = run_cli("raw", "--sim", "1A 8F")
        self.assertEqual(rc, 1)
        self.assertIn("NRC 0x12", out)
        rc, out, _err = run_cli("dtc", "read", "--sim")
        self.assertEqual(rc, 0)
        self.assertIn("P0171", out)
        rc, out, _err = run_cli("dtc", "clear", "--sim")
        self.assertEqual(rc, 0)
        self.assertIn("ClearDiagnosticInformation", out)
        self.assertIn("После очистки: нет кодов", out)

    def test_probe_and_ident_sim(self):
        rc, out, _err = run_cli("probe", "--sim", "--length", "8")
        self.assertEqual(rc, 0)
        self.assertIn("RequestUpload @ 0x80000000", out)
        self.assertIn("ReadDTCByStatus", out)
        rc, out, _err = run_cli("probe", "--sim", "--length", "8", "--sessions", "--bases", "0x80000000")
        self.assertEqual(rc, 0)
        self.assertIn("StartDiagnosticSession 0x85", out)
        self.assertIn("сессия 0x85", out)
        rc, out, _err = run_cli("ident", "--sim", "--ids", "80-82")
        self.assertEqual(rc, 0)
        self.assertIn("W0L0TEST000000001", out)
        self.assertIn("Shopcode: T123456789", out)
        self.assertIn("MT35E 2.1", out)

    def test_missing_firmware_file(self):
        rc, _out, err = run_cli("write", "--sim", "/nonexistent/nope.bin")
        self.assertEqual(rc, 2)
        self.assertIn("не найден", err.lower())

    def test_shopcode_command_sim(self):
        rc, out, err = run_cli("shopcode", "--sim")
        self.assertEqual(rc, 0, err)
        self.assertIn("Shopcode: T123456789", out)
        self.assertIn("2026-12-31", out)
        self.assertIn("W0L0TEST000000001", out)

    def test_ports_command_does_not_crash(self):
        rc, out, _err = run_cli("ports")
        self.assertIn(rc, (0, 1))
        self.assertTrue(out)

    def test_gui_parser_accepts_initial_tab(self):
        from mt35e_flasher.cli import build_parser

        args = build_parser().parse_args(["gui", "--sim", "--tab", "live"])
        self.assertTrue(args.sim)
        self.assertEqual(args.tab, "live")

    def test_configure_stdio_sets_utf8_and_replace_errors(self):
        class FakeStream:
            def __init__(self):
                self.kwargs = None

            def reconfigure(self, **kwargs):
                self.kwargs = kwargs

        out, err = FakeStream(), FakeStream()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            configure_stdio()
        self.assertEqual(out.kwargs, {"encoding": "utf-8", "errors": "replace"})
        self.assertEqual(err.kwargs, {"encoding": "utf-8", "errors": "replace"})
        # Streams without reconfigure (e.g. test StringIO wrappers) are tolerated.
        with mock.patch.object(sys, "stdout", io.StringIO()):
            configure_stdio()


if __name__ == "__main__":
    unittest.main()
