"""Helpers for KWP2000 messages carried over K-line (ISO 14230) via J2534."""

from __future__ import annotations


def encode_kline(
    payload: bytes, target: int = 0x11, source: int = 0xF1, *, force_long: bool = False
) -> bytes:
    """Return J2534 K-line message data: ``[fmt, target, source, payload]``.

    Messages up to 63 payload bytes use a one-byte format with embedded
    length; longer messages use format 0x80 followed by a separate length
    byte after the source address (ISO 14230-2).  The checksum is appended by
    the adapter firmware and is not part of the J2534 message.

    ``force_long=True`` always uses the 0x80 + separate-length format.  The GM
    SPS/Tech2 tester uses that format for every request after StartCommunication
    (MT35E programming sequence), so the programming code enables it.
    """
    n = len(payload)
    if n > 255:
        raise ValueError("KWP2000 payload is longer than 255 bytes")
    if n <= 63 and not force_long:
        return bytes([0x80 | n, target & 0xFF, source & 0xFF]) + payload
    return bytes([0x80, target & 0xFF, source & 0xFF, n]) + payload


def decode_kline(data: bytes) -> tuple[int, int, int, bytes] | None:
    """Parse J2534 K-line message data.

    Returns ``(fmt, target, source, payload)`` or ``None`` when malformed.
    """
    if len(data) < 4:
        return None
    fmt, target, source = data[0], data[1], data[2]
    if not (fmt & 0x80):
        return None
    length = fmt & 0x3F
    if length == 0:
        if len(data) < 5:
            return None
        length = data[3]
        payload = data[4 : 4 + length]
    else:
        payload = data[3 : 3 + length]
    if len(payload) != length:
        return None
    return fmt, target, source, bytes(payload)


def parse_mem_request(rest: bytes) -> tuple[int, int]:
    """Parse ``ALFID address size`` (big-endian); returns (address, size).

    ALFID: high nibble = number of bytes of memorySize, low nibble = number
    of bytes of memoryAddress (same as UDS).
    """
    if len(rest) < 1:
        raise ValueError("missing ALFID")
    alfid = rest[0]
    addr_len = alfid & 0x0F
    size_len = (alfid >> 4) & 0x0F
    if not (1 <= addr_len <= 4 and 1 <= size_len <= 4):
        raise ValueError("bad ALFID")
    if len(rest) < 1 + addr_len + size_len:
        raise ValueError("short memory request")
    at = 1
    addr = int.from_bytes(rest[at : at + addr_len], "big")
    at += addr_len
    size = int.from_bytes(rest[at : at + size_len], "big")
    return addr, size


def parse_alfid_data(rest: bytes) -> tuple[int, bytes]:
    """Parse ``ALFID address data...``; returns (address, data)."""
    if len(rest) < 1:
        raise ValueError("missing ALFID")
    alfid = rest[0]
    addr_len = alfid & 0x0F
    if not (1 <= addr_len <= 4) or len(rest) < 1 + addr_len:
        raise ValueError("bad ALFID")
    addr = int.from_bytes(rest[1 : 1 + addr_len], "big")
    return addr, rest[1 + addr_len :]
