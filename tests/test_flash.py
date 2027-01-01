import unittest

from mt35e_flasher.mt35e import (
    MT35E_FLASH_SIZE,
    FlashCancelled,
    FlashError,
    identify_ecu,
    probe_read_services,
    read_flash,
    write_flash_download,
    write_flash_wma,
)
from mt35e_flasher.session import open_sim
from mt35e_flasher.sim import SIM_BASES, SimulatedMT35EEcu, build_demo_flash


class NoReadEcu(SimulatedMT35EEcu):
    """ECU that refuses all standard read services."""

    def _handle(self, payload: bytes) -> bytes:
        if payload and payload[0] in (0x23, 0x35):
            return self._neg(payload[0], 0x11)
        return super()._handle(payload)


class SlowUploadEcu(SimulatedMT35EEcu):
    """ECU with an unusual max block length (2 bytes) to test packet boundaries."""

    def _request_upload(self, payload: bytes) -> bytes:
        resp = super()._request_upload(payload)
        if resp and resp[0] == 0x75:
            return bytes([0x75, 0x01, 32])  # LFI low-nibble variant: 1-byte length
        return resp

    def _transfer_data(self, payload: bytes) -> bytes:
        if self.upload is not None:
            state = self.upload
            chunk = min(31, state["size"] - state["done"])
            data = self.read_memory(state["addr"] + state["done"], chunk)
            state["done"] += chunk
            return bytes([0x76]) + data
        return super()._transfer_data(payload)


class FlashSimTests(unittest.TestCase):
    def setUp(self):
        self.ecu = SimulatedMT35EEcu()
        self.s = open_sim(ecu=self.ecu)

    def tearDown(self):
        self.s.close()

    def test_identify_ecu(self):
        ident = identify_ecu(self.s.client, ids=range(0x80, 0xA0))
        self.assertEqual(ident.vin, "W0L0TEST000000001")
        self.assertEqual(ident.values[0x81], b"MT35E 2.1")
        self.assertTrue(ident.looks_like_mt35e)
        self.assertIn(0x8F, ident.errors)
        self.assertEqual(ident.errors[0x8F], "NRC 0x12")
        self.assertTrue(any("MT35E 2.1" in line for line in ident.lines()))

    def test_decode_real_mt35e_ident_record(self):
        from mt35e_flasher.mt35e import IdentificationResult, decode_ident_value

        raw80 = bytes.fromhex(
            "57 30 4C 30 54 45 53 54 30 30 30 30 30 30 30 30 31 "
            "54 30 30 30 30 30 30 30 30 30 20 "
            "26 09 21 44 45 4C 20 20 "
            "30 31 31 44 32 32 39 39 35 30 35 35 35 36 32 39 32 35 20 "
            "45 5A 46 48 57 44 00 07 "
            "44 30 36 30 30 31 35 5A 31 36 58 45 50 1D 02 "
            "50 4F 50 33 33 30 39 20"
        )
        result = IdentificationResult(values={0x80: raw80})
        shown = decode_ident_value(raw80, 0x80)
        self.assertIn("VIN W0L0TEST000000001", shown)
        self.assertIn("D060015Z16XEP", shown)
        self.assertIn("POP3309", shown)
        self.assertEqual(result.shopcode, "T000000000")
        self.assertEqual(result.programming_date, "2026-09-21")
        from mt35e_flasher.mt35e import parse_ident_80, read_ecu_ident_80, read_ecu_shopcode

        self.assertEqual(parse_ident_80(raw80).shopcode, "T000000000")
        self.assertEqual(parse_ident_80(raw80[:27]).programming_date, None)
        info = read_ecu_ident_80(self.s.client)
        self.assertEqual(info.vin, "W0L0TEST000000001")
        self.assertEqual(info.shopcode, "T123456789")
        self.assertEqual(info.programming_date, "2026-12-31")
        self.assertEqual(read_ecu_shopcode(self.s.client), "T123456789")
        self.assertTrue(result.looks_like_mt35e)
        self.assertTrue(IdentificationResult(values={0x80: b"DELCO"}).looks_like_mt35e)
        self.assertFalse(IdentificationResult(values={0x80: b"BOSCH EDC17"}).looks_like_mt35e)

    def test_probe_all_ok(self):
        items = probe_read_services(self.s.client)
        self.assertTrue(items)
        self.assertTrue(all(it.ok for it in items), [it for it in items if not it.ok])

    def test_probe_with_sessions(self):
        items = probe_read_services(
            self.s.client, bases=(0x80000000,), length=8, try_sessions=True
        )
        self.assertTrue(all(it.ok for it in items), [it for it in items if not it.ok])
        names = [it.name for it in items]
        self.assertTrue(any("StartDiagnosticSession 0x85" in n for n in names))
        self.assertTrue(any("ReadMemoryByAddress" in n and "сессия 0x85" in n for n in names))
        self.assertTrue(any("Возврат в сессию 0x81" in n for n in names))
        # After the probe, the ECU must be back in the default session.
        self.assertEqual(self.ecu.session, 0x81)

    def test_read_flash_upload_auto(self):
        result = read_flash(self.s.client, progress=lambda a, b: None)
        self.assertEqual(result.method, "upload")
        self.assertEqual(result.base, 0x80000000)
        self.assertEqual(result.data, bytes(build_demo_flash()))
        self.assertEqual(len(result.data), MT35E_FLASH_SIZE)

    def test_read_flash_rba(self):
        result = read_flash(self.s.client, 100_000, base=0x80000000, method="rba", chunk_size=60)
        self.assertEqual(result.method, "rba")
        self.assertEqual(result.data, bytes(self.ecu.flash[:100_000]))

    def test_read_flash_base_fallback(self):
        # Address 0xA0000000 is also mapped by the demo ECU; force non-default base.
        result = read_flash(self.s.client, 4096, base=0xA0000000, method="upload")
        self.assertEqual(result.base, 0xA0000000)
        self.assertEqual(result.data, bytes(self.ecu.flash[:4096]))

    def test_read_flash_unusual_max_block(self):
        self.s.close()
        self.s = open_sim(ecu=SlowUploadEcu())
        result = read_flash(self.s.client, 5000, base=0x80000000, method="upload")
        self.assertEqual(result.data, bytes(self.ecu.flash[:5000]))

    def test_read_flash_no_standard_services(self):
        self.s.close()
        self.s = open_sim(ecu=NoReadEcu())
        with self.assertRaises(FlashError) as cm:
            read_flash(self.s.client, 1024, bases=(0x80000000,), method="auto")
        text = str(cm.exception)
        self.assertIn("сервисами KWP2000", text)
        self.assertIn("NRC 0x11", text)

    def test_read_cancel(self):
        calls = {"n": 0}

        def cancel() -> bool:
            calls["n"] += 1
            return calls["n"] > 3

        with self.assertRaises(FlashCancelled):
            read_flash(self.s.client, 10000, base=0x80000000, method="upload", cancel=cancel)
        # The upload state must have been closed by RequestTransferExit.
        self.assertIsNone(self.ecu.upload)

    def test_write_download_and_pre_post_steps(self):
        base = 0x80000000
        payload = bytes((i * 7) & 0xFF for i in range(5000))
        write_flash_download(
            self.s.client,
            base,
            payload,
            pre_steps=["10 85", "sleep:1"],
            post_steps=["10 81"],
        )
        self.assertEqual(self.ecu.read_memory(base, 5000), payload)
        self.assertIn(bytes([0x10, 0x85]), self.ecu.requests_seen)
        self.assertIn(bytes([0x10, 0x81]), self.ecu.requests_seen)
        self.assertIsNone(self.ecu.download)
        read_back = read_flash(self.s.client, 5000, base=base, method="rba")
        self.assertEqual(read_back.data, payload)

    def test_write_wma(self):
        base = 0xA0000000
        payload = bytes((i * 13 + 5) & 0xFF for i in range(300))
        write_flash_wma(self.s.client, base, payload, chunk_size=48)
        self.assertEqual(self.ecu.read_memory(base, 300), payload)
        read_back = read_flash(self.s.client, 300, base=base, method="upload")
        self.assertEqual(read_back.data, payload)

    def test_write_bad_address_negative(self):
        with self.assertRaises(FlashError):
            read_flash(self.s.client, 16, base=0x12340000, method="upload")
        # Direct write service raises NegativeResponseError (a TransportError/KwpError)
        from mt35e_flasher.kwp import NegativeResponseError

        with self.assertRaises(NegativeResponseError) as cm:
            write_flash_wma(self.s.client, 0x12340000, b"\x01\x02\x03\x04")
        self.assertEqual(cm.exception.nrc, 0x31)

    def test_write_download_unknown_step_fails_before_transfer(self):
        from mt35e_flasher.kwp import NegativeResponseError

        with self.assertRaises(NegativeResponseError):
            write_flash_download(self.s.client, 0x80000000, b"\x00" * 100, pre_steps=["10 99"])
        self.assertIsNone(self.ecu.download)
        self.assertEqual(self.ecu.read_memory(0x80000000, 4), bytes(self.ecu.flash[:4]))


if __name__ == "__main__":
    unittest.main()
