"""Software-ID compatibility check: image identity tokens vs ECU ``1A 80``.

The stock ``x0900001`` image keeps a small catalog at the end of the image
(file offset ``0x77FC0``) with 8-byte descriptors:
``ptr:u32 LE | length:u8 | type:u8 | pad:u16``.  Type ``6`` entries are ASCII
tokens pointing into the image (TriCore addresses ``0xA0008000 + file_offset``):
engine code (``Z16XEP``), software family (``D06001``), part number
(``12249823 JY``) and calibration code (``FHWC``) — this set is an example for
the ``x0900001`` image; other MT35E 2.1 revisions may carry different tokens,
which are always parsed from the image catalog rather than hard-coded here.

The real MT35E ``1A 80`` record (after SPS) contains the same tokens, so they
can be compared before allowing a write.  This does not identify the gearbox
(manual vs Easytronic) — there is no confirmed transmission flag in the
engine ECU identification.
"""

from __future__ import annotations
from .i18n import tr

import re
import struct
from dataclasses import dataclass

IMAGE_CATALOG_OFFSET = 0x77FC0
IMAGE_CATALOG_ENTRIES = 8
IMAGE_DESCRIPTOR_SIZE = 8
IMAGE_TC_BASE = 0xA0008000
IMAGE_TOKEN_TYPE = 6
# Identity tokens of the one calibration revision confirmed on a real ECU
# (x0900001: Z16XEP / D06001 / 12249823 JY / FHWC).  Patch offsets in
# editor.py and the calibration-checksum field are confirmed only for this
# image; other MT35E 2.1 revisions require explicit user confirmation.
CONFIRMED_X0900001_TOKENS: tuple[str, ...] = ("Z16XEP", "D06001", "12249823 JY", "FHWC")


@dataclass(frozen=True)
class ImageToken:
    """One ASCII identity token from the image catalog."""

    kind: str
    value: str

    def label(self) -> str:
        names = {
            "engine": tr("двигатель"),
            "software": tr("ПО"),
            "part": tr("номер"),
            "calibration": tr("калибровка"),
            "other": tr("токен"),
        }
        return names.get(self.kind, self.kind)


@dataclass(frozen=True)
class ImageIdentity:
    """Identity tokens parsed from a 480 KiB MT35E 2.1 image."""

    tokens: tuple[ImageToken, ...] = ()

    @property
    def values(self) -> tuple[str, ...]:
        return tuple(t.value for t in self.tokens)

    def token(self, kind: str) -> str | None:
        for t in self.tokens:
            if t.kind == kind:
                return t.value
        return None


@dataclass(frozen=True)
class SoftwareCompat:
    """Result of comparing image tokens against the ECU ``1A 80`` record."""

    ok: bool
    unknown: bool
    tokens: tuple[ImageToken, ...]
    matched: tuple[ImageToken, ...]
    missing: tuple[ImageToken, ...]

    def lines(self) -> list[str]:
        if self.unknown:
            return [
                tr("? Совместимость ПО: в образе не найдены токены идентификации "
                "(каталог 0x77FC0) — проверить нельзя")
            ]
        if self.ok:
            values = ", ".join(t.value for t in self.tokens)
            return [
                tr("✓ Совместимость ПО (1A 80 ↔ образ): все токены образа найдены в ЭБУ "
                f"({values})")
            ]
        missing = ", ".join(t.value for t in self.missing)
        found = ", ".join(t.value for t in self.matched) or "—"
        return [
            tr("✗ Совместимость ПО (1A 80 ↔ образ): в ответе ЭБУ не найдены токены образа: "
            f"{missing} (найдено: {found}) — образ от другой версии/ЭБУ?")
        ]

    @property
    def summary(self) -> str:
        if self.unknown:
            return tr("совместимость ПО не проверить (нет токенов в образе)")
        if self.ok:
            return tr("токены ПО совпадают: ") + ", ".join(self.values)
        return tr("не совпадают токены: ") + ", ".join(t.value for t in self.missing)

    @property
    def values(self) -> tuple[str, ...]:
        return tuple(t.value for t in self.tokens)


def _classify_token(text: str) -> str:
    up = text.upper()
    if re.fullmatch(r"[A-Z]\d{2}[A-Z]{3}", up):
        return "engine"
    if re.fullmatch(r"[A-Z]\d{5}", up):
        return "software"
    if re.match(r"^\d{6,10}\s+[A-Z]{2}$", up):
        return "part"
    if re.fullmatch(r"[A-Z]{4}", up):
        return "calibration"
    return "other"


def parse_image_identity(data: bytes) -> ImageIdentity:
    """Parse ASCII identity tokens from the image catalog at ``0x77FC0``."""
    raw = bytes(data)
    tokens: list[ImageToken] = []
    seen: set[str] = set()
    for index in range(IMAGE_CATALOG_ENTRIES):
        off = IMAGE_CATALOG_OFFSET + index * IMAGE_DESCRIPTOR_SIZE
        if off + IMAGE_DESCRIPTOR_SIZE > len(raw):
            break
        ptr, length, typ, _pad = struct.unpack_from("<IBBH", raw, off)
        if ptr == 0xFFFFFFFF:
            break
        if typ != IMAGE_TOKEN_TYPE or not (1 <= length <= 64):
            continue
        if IMAGE_TC_BASE <= ptr < IMAGE_TC_BASE + len(raw):
            file_off = ptr - IMAGE_TC_BASE
        elif ptr < len(raw):
            file_off = ptr
        else:
            continue
        chunk = raw[file_off : file_off + length]
        if len(chunk) != length or not all(0x20 <= b <= 0x7E for b in chunk):
            continue
        text = chunk.decode("ascii").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        tokens.append(ImageToken(_classify_token(text), text))
    return ImageIdentity(tokens=tuple(tokens))


def _ascii_blob(data: bytes) -> str:
    """Keep printable ASCII, replace non-printable bytes with a space."""
    return "".join(chr(b) if 0x20 <= b <= 0x7E else " " for b in data).upper()


def check_software_compat(image: bytes, ident_80: bytes) -> SoftwareCompat:
    """Compare image identity tokens with the raw ECU ``1A 80`` response."""
    identity = parse_image_identity(image)
    if not identity.tokens:
        return SoftwareCompat(
            ok=False, unknown=True, tokens=(), matched=(), missing=()
        )
    blob = _ascii_blob(ident_80)
    matched: list[ImageToken] = []
    missing: list[ImageToken] = []
    for token in identity.tokens:
        if token.value.upper() in blob:
            matched.append(token)
        else:
            missing.append(token)
    return SoftwareCompat(
        ok=not missing,
        unknown=False,
        tokens=identity.tokens,
        matched=tuple(matched),
        missing=tuple(missing),
    )


def is_confirmed_x0900001(image: bytes) -> bool:
    """Return True only for the confirmed x0900001 calibration identity.

    The catalogue tokens are read from the image itself; this is a safety
    guard for revision-specific patch offsets and checksum fields, not proof
    of bitwise equality.
    """
    values = {t.value.upper() for t in parse_image_identity(image).tokens}
    return all(tok.upper() in values for tok in CONFIRMED_X0900001_TOKENS)
