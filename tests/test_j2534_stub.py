"""Tests for the optional J2534 DLL transport using a tiny C stub library.

Skipped when no C compiler is available (e.g. on Windows without MSVC).
The stub implements just enough of the J2534-1 API for a KWP2000 exchange.
"""

import ctypes
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mt35e_flasher import constants as c
from mt35e_flasher.j2534 import J2534DllDevice, PASSTHRU_MSG
from mt35e_flasher.kwp import KwpClient, NegativeResponseError

STUB_C = r"""
#include <stdint.h>
#include <string.h>

typedef struct {
    uint32_t ProtocolID, RxStatus, TxFlags, Timestamp, DataSize, ExtraDataIndex;
    uint8_t Data[4128];
} PASSTHRU_MSG;
typedef struct { uint32_t Parameter, Value; } SCONFIG;
typedef struct { uint32_t NumOfConfig; SCONFIG *ConfigPtr; } SCONFIG_LIST;

static uint8_t rx_data[4128];
static uint32_t rx_len = 0;
static int have_rx = 0;

long PassThruOpen(void *p, uint32_t *id) { (void)p; *id = 1; return 0; }
long PassThruClose(uint32_t id) { (void)id; return 0; }
long PassThruConnect(uint32_t id, uint32_t proto, uint32_t flags, uint32_t baud, uint32_t *ch) {
    (void)id; (void)proto; (void)flags; (void)baud; *ch = 7; return 0;
}
long PassThruDisconnect(uint32_t ch) { (void)ch; return 0; }
long PassThruReadVersion(uint32_t id, char *fw, char *dll, char *api) {
    (void)id; strcpy(fw, "1.5.1-stub"); strcpy(dll, "1.0-stub"); strcpy(api, "04.04"); return 0;
}
long PassThruGetLastError(char *buf) { strcpy(buf, "stub error text"); return 0; }
long PassThruStartMsgFilter(uint32_t ch, uint32_t kind, PASSTHRU_MSG *mask, PASSTHRU_MSG *pat, PASSTHRU_MSG *flow, uint32_t *fid) {
    (void)ch; (void)kind; (void)flow; (void)pat;
    if (mask->DataSize == 4) return 0x07; /* force fallback to a 1-byte mask */
    *fid = 42; return 0;
}
long PassThruIoctl(uint32_t ch, uint32_t id, void *in, void *out) {
    (void)ch;
    if (id == 3) { *(uint32_t*)out = 13800; return 0; }
    if (id == 2) { return 0; }
    if (id == 1) {
        SCONFIG_LIST *ol = (SCONFIG_LIST*)out;
        ol->ConfigPtr[0].Value = 40; ol->NumOfConfig = 1; return 0;
    }
    if (id == 5) {
        PASSTHRU_MSG *im = (PASSTHRU_MSG*)in; PASSTHRU_MSG *om = (PASSTHRU_MSG*)out;
        if (im->DataSize != 4 || im->Data[3] != 0x81) return 0x07;
        memset(om, 0, sizeof(*om));
        om->ProtocolID = im->ProtocolID; om->DataSize = 6;
        { uint8_t resp[6] = {0x83, 0xF1, 0x11, 0xC1, 0x8F, 0x3A}; memcpy(om->Data, resp, 6); }
        return 0;
    }
    if (id == 8) { have_rx = 0; return 0; }
    if (id == 7) { return 0; }
    return 0x0F;
}
long PassThruWriteMsgs(uint32_t ch, PASSTHRU_MSG *msg, uint32_t *count, uint32_t timeout) {
    (void)ch; (void)timeout; (void)count;
    uint8_t *d = msg->Data; uint32_t n = msg->DataSize;
    if (n < 4) return 0x0A;
    uint8_t sid = d[3];
    uint8_t payload[300]; uint32_t plen = 0;
    if (sid == 0x3E) { payload[0] = 0x7E; plen = 1; }
    else if (sid == 0x1A && n >= 5) {
        uint8_t ident = d[4];
        if (ident == 0x80) { payload[0]=0x5A; payload[1]=0x80; memcpy(payload+2,"DELCO",5); plen=7; }
        else if (ident == 0x90) { payload[0]=0x5A; payload[1]=0x90; memcpy(payload+2,"W0L0TEST000000001",17); plen=19; }
        else { payload[0]=0x7F; payload[1]=0x1A; payload[2]=0x12; plen=3; }
    } else { payload[0]=0x7F; payload[1]=sid; payload[2]=0x11; plen=3; }
    rx_len = 0;
    if (plen <= 63) { rx_data[0] = 0x80 | plen; rx_data[1] = d[2]; rx_data[2] = d[1]; memcpy(rx_data+3, payload, plen); rx_len = 3 + plen; }
    else { rx_data[0] = 0x80; rx_data[1] = d[2]; rx_data[2] = d[1]; rx_data[3] = plen; memcpy(rx_data+4, payload, plen); rx_len = 4 + plen; }
    have_rx = 1; return 0;
}
long PassThruReadMsgs(uint32_t ch, PASSTHRU_MSG *msgs, uint32_t *count, uint32_t timeout) {
    (void)ch; (void)timeout;
    if (!have_rx) { *count = 0; return 0x10; }
    memset(&msgs[0], 0, sizeof(PASSTHRU_MSG));
    msgs[0].ProtocolID = 4; msgs[0].Timestamp = 123456789; msgs[0].DataSize = rx_len;
    memcpy(msgs[0].Data, rx_data, rx_len); *count = 1; have_rx = 0; return 0;
}
"""


@unittest.skipIf(sys.platform == "win32", "stub test builds a POSIX shared library")
class J2534StubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
        if not cc:
            raise unittest.SkipTest("C compiler not found")
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        src = d / "stub.c"
        src.write_text(STUB_C)
        lib = d / ("stub.dylib" if sys.platform == "darwin" else "stub.so")
        subprocess.run([cc, "-shared", "-fPIC", "-O2", str(src), "-o", str(lib)], check=True)
        cls.lib_path = str(lib)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_struct_layout_uses_32bit_ulongs(self):
        # 6 * 4-byte fields + 4128 bytes of data.
        self.assertEqual(ctypes.sizeof(PASSTHRU_MSG), 6 * 4 + 4128)

    def test_full_kwp_flow_over_j2534_stub(self):
        dev = J2534DllDevice(self.lib_path)
        try:
            self.assertIn("J2534 DLL", dev.summary())
            self.assertIn("FW 1.5.1-stub", dev.summary())
            self.assertEqual(dev.battery_mv(), 13800)
            ch = dev.connect(c.PROTO_ISO14230, c.ISO9141_K_LINE_ONLY, 10_400)
            self.assertEqual(ch, 7)
            self.assertEqual(dev._protocol(ch), c.PROTO_ISO14230)
            dev.set_config(ch, [(c.CFG_P1_MAX, 40)])
            self.assertEqual(dev.get_config(ch, c.CFG_P1_MAX), 40)
            # The stub rejects a 4-byte mask, so pass_all must retry with 1 byte.
            self.assertEqual(dev.pass_all(ch), 42)
            client = KwpClient(dev, ch)
            start = client.start_communication("fast")
            self.assertEqual(start, bytes([0xC1, 0x8F, 0x3A]))
            self.assertEqual(client.read_identification(0x80), b"DELCO")
            self.assertEqual(client.read_identification(0x90), b"W0L0TEST000000001")
            self.assertEqual(client.tester_present(), b"\x7E")
            with self.assertRaises(NegativeResponseError) as cm:
                client.read_identification(0x81)
            self.assertEqual(cm.exception.nrc, 0x12)
            self.assertEqual(dev.read(ch, 1, 10), [])
        finally:
            dev.close()


if __name__ == "__main__":
    unittest.main()
