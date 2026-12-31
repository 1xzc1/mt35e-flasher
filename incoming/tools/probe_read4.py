import os, sys, time
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, r"C:\mt35e-flasher")
from mt35e_flasher.session import open_native
from mt35e_flasher.transport import discover_ports
from mt35e_flasher.mt35e import mt35e_unlock, format_hex
from mt35e_flasher.kwp import NegativeResponseError

PORT = sys.argv[1] if len(sys.argv) > 1 else "auto"
if PORT.lower() in ("auto", ""):
    try:
        _ports = discover_ports()
        _cs = [p.device for p in _ports if p.is_chipsoft] or [p.device for p in _ports]
        PORT = _cs[0] if _cs else "COM3"
    except Exception:
        PORT = "COM3"
print("Using port:", PORT, flush=True)
BASE = 0xA08000
STOCK = r"C:\mt35e-flasher\incoming\dumps\MT35E_2.1_stock_2026-12-31.bin"
stock = open(STOCK, "rb").read() if os.path.exists(STOCK) else None

s = open_native(PORT, request_timeout_ms=2500)
client = s.client
client.long_format = True

def safe(label, req, timeout_ms=3000, long=True):
    old = client.long_format
    client.long_format = long
    try:
        r = client.request(req, timeout_ms=timeout_ms)
        show = format_hex(r[:48]) + (" ..." if len(r) > 48 else "")
        print(f"{label}: TX {format_hex(req)} -> RX len={len(r)} {show}", flush=True)
        return r
    except NegativeResponseError as e:
        print(f"{label}: TX {format_hex(req)} -> NRC 0x{e.nrc:02X} ({e})", flush=True)
    except Exception as e:
        print(f"{label}: TX {format_hex(req)} -> ERR {type(e).__name__}: {e}", flush=True)
    finally:
        client.long_format = old
    return None

found = False

def test_bare23(tag, addr, size, timeout_ms=3000):
    global found
    req = bytes([0x23]) + int(addr).to_bytes(3, "big") + bytes([size & 0xFF])
    r = safe(f"{tag} bare23 {addr:#08x} size={size:#04x}", req, timeout_ms=timeout_ms)
    if r is not None and len(r) >= 1 and r[0] == 0x63:
        payload = r[1:]
        print(f"  >>> POSITIVE 0x63! data len={len(payload)}: {format_hex(payload[:48])}", flush=True)
        if stock is not None:
            off = addr - BASE
            if 0 <= off < len(stock) - len(payload):
                exp = stock[off:off + len(payload)]
                print("  MATCH stock:", payload == exp, "| expected:", format_hex(exp[:48]), flush=True)
        found = True
        return r
    return None

try:
    print("Adapter:", s.device.summary(), flush=True)
    mt35e_unlock(client, reset=False, step=lambda m: print("[OK]", m, flush=True))
    client.long_format = True

    test_bare23("A (after unlock)", BASE, 0x10)

    print("--- 31 FD + timing 83 00/03, then bare 0x23 again ---", flush=True)
    safe("31 FD", b"\x31\xFD", timeout_ms=5000)
    safe("83 00", b"\x83\x00", timeout_ms=3000)
    safe("83 03", b"\x83\x03\x00\xFE\x01\xFE\x00", timeout_ms=3000)
    test_bare23("B (after 31FD+83)", BASE, 0x10)

    if not found:
        # maybe timing block must precede 31 FD; try bare 23 at a few other plausible windows anyway
        test_bare23("C low addr 0x000000", 0x000000, 0x10)
        test_bare23("D 0xA00000", 0xA00000, 0x10)

    if found:
        print("--- extended read tests ---", flush=True)
        for addr, size in ((BASE, 0x40), (BASE, 0xFA), (0xA09000, 0xFA), (0xA10000, 0xFA), (0xA7FF00, 0xFA)):
            test_bare23(f"ext {addr:#08x}/{size:#x}", addr, size)

except Exception as e:
    print("OUTER ERR", type(e).__name__, str(e), flush=True)
finally:
    try:
        client.long_format = True
        r = safe("RESET 11 01", b"\x11\x01", timeout_ms=2500)
        if r is None:
            try:
                client.start_communication("fast", timeout_ms=6000)
                print("fast init retry OK", flush=True)
                safe("RESET2 11 01", b"\x11\x01", timeout_ms=2500)
            except Exception as e:
                print("RESET2 ERR", type(e).__name__, str(e), flush=True)
    finally:
        try:
            s.close()
        except Exception:
            pass
print("DONE", flush=True)
