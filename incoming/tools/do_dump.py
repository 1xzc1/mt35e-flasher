import hashlib, json, os, sys, time, zlib
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, r"C:\mt35e-flasher")
from mt35e_flasher.session import open_native
from mt35e_flasher.mt35e import mt35e_security_key, mt35e_image_checksum, format_hex
from mt35e_flasher.firmware import format_size

PORT = "COM3"
BASE = 0xA08000
SIZE = 491520
BLOCK = 250
WORK = r"C:\mt35e_work"
PART = os.path.join(WORK, "dump_mt35e_obd_2026-12-31.part")
OUT = os.path.join(WORK, "dump_mt35e_obd_2026-12-31.bin")
REPORT = os.path.join(WORK, "dump_mt35e_obd_2026-12-31.txt")
LOG = os.path.join(WORK, "dump_mt35e_obd_2026-12-31.log")
STATUS = os.path.join(WORK, "dump_mt35e_obd_status.json")
STOCK = r"C:\mt35e-flasher\incoming\dumps\MT35E_2.1_stock_2026-12-31.bin"

def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def write_status(state, offset, blocks, started, reconnects, extra=""):
    elapsed = time.monotonic() - started if started else 0.0
    spb = elapsed / blocks if blocks and elapsed else 0.0
    eta = spb * (SIZE / BLOCK - blocks) if spb else 0.0
    st = {
        "state": state, "offset": offset, "size": SIZE, "blocks": blocks,
        "total_blocks": (SIZE + BLOCK - 1) // BLOCK, "elapsed_s": round(elapsed, 1),
        "s_per_block": round(spb, 3), "eta_s": round(eta, 1),
        "reconnects": reconnects, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": extra,
    }
    tmp = STATUS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, STATUS)

def connect_auth():
    s = open_native(PORT, request_timeout_ms=6000)
    c = s.client
    c.long_format = True
    r = c.request(b"\x10\x85", timeout_ms=6000)
    if len(r) < 2 or r[0] != 0x50 or r[1] != 0x85:
        raise RuntimeError("10 85 -> " + format_hex(r))
    r = c.request(b"\x27\x01", timeout_ms=6000)
    if len(r) != 4 or r[0] != 0x67 or r[1] != 0x01:
        raise RuntimeError("27 01 -> " + format_hex(r))
    seed = int.from_bytes(r[2:4], "big")
    key = mt35e_security_key(seed)
    r = c.request(b"\x27\x02" + key, timeout_ms=6000)
    if len(r) < 2 or r[0] != 0x67 or r[1] != 0x02:
        raise RuntimeError("27 02 -> " + format_hex(r))
    return s, c

def main():
    open(LOG, "w", encoding="utf-8").close()
    log("START dump MT35E 2.1: base=0xA08000 size=491520 block=250 (read-only)")
    started = time.monotonic()
    data = bytearray()
    # fresh run: remove old part/out/report
    for p in (PART, OUT, REPORT):
        try: os.remove(p)
        except FileNotFoundError: pass
    write_status("connecting", 0, 0, started, 0)
    s = None; c = None; reconnects = 0
    while True:
        try:
            s, c = connect_auth()
            log("connected + unlocked (10 85, 27 01/02)")
            break
        except Exception as e:
            log(f"connect/auth failed: {type(e).__name__}: {e}; retry in 3s")
            try:
                if s is not None: s.close()
            except Exception: pass
            s = None
            time.sleep(3)
    offset = 0
    blocks = 0
    read_errors = 0
    try:
        while offset < SIZE:
            chunk_len = min(BLOCK, SIZE - offset)
            addr = BASE + offset
            req = bytes([0x23]) + addr.to_bytes(3, "big") + bytes([chunk_len])
            payload = None
            last_err = None
            for attempt in range(1, 7):
                try:
                    r = c.request(req, timeout_ms=6000)
                    if not r or r[0] != 0x63:
                        raise RuntimeError("bad response " + (format_hex(r[:16]) if r else "empty"))
                    p = r[1:]
                    if len(p) != chunk_len:
                        raise RuntimeError(f"length {len(p)} != {chunk_len}")
                    payload = p
                    break
                except Exception as e:
                    last_err = e
                    log(f"block {blocks+1} addr={addr:#08x} attempt {attempt} failed: {type(e).__name__}: {e}")
                    time.sleep(0.15)
            if payload is None:
                read_errors += 1
                log(f"block {blocks+1} FAILED after retries; reconnect #{read_errors}")
                write_status("recovering", offset, blocks, started, reconnects, f"err={last_err}")
                try:
                    if s is not None: s.close()
                except Exception: pass
                s = None; c = None
                ok = False
                for k in range(15):
                    try:
                        s, c = connect_auth()
                        reconnects += 1
                        ok = True
                        log(f"reconnected + re-authed; resume at offset {offset} ({blocks} blocks ok)")
                        break
                    except Exception as e:
                        log(f"recover connect attempt {k+1}/15 failed: {type(e).__name__}: {e}")
                        try:
                            if s is not None: s.close()
                        except Exception: pass
                        s = None
                        time.sleep(3)
                if not ok:
                    raise RuntimeError(f"cannot recover at offset {offset}: {last_err}")
                continue
            data.extend(payload)
            offset += chunk_len
            blocks += 1
            if blocks % 20 == 0 or offset >= SIZE:
                with open(PART, "wb") as f:
                    f.write(data)
                write_status("running", offset, blocks, started, reconnects)
                if blocks % 100 == 0 or offset >= SIZE:
                    elapsed = time.monotonic() - started
                    log(f"progress: {offset}/{SIZE} bytes, blocks {blocks}/{((SIZE+BLOCK-1)//BLOCK)}, elapsed {elapsed:.0f}s, {elapsed/blocks:.3f}s/block, reconnects={reconnects}")
    except Exception as e:
        log(f"FATAL: {type(e).__name__}: {e}")
        write_status("failed", offset, blocks, started, reconnects, str(e))
        try:
            if s is not None: s.close()
        except Exception: pass
        return 1
    # reset ECU
    try:
        c.long_format = True
        r = c.request(b"\x11\x01", timeout_ms=3000)
        log("RESET 11 01 -> " + format_hex(r))
    except Exception as e:
        log(f"RESET ERR {type(e).__name__}: {e}")
    try: s.close()
    except Exception: pass
    assert len(data) == SIZE
    tmp = OUT + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, OUT)
    try: os.remove(PART)
    except FileNotFoundError: pass
    elapsed = time.monotonic() - started
    sha = hashlib.sha256(data).hexdigest()
    md5 = hashlib.md5(data).hexdigest()
    crc = zlib.crc32(data) & 0xFFFFFFFF
    s16 = mt35e_image_checksum(bytes(data))
    log(f"[OK] SAVED {OUT} ({len(data)} bytes) in {elapsed:.1f}s; sha256={sha}; md5={md5}; crc32={crc:08X}; sum16={s16:04X}; reconnects={reconnects}")
    report = [
        f"file: {OUT}", f"size: {len(data)}", f"base: {BASE:#08x}", f"blocks: {blocks}",
        f"elapsed_s: {elapsed:.1f}", f"reconnects: {reconnects}",
        f"sha256: {sha}", f"md5: {md5}", f"crc32: {crc:08X}", f"sum16: {s16:04X}",
    ]
    if os.path.exists(STOCK):
        ref = open(STOCK, "rb").read()
        if len(ref) == len(data):
            diffs = 0; first = None
            for i, (a, b) in enumerate(zip(data, ref)):
                if a != b:
                    diffs += 1
                    if first is None: first = i
            report.append(f"compare_stock: {'IDENTICAL' if diffs == 0 else f'{diffs} bytes differ, first at {first:#x}'}")
        else:
            report.append(f"compare_stock: size mismatch (ref {len(ref)})")
    report.append(f"state: done")
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    log("[OK] REPORT: " + " | ".join(report[-2:]))
    write_status("done", offset, blocks, started, reconnects, sha)
    log("DONE")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
