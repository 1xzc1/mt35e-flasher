"""Donation link/text shown in the GUI and documentation."""

from __future__ import annotations

import os
from typing import Mapping
from urllib.parse import urlparse

DONATION_TEXT = "Если вам понравилось — автору на кофе ☕"
DONATION_URL = "https://boosty.to/bugaevegor"
DONATION_PLATFORM = "Boosty"


def _valid_url(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = urlparse(text)
    except Exception:  # noqa: BLE001
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return text


def get_donation_url(env: Mapping[str, str] | None = None) -> str:
    """Return the donation URL (environment/local override → built-in Boosty page)."""
    env_map = os.environ if env is None else env
    override = _valid_url(env_map.get("MT35E_DONATION_URL"))
    if override:
        return override
    try:
        from .local_config import DONATION_URL as local_url  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        local_url = None
    local = _valid_url(local_url)
    if local:
        return local
    return DONATION_URL
