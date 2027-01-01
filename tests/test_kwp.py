import unittest

from mt35e_flasher.kline import decode_kline, encode_kline, parse_alfid_data, parse_mem_request
from mt35e_flasher.kwp import (
    KwpClient,
    KwpProtocolError,
    NegativeResponseError,
    NoResponseError,
    decode_dtc_code,
)
from mt35e_flasher.session import open_sim


class KlineCodecTests(unittest.TestCase):
    def test_short_message(self):
        data = encode_kline(bytes([0x1A, 0x90]), 0x11, 0xF1)
        self.assertEqual(data, bytes([0x82, 0x11, 0xF1, 0x1A, 0x90]))
        self.assertEqual(decode_kline(data), (0x82, 0x11, 0xF1, bytes([0x1A, 0x90])))

    def test_long_message_uses_separate_length_byte(self):
        payload = bytes(range(100))
        data = encode_kline(payload, 0x11, 0xF1)
        self.assertEqual(data[:4], bytes([0x80, 0x11, 0xF1, 100]))
        self.assertEqual(len(data), 104)
        fmt, tgt, src, decoded = decode_kline(data)
        self.assertEqual((fmt, tgt, src, decoded), (0x80, 0x11, 0xF1, payload))

    def test_malformed(self):
        self.assertIsNone(decode_kline(b""))
        self.assertIsNone(decode_kline(bytes([0x82, 0x11, 0xF1, 0x1A])))  # truncated
        self.assertIsNone(decode_kline(bytes([0x05, 0x11, 0xF1, 0x1A])))  # no 0x80 bit
        self.assertIsNone(decode_kline(bytes([0x80, 0x11, 0xF1, 5, 1, 2])))  # long but short

    def test_memory_request_parsing(self):
        alfid = 0x44
        rest = bytes([alfid]) + (0x80000000).to_bytes(4, "big") + (0x1234).to_bytes(4, "big")
        self.assertEqual(parse_mem_request(rest), (0x80000000, 0x1234))
        self.assertEqual(parse_mem_request(bytes([0x24]) + b"\x00\x00\x00\x10" + b"\x01\x00"), (0x10, 0x100))
        with self.assertRaises(ValueError):
            parse_mem_request(bytes([0x44, 0x00]))
        addr, data = parse_alfid_data(bytes([0x44]) + b"\x80\x00\x10\x00" + b"ABC")
        self.assertEqual((addr, data), (0x80001000, b"ABC"))


class KwpClientSimTests(unittest.TestCase):
    def setUp(self):
        self.session = open_sim()
        self.client = self.session.client

    def tearDown(self):
        self.session.close()

    def test_init_fast_and_five_baud(self):
        self.assertTrue(self.client.initialized)
        self.assertEqual(self.client.last_key_bytes, bytes([0x8F, 0x3A]))
        self.session.close()
        s2 = open_sim(init="five")
        try:
            self.assertTrue(s2.client.initialized)
            self.assertEqual(s2.client.last_key_bytes, bytes([0x8F, 0x3A]))
        finally:
            s2.close()

    def test_init_none_then_request(self):
        s2 = open_sim(init="none")
        try:
            # "none" skips StartCommunication entirely (initialized is set so
            # that the client is usable), but the ECU still expects it.
            self.assertTrue(s2.client.initialized)
            self.assertFalse(s2.adapter.ecu.comm_started)  # type: ignore[union-attr]
            with self.assertRaises(NegativeResponseError) as cm:
                s2.client.tester_present()
            self.assertEqual(cm.exception.nrc, 0x22)
        finally:
            s2.close()

    def test_wrong_target_no_response(self):
        s2 = open_sim()
        try:
            s2.client.target = 0x12
            self.assertIsNone(s2.client.send_raw(b"\x3E", timeout_ms=60))
            with self.assertRaises(NoResponseError):
                s2.client.request(b"\x3E", timeout_ms=60)
        finally:
            s2.close()

    def test_identification(self):
        raw80 = self.client.read_identification(0x80)
        self.assertTrue(raw80.startswith(b"W0L0TEST000000001"), raw80[:40])
        from mt35e_flasher.mt35e import parse_ident_80

        info = parse_ident_80(raw80)
        self.assertEqual(info.vin, "W0L0TEST000000001")
        self.assertEqual(info.shopcode, "T123456789")
        self.assertEqual(info.programming_date, "2026-12-31")
        self.assertEqual(self.client.read_identification(0x81), b"MT35E 2.1")
        self.assertEqual(self.client.read_identification(0x90), b"W0L0TEST000000001")
        with self.assertRaises(NegativeResponseError) as cm:
            self.client.read_identification(0x8F)
        self.assertEqual(cm.exception.nrc, 0x12)

    def test_sessions_and_tester_present(self):
        self.assertEqual(self.client.tester_present(), b"\x7E")
        self.assertEqual(self.client.start_diagnostic_session(0x85), bytes([0x50, 0x85]))
        with self.assertRaises(NegativeResponseError) as cm:
            self.client.start_diagnostic_session(0x99)
        self.assertEqual(cm.exception.nrc, 0x12)
        self.assertEqual(self.client.stop_communication(), b"\xC2")

    def test_dtc(self):
        dtcs = self.client.read_dtc_by_status()
        self.assertEqual([d.code_text for d in dtcs], ["P0171", "P0300", "P0420"])
        self.assertEqual(dtcs[0].status, 0x2F)
        self.assertEqual(self.client.clear_dtc(), b"\x54")
        self.assertEqual(self.client.read_dtc_by_status(), [])

    def test_decode_dtc_code(self):
        self.assertEqual(decode_dtc_code(0x0171), "P0171")
        self.assertEqual(decode_dtc_code(0x4301), "C0301")
        self.assertEqual(decode_dtc_code(0x8ABC), "B0ABC")
        self.assertEqual(decode_dtc_code(0xC123), "U0123")

    def test_local_id(self):
        data = self.client.read_data_by_local_id(0x01)
        self.assertEqual(len(data), 106)
        self.assertEqual(data[39], 130)  # ECT raw A = 90 °C + 40
        self.assertEqual(self.client.read_data_by_local_id(0x03), bytes([0x80, 0x30]))
        with self.assertRaises(NegativeResponseError):
            self.client.read_data_by_local_id(0x77)

    def test_read_memory_by_address(self):
        data = self.client.read_memory_by_address(0x80000000, 16)
        self.assertEqual(data, b"DELCO MT35E 2.1 ")
        with self.assertRaises(NegativeResponseError) as cm:
            self.client.read_memory_by_address(0x12340000, 16)
        self.assertEqual(cm.exception.nrc, 0x31)

    def test_upload_and_download_roundtrip(self):
        base = 0x80000000
        max_block = self.client.request_upload(base, 100)
        self.assertEqual(max_block, 64)
        data = b""
        while len(data) < 100:
            data += self.client.upload_block()
        self.assertEqual(len(data), 100)
        self.assertEqual(data, self.session.adapter.ecu.read_memory(base, 100))  # type: ignore[union-attr]
        self.assertEqual(self.client.request_transfer_exit(), b"")

        payload = bytes(range(100))
        max_block = self.client.request_download(base + 0x1000, len(payload))
        self.assertEqual(max_block, 64)
        for off in range(0, len(payload), 63):
            self.client.download_block(payload[off : off + 63])
        self.client.request_transfer_exit()
        self.assertEqual(self.session.adapter.ecu.read_memory(base + 0x1000, 100), payload)  # type: ignore[union-attr]

    def test_negative_response_attributes(self):
        try:
            self.client.request_upload(0x12340000, 16)
        except NegativeResponseError as exc:
            self.assertEqual(exc.sid, 0x35)
            self.assertEqual(exc.nrc, 0x31)
        else:
            self.fail("NegativeResponseError expected")

    def test_protocol_error_on_wrong_positive_sid(self):
        # Simulate a device that returns the wrong positive SID once.
        class BadDevice:
            def __init__(self, inner):
                self.inner = inner

            def write(self, *a, **k):
                return self.inner.write(*a, **k)

            def clear_rx(self, *a, **k):
                return self.inner.clear_rx(*a, **k)

            def read(self, *a, **k):
                msgs = self.inner.read(*a, **k)
                if not msgs:
                    return msgs
                m = msgs[0]
                # Positive SID 0x63 is valid for 0x23, not for our 0x1A request.
                m.data = encode_kline(bytes([0x63, 0x90]), 0xF1, 0x11)
                return [m]

        orig = self.client.device
        self.client.device = BadDevice(orig)  # type: ignore[assignment]
        try:
            with self.assertRaises(KwpProtocolError):
                self.client.read_identification(0x90)
        finally:
            self.client.device = orig


if __name__ == "__main__":
    unittest.main()
