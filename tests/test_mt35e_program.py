import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher.cli import main
from mt35e_flasher.kline import encode_kline
from mt35e_flasher.mt35e import (
    MT35E_CAL_CHECKSUM_MARKER,
    MT35E_CAL_CHECKSUM_MARKER_OFFSET,
    MT35E_DEFAULT_SHOPCODE,
    MT35E_PROG_BLOCKS,
    MT35E_PROG_KEY,
    MT35E_PROG_SEED,
    MT35E_PROG_SIZE,
    FlashError,
    mt35e_bcd_date,
    mt35e_finish_programming,
    mt35e_fix_calibration_checksum,
    mt35e_image_checksum,
    mt35e_program_flash,
    mt35e_security_key,
    mt35e_unlock,
)
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SIM_PROG_KEY, SIM_PROG_SEED, SimulatedMT35EEcu


def build_prog_image() -> bytes:
    data = bytearray((i * 13 + 7) & 0xFF for i in range(MT35E_PROG_SIZE))
    data[:8] = b"TESTIMG1"
    data[MT35E_CAL_CHECKSUM_MARKER_OFFSET] = MT35E_CAL_CHECKSUM_MARKER
    return mt35e_fix_calibration_checksum(bytes(data))


def run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class MT35EHelpersTests(unittest.TestCase):
    def test_security_key_known_seed(self):
        self.assertEqual(mt35e_security_key(0x1E31), b"\x4B\xF8")
        self.assertEqual(MT35E_PROG_SEED, 0x1E31)
        self.assertEqual(MT35E_PROG_KEY, b"\x4B\xF8")
        # Algorithm 0x0C: key = ~(bswap16(seed) + 0x82E9) & 0xFFFF
        self.assertEqual(mt35e_security_key(0x0000), bytes.fromhex("7D16"))
        self.assertEqual(mt35e_security_key(0x1234), bytes.fromhex("4904"))
        self.assertEqual(mt35e_security_key(0xFFFF), bytes.fromhex("7D17"))

    def test_security_key_masks_seed_to_16_bits(self):
        self.assertEqual(mt35e_security_key(0x12345), mt35e_security_key(0x2345))

    def test_bcd_date(self):
        self.assertEqual(mt35e_bcd_date("2026-12-31"), bytes([0x20, 0x26, 0x12, 0x31]))
        self.assertEqual(mt35e_bcd_date(b"\x20\x26\x12\x31"), bytes([0x20, 0x26, 0x12, 0x31]))
        with self.assertRaises(ValueError):
            mt35e_bcd_date("1999-01-01")

    def test_force_long_kline_format(self):
        self.assertEqual(encode_kline(b"\x10\x85", force_long=True), bytes.fromhex("80 11 F1 02 10 85"))
        self.assertEqual(encode_kline(b"\x10\x85"), bytes.fromhex("82 11 F1 10 85"))
        payload = b"\x36" + b"\xA0\x80\x00" + b"\x00" * 10
        self.assertEqual(encode_kline(payload, force_long=True)[:4], bytes([0x80, 0x11, 0xF1, len(payload)]))

    def test_real_image_checksum_known(self):
        # Captured SPS log: routine 31 02 returned 13 3E for the 491520-byte image.
        # The real image is not in the repo; check the algorithm on a small sample
        # plus the documented constant relationship.
        self.assertEqual(mt35e_image_checksum(bytes([0xFF]) * 256), 0xFF00 & 0xFFFF)
        self.assertEqual(mt35e_image_checksum(b"\x01\x02\x03"), 6)


class OtherSeedEcu(SimulatedMT35EEcu):
    """ECU with a different seed; accepts the key computed by algorithm 0x0C."""

    def _security_access(self, payload: bytes) -> bytes:
        if len(payload) == 2 and payload[1] == 0x01:
            self.security_seed_requested = True
            return bytes([0x67, 0x01, 0x12, 0x34])
        if len(payload) == 4 and payload[1] == 0x02:
            if self.security_seed_requested and payload[2:] == mt35e_security_key(0x1234):
                self.security_unlocked = True
                return bytes([0x67, 0x02])
            self.security_unlocked = False
            return self._neg(0x27, 0x35)
        return super()._security_access(payload)


class ReauthDelayOnceEcu(SimulatedMT35EEcu):
    """Real-ECU behaviour: first 27 02 after the resets gets NRC 0x37."""

    def __init__(self) -> None:
        super().__init__()
        self.resets = 0
        self.reauth_delay_errors = 0

    def _ecu_reset(self, payload: bytes) -> bytes:
        reply = super()._ecu_reset(payload)
        self.resets += 1
        return reply

    def _security_access(self, payload: bytes) -> bytes:
        if (
            self.resets >= 2
            and len(payload) == 4
            and payload[1] == 0x02
            and payload[2:] == SIM_PROG_KEY
            and self.reauth_delay_errors == 0
        ):
            self.reauth_delay_errors += 1
            return self._neg(0x27, 0x37)
        return super()._security_access(payload)


class BadChecksumEcu(SimulatedMT35EEcu):
    def _start_routine(self, payload: bytes) -> bytes:
        if len(payload) >= 2 and payload[1] == 0x02:
            if not self.security_unlocked:
                return self._neg(0x31, 0x33)
            return bytes([0x71, 0x02, 0x00, 0x00])
        return super()._start_routine(payload)


class MT35EProgramSimTests(unittest.TestCase):
    def setUp(self):
        self.ecu = SimulatedMT35EEcu()
        self.s = open_sim(ecu=self.ecu)

    def tearDown(self):
        self.s.close()

    def test_unlock_sim(self):
        steps: list[str] = []
        key = mt35e_unlock(self.s.client, step=steps.append)
        self.assertEqual(key, b"\x4B\xF8")
        self.assertFalse(self.s.client.long_format)
        self.assertIn("Сессия 10 85 — выполнено", steps)
        self.assertIn("SecurityAccess 27 01: seed 1E 31 — выполнено", steps)
        self.assertIn("SecurityAccess 27 02: ключ 4B F8 принят — выполнено", steps)
        self.assertIn("Сброс ЭБУ 11 01 — выполнено", steps)
        self.assertIn(b"\x27\x02\x4B\xF8", self.ecu.requests_seen)
        # Unlock with reset leaves the ECU out of communication.
        self.assertFalse(self.ecu.comm_started)
        self.assertFalse(self.ecu.security_unlocked)

    def test_unlock_other_seed_uses_algorithm(self):
        self.s.close()
        self.ecu = OtherSeedEcu()
        self.s = open_sim(ecu=self.ecu)
        key = mt35e_unlock(self.s.client)
        self.assertEqual(key, bytes.fromhex("4904"))
        self.assertIn(b"\x27\x02\x49\x04", self.ecu.requests_seen)

    def test_program_full_sequence_sim(self):
        image = build_prog_image()
        steps: list[str] = []
        progress: list[tuple[int, int]] = []
        result = mt35e_program_flash(
            self.s.client,
            image,
            vin="W0L0TEST000000001",
            shopcode="T000000000",
            prog_date="2026-12-31",
            step=steps.append,
            progress=lambda done, total: progress.append((done, total)),
            reset_delay_s=0.0,
            reauth_delay_s=0.0,
        )
        # Simulator state
        self.assertEqual(bytes(self.ecu.prog_region), image)
        self.assertEqual(self.ecu.prog_vin, b"W0L0TEST000000001")
        self.assertEqual(self.ecu.prog_shopcode, b"T000000000")
        self.assertEqual(self.ecu.prog_date, bytes([0x20, 0x26, 0x12, 0x31]))
        self.assertEqual(self.ecu.routine_08_attempts, 3)
        # Result
        self.assertEqual(result.bytes_written, MT35E_PROG_SIZE)
        self.assertEqual(result.blocks, MT35E_PROG_BLOCKS)
        self.assertEqual(result.blocks, 1967)
        self.assertEqual(result.checksum, mt35e_image_checksum(image))
        self.assertEqual(result.ecu_checksum, result.checksum)
        self.assertEqual(result.vin, "W0L0TEST000000001")
        self.assertEqual(result.shopcode, "T000000000")
        self.assertEqual(result.prog_date, "2026-12-31")
        self.assertFalse(self.s.client.long_format)
        self.assertEqual(progress[-1], (MT35E_PROG_SIZE, MT35E_PROG_SIZE))
        # Requests on the wire (payloads)
        reqs = self.ecu.requests_seen
        self.assertEqual(reqs.count(b"\x27\x01"), 2)
        self.assertEqual(reqs.count(b"\x11\x01"), 2)
        self.assertEqual(reqs.count(b"\x82"), 2)
        self.assertIn(b"\x27\x02\x4B\xF8", reqs)
        self.assertIn(b"\x31\xFD", reqs)
        self.assertIn(b"\x31\x01", reqs)
        self.assertIn(b"\x31\x02", reqs)
        self.assertIn(b"\x31\x08", reqs)
        self.assertIn(b"\x83\x00", reqs)
        self.assertIn(b"\x83\x03\x00\xFE\x01\xFE\x00", reqs)
        self.assertIn(b"\x3B\x90W0L0TEST000000001", reqs)
        self.assertIn(b"\x3B\x98T000000000", reqs)
        self.assertIn(b"\x3B\x99\x20\x26\x12\x31", reqs)
        # Completion messages after every operation
        text = "\n".join(steps)
        for fragment in (
            "Сессия 10 85 — выполнено",
            "SecurityAccess 27 01: seed 1E 31 — выполнено",
            "SecurityAccess 27 02: ключ 4B F8 принят — выполнено",
            "Рутина 31 FD — выполнено",
            "Тайминги 83 00 — выполнено",
            "Тайминги 83 03 — выполнено",
            "Рутина 31 01 (стирание) — выполнено",
            "RequestDownload 34 — выполнено (ответ 74 FF)",
            "TransferData 36: 491520 байт, 1967 блоков — выполнено",
            "RequestTransferExit 37 — выполнено",
            "Рутина 31 02 (проверка) — выполнено, контрольная сумма",
            "Сброс ЭБУ 11 01 — выполнено",
            "Fast Init после сброса — выполнено",
            "Повторный сброс ЭБУ 11 01 — выполнено",
            "Fast Init (повторно) — выполнено",
            "Повторный SecurityAccess",
            "Запись VIN 3B 90 (W0L0TEST000000001) — выполнено",
            "Запись кода 3B 98 (T000000000) — выполнено",
            "Запись даты 3B 99 (20 26 12 31) — выполнено",
            "Рутина 31 08 — выполнено",
            "Финальная остановка обмена 82 — выполнено",
        ):
            self.assertIn(fragment, text)

    def test_program_reads_vin_from_ecu_sim(self):
        image = build_prog_image()
        result = mt35e_program_flash(
            self.s.client, image, prog_date="2026-12-31", reset_delay_s=0.0, reauth_delay_s=0.0
        )
        self.assertEqual(result.vin, "W0L0TEST000000001")
        self.assertEqual(self.ecu.prog_vin, b"W0L0TEST000000001")

    def test_program_checksum_mismatch_raises(self):
        self.s.close()
        self.ecu = BadChecksumEcu()
        self.s = open_sim(ecu=self.ecu)
        with self.assertRaises(FlashError) as cm:
            mt35e_program_flash(
                self.s.client,
                build_prog_image(),
                vin="W0L0TEST000000001",
                prog_date="2026-12-31",
                reset_delay_s=0.0,
                reauth_delay_s=0.0,
            )
        self.assertIn("контрольная сумма не совпала", str(cm.exception))

    def test_program_retries_reauth_after_nrc_37_sim(self):
        self.s.close()
        self.ecu = ReauthDelayOnceEcu()
        self.s = open_sim(ecu=self.ecu)
        steps: list[str] = []
        result = mt35e_program_flash(
            self.s.client,
            build_prog_image(),
            vin="W0L0TEST000000001",
            shopcode="T000000000",
            prog_date="2026-12-31",
            step=steps.append,
            reset_delay_s=0.0,
            reauth_delay_s=0.01,
        )
        self.assertEqual(result.bytes_written, MT35E_PROG_SIZE)
        self.assertEqual(self.ecu.reauth_delay_errors, 1)
        self.assertEqual(self.ecu.requests_seen.count(b"\x27\x02\x4B\xF8"), 3)
        self.assertTrue(any("NRC 0x37" in s for s in steps))
        self.assertTrue(any("Fast Init перед повтором SecurityAccess" in s for s in steps))

    def test_finish_programming_sim_completes_only_tail(self):
        steps: list[str] = []
        result = mt35e_finish_programming(
            self.s.client,
            vin="W0L0TEST000000001",
            shopcode="T000000000",
            prog_date="2026-12-31",
            step=steps.append,
            reset_delay_s=0.0,
            reauth_delay_s=0.0,
        )
        self.assertEqual(result.vin, "W0L0TEST000000001")
        self.assertEqual(result.prog_date, "2026-12-31")
        self.assertEqual(self.ecu.prog_vin, b"W0L0TEST000000001")
        self.assertEqual(self.ecu.prog_shopcode, b"T000000000")
        self.assertEqual(self.ecu.prog_date, bytes([0x20, 0x26, 0x12, 0x31]))
        self.assertEqual(self.ecu.routine_08_attempts, 3)
        self.assertIn("Сброс ЭБУ 11 01 перед завершением — выполнено", steps)
        self.assertIn("Рутина 31 08 — выполнено", steps)
        reqs = self.ecu.requests_seen
        self.assertNotIn(b"\x31\x01", reqs)
        self.assertFalse(any(r.startswith(b"\x36") for r in reqs))
        self.assertFalse(any(r.startswith(b"\x34") for r in reqs))
        self.assertIn(b"\x3B\x90W0L0TEST000000001", reqs)
        self.assertIn(b"\x3B\x98T000000000", reqs)
        self.assertIn(b"\x3B\x99\x20\x26\x12\x31", reqs)

    def test_finish_cli_sim_postcheck(self):
        rc, out, err = run_cli(
            "finish", "--sim",
            "--vin", "W0L0TEST000000001",
            "--shopcode", "T000000000",
            "--prog-date", "2026-12-31",
            "--post-check",
            "--baseline-dtc", "P0171,P0300,P0420",
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("[OK] Завершение программирования MT35E — выполнено", out)
        self.assertIn("✓ DTC: новых кодов нет; остались прежние", out)
        self.assertIn("[OK] Пост-проверка пройдена — выполнено", out)

    def test_finish_real_blocks_default_shopcode_before_connecting(self):
        rc, _out, err = run_cli(
            "finish", "--yes", "--prog-date", "2026-12-31"
        )
        self.assertEqual(rc, 2)
        self.assertIn("Shopcode", err)
        self.assertIn("T000000000", err)
        self.assertNotIn("Ошибка связи", err)

    def test_program_bad_size_rejected(self):
        with self.assertRaises(FlashError) as cm:
            mt35e_program_flash(self.s.client, b"\x00" * 1024)
        self.assertIn("491520", str(cm.exception))

    def test_program_full_sequence_via_cli_sim(self):
        image = build_prog_image()
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d) / "x0900001.bin"
            fw.write_bytes(image)
            rc, out, err = run_cli(
                "program", "--sim", str(fw),
                "--vin", "W0L0TEST000000001",
                "--shopcode", "T000000000",
                "--prog-date", "2026-12-31",
            )
        self.assertEqual(rc, 0, err)
        self.assertIn("[OK] Сессия 10 85 — выполнено", out)
        self.assertIn("[OK] Рутина 31 01 (стирание) — выполнено", out)
        self.assertIn("[OK] TransferData 36: 491520 байт, 1967 блоков — выполнено", out)
        self.assertIn("[OK] Рутина 31 02 (проверка) — выполнено, контрольная сумма", out)
        self.assertIn("[OK] Программирование MT35E завершено", out)
        self.assertIn("контрольная сумма", out)

    def test_unlock_cli_sim(self):
        rc, out, err = run_cli("unlock", "--sim")
        self.assertEqual(rc, 0, err)
        self.assertIn("[OK] SecurityAccess 27 02: ключ 4B F8 принят — выполнено", out)
        self.assertIn("[OK] Проверка SecurityAccess завершена успешно.", out)

    def test_program_real_write_gate(self):
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d) / "image.bin"
            fw.write_bytes(build_prog_image())
            rc, _out, err = run_cli("program", str(fw))
        self.assertEqual(rc, 2)
        self.assertIn("ЗАБЛОКИРОВАНА", err)

    def test_program_real_blocks_default_shopcode_before_connecting(self):
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d) / "image.bin"
            fw.write_bytes(build_prog_image())
            rc, _out, err = run_cli(
                "program", str(fw), "--allow-real-write", "--yes"
            )
        self.assertEqual(rc, 2)
        self.assertIn("Shopcode", err)
        self.assertIn("T000000000", err)
        self.assertNotIn("Ошибка связи", err)

    def test_program_real_blocks_bad_date_before_connecting(self):
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d) / "image.bin"
            fw.write_bytes(build_prog_image())
            rc, _out, err = run_cli(
                "program", str(fw), "--allow-real-write", "--yes",
                "--shopcode", "T123456789", "--prog-date", "not-a-date",
            )
        self.assertEqual(rc, 2)
        self.assertIn("Дата программирования", err)
        self.assertNotIn("Ошибка связи", err)

    def test_program_sim_rejects_recover_flag(self):
        with tempfile.TemporaryDirectory() as d:
            fw = Path(d) / "image.bin"
            fw.write_bytes(build_prog_image())
            rc, _out, err = run_cli("program", "--sim", str(fw), "--recover")
        self.assertEqual(rc, 2)
        self.assertIn("--recover", err)


if __name__ == "__main__":
    unittest.main()
