import struct
import unittest

from mt35e_flasher import constants as c
from mt35e_flasher.chipsoft import (
    ChipSoftDevice,
    checksum16,
    decode_msg,
    encode_msg,
    filter_block,
    frame,
    reply_len_ok,
)
from mt35e_flasher.sim import SimulatedMT35EEcu, VirtualChipSoftAdapter
from mt35e_flasher.transport import AdapterError, Message, TransportError


class ChipSoftWireTests(unittest.TestCase):
    def test_captured_frames_from_real_adapter(self):
        # Captured from a CHIPSOFT J2534 Pro, firmware 1.5.1 (from the
        # chipsoft-j2534 test-suite).
        self.assertEqual(frame(0x0D, b""), bytes([0x0D, 0, 0, 0, 0, 0, 0, 0]))
        self.assertEqual(checksum16(b"CHIPSOFT J2534 Pro v. 1.5.1"), 0x06C0)
        self.assertEqual(
            frame(c.CMD_CONNECT, struct.pack("<III", 4, 0, 10_400)),
            bytes([4, 0, 12, 0, 0, 0, 0xCC, 0, 4, 0, 0, 0, 0, 0, 0, 0, 0xA0, 0x28, 0, 0]),
        )

    def test_message_round_trip(self):
        raw = encode_msg(4, 1234, 0x100, 0, bytes([0x83, 0xF1, 0x11, 0xC1]))
        self.assertEqual(len(raw), 20)
        msg, err, used = decode_msg(raw)
        self.assertEqual((msg.protocol, msg.timestamp_ms, msg.rx_status, err, used), (4, 1234, 0x100, 0, 20))
        self.assertEqual(msg.data, bytes([0x83, 0xF1, 0x11, 0xC1]))
        with self.assertRaises(TransportError):
            decode_msg(raw[:18])

    def test_filter_block_is_21_bytes(self):
        b = filter_block(bytes([0xFF, 0x00]), 4, 0)
        self.assertEqual(len(b), 21)
        self.assertEqual(b[12], 2)
        self.assertEqual(b[13:17], bytes([4, 0, 0, 0]))
        with self.assertRaises(TransportError):
            filter_block(b"x" * 13, 4, 0)

    def test_reply_lengths(self):
        self.assertTrue(reply_len_ok(c.CMD_GET_VOLTAGE, bytes(4)))
        self.assertFalse(reply_len_ok(c.CMD_GET_VOLTAGE, bytes(3)))
        self.assertTrue(reply_len_ok(c.CMD_FAST_INIT, b""))
        fi = encode_msg(4, 0, 0, 0, bytes([1, 2, 3]))
        self.assertTrue(reply_len_ok(c.CMD_FAST_INIT, fi))
        self.assertFalse(reply_len_ok(c.CMD_FAST_INIT, fi[:18]))
        self.assertTrue(reply_len_ok(c.CMD_READ_MSGS, bytes([1, 2, 3])))


class ChipSoftDeviceTests(unittest.TestCase):
    def setUp(self):
        self.ecu = SimulatedMT35EEcu()
        self.adapter = VirtualChipSoftAdapter(ecu=self.ecu)
        self.port = self.adapter.port()
        self.dev = ChipSoftDevice(self.port, label="test")
        self.ch = self.dev.connect(c.PROTO_ISO14230, c.ISO9141_K_LINE_ONLY, 10_400)

    def tearDown(self):
        self.dev.close()

    def test_open_info_and_voltage(self):
        self.assertEqual(self.dev.model, c.MODEL_PRO)
        self.assertIn("CHIPSOFT J2534 Pro", self.dev.info)
        self.assertEqual(self.dev.firmware_version(), "1.5.1 (sim)")
        self.assertEqual(self.dev.battery_mv(), 13800)
        self.assertEqual(len(self.dev.serial_number()), 12)

    def test_connect_validation(self):
        with self.assertRaises(AdapterError) as cm:
            self.dev.connect(c.PROTO_ISO14230, 0, 10_400)
        self.assertEqual(cm.exception.status, c.STATUS_PROTOCOL_ALREADY_OPEN)
        dev_ch = self.dev.connect(c.PROTO_ISO15765, 0, 500_000)
        self.assertEqual(dev_ch, c.PROTO_ISO15765)
        self.dev.disconnect(dev_ch)
        with self.assertRaises(AdapterError) as cm:
            self.dev.connect(c.PROTO_ISO14230, 0, 0)
        self.assertEqual(cm.exception.status, c.STATUS_PROTOCOL_ALREADY_OPEN)
        self.dev.disconnect(self.ch)
        with self.assertRaises(AdapterError) as cm:
            self.dev.connect(c.PROTO_ISO14230, 0, 0)
        self.assertEqual(cm.exception.status, c.STATUS_INVALID_BAUD_FOR_PROTOCOL)

    def test_config_and_filters(self):
        self.dev.set_config(self.ch, [(c.CFG_P1_MAX, 40), (c.CFG_LOOPBACK, 0)])
        self.assertEqual(self.dev.get_config(self.ch, c.CFG_P1_MAX), 40)
        fid = self.dev.pass_all(self.ch)
        self.assertIsInstance(fid, int)
        self.dev.clear_filters(self.ch)

    def test_fast_init_and_kwp_exchange(self):
        req = bytes([0x81, 0x11, 0xF1, 0x81])  # StartCommunication to 0x11
        msg = self.dev.fast_init(self.ch, req)
        self.assertEqual(msg.data[:4], bytes([0x83, 0xF1, 0x11, 0xC1]))
        # No pass_all filter is needed by the simulator, but J2534-like devices
        # drop traffic until a filter is installed; add one and do a request.
        self.dev.pass_all(self.ch)
        self.dev.write(self.ch, bytes([0x82, 0x11, 0xF1, 0x1A, 0x90]))
        msgs = self.dev.read(self.ch, 1, 500)
        self.assertEqual(len(msgs), 1)
        # Response payload: 5A 90 + VIN(17) = 19 bytes -> format 0x80|19 = 0x93
        self.assertEqual(msgs[0].data[:4], bytes([0x93, 0xF1, 0x11, 0x5A]))
        self.assertEqual(msgs[0].data[4:6], bytes([0x90, ord("W")]))

    def test_fast_init_no_response(self):
        req = bytes([0x81, 0x12, 0xF1, 0x81])  # wrong target, ECU stays silent
        with self.assertRaises(AdapterError) as cm:
            self.dev.fast_init(self.ch, req)
        self.assertEqual(cm.exception.status, c.STATUS_FAST_INIT_NO_RESPONSE)
        self.assertTrue(cm.exception.is_no_response())

    def test_five_baud_init(self):
        keys = self.dev.five_baud_init(self.ch, 0x33)
        self.assertEqual(keys, bytes([0x8F, 0x3A]))
        with self.assertRaises(AdapterError) as cm:
            self.dev.five_baud_init(self.ch, 0x34)
        self.assertEqual(cm.exception.status, c.STATUS_FIVE_BAUD_NO_RESPONSE)

    def test_read_returns_empty_on_timeout(self):
        self.dev.pass_all(self.ch)
        msgs = self.dev.read(self.ch, 1, 50)
        self.assertEqual(msgs, [])

    def test_loopback_is_skipped_by_rx_status(self):
        self.dev.pass_all(self.ch)
        self.dev.set_config(self.ch, [(c.CFG_LOOPBACK, 1)])
        # Wrong target: the ECU stays silent, so only the loopback copy arrives.
        self.dev.write(self.ch, bytes([0x81, 0x12, 0xF1, 0x3E]))
        first = self.dev.read(self.ch, 1, 200)
        self.assertEqual(len(first), 1)
        self.assertTrue(first[0].rx_status & c.RX_TX_MSG_TYPE)

    def test_incompatible_firmware_rejected(self):
        adapter = VirtualChipSoftAdapter()
        adapter.fw = "CHIPSOFT J2534 Pro v. 1.4.0"
        with self.assertRaises(AdapterError) as cm:
            ChipSoftDevice(adapter.port())
        self.assertEqual(cm.exception.status, c.STATUS_INCOMPATIBLE_FIRMWARE)

    def test_programming_voltage(self):
        self.dev.set_programming_voltage(12, 5000)
        self.assertEqual(self.dev.programming_voltage_mv(), 5000)
        self.dev.set_programming_voltage(c.AUX_PIN, 12000)  # AUX -> pin 12 on Pro
        self.assertEqual(self.dev.programming_voltage_mv(), 12000)


if __name__ == "__main__":
    unittest.main()
