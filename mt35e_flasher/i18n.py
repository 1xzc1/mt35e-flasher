"""Runtime localization: Russian source strings -> English catalog.

The Russian text in the source code is the source language.  ``tr()`` returns
it unchanged in Russian mode and looks it up in the English catalog (or a
f-string template pattern) in English mode.  The catalog lives in
:mod:`mt35e_flasher.i18n_en` and is generated/maintained separately so the
code stays readable.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

SUPPORTED_LANGUAGES = ("ru", "en")
LANGUAGE_NAMES = {"ru": "Русский", "en": "English"}

_LANGUAGE = "ru"
_EXACT: dict[str, str] | None = None
_TEMPLATES_RAW: dict[str, str] = {}
_TEMPLATES: list[tuple[re.Pattern[str], str]] = []
_CACHE: dict[str, str] = {}
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")


class LanguageError(ValueError):
    pass


def normalize_language(value: str | None) -> str | None:
    if value is None:
        return None
    low = value.strip().lower()
    if low in ("ru", "russian", "рус", "русский"):
        return "ru"
    if low in ("en", "english", "англ", "английский"):
        return "en"
    return None


def get_language() -> str:
    return _LANGUAGE


def set_language(language: str, *, save: bool = False, data_root: Path | None = None) -> str:
    """Switch the active language (``ru`` or ``en``).

    With ``save=True`` the choice is persisted to ``<data_root>/settings.json``.
    """
    global _LANGUAGE
    norm = normalize_language(language)
    if norm is None:
        raise LanguageError(f"unsupported language: {language!r}")
    _LANGUAGE = norm
    _CACHE.clear()
    if save:
        save_language(norm, data_root=data_root)
    return norm


def _settings_path(data_root: Path | None = None) -> Path:
    if data_root is None:
        from .app_paths import resolve_data_root

        data_root = resolve_data_root()
    return Path(data_root) / "settings.json"


def read_saved_language(data_root: Path | None = None) -> str | None:
    try:
        path = _settings_path(data_root)
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return normalize_language(str(data.get("language", "")))
    except Exception:  # noqa: BLE001
        return None
    return None


def save_language(language: str, *, data_root: Path | None = None) -> None:
    norm = normalize_language(language)
    if norm is None:
        raise LanguageError(f"unsupported language: {language!r}")
    try:
        path = _settings_path(data_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        data: dict = {}
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                data = existing
        except Exception:  # noqa: BLE001
            data = {}
        data["language"] = norm
        tmp = path.with_name(path.name + ".part")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        # A read-only installation must not crash the UI when saving prefs.
        pass


def resolve_initial_language(data_root: Path | None = None) -> str:
    """Language for application start: ``MT35E_LANG`` env -> settings -> ru."""
    env = normalize_language(os.environ.get("MT35E_LANG") or os.environ.get("MT35E_LANGUAGE"))
    if env is not None:
        return env
    saved = read_saved_language(data_root)
    if saved is not None:
        return saved
    return "ru"


def _load_catalog() -> None:
    global _EXACT, _TEMPLATES_RAW, _TEMPLATES
    if _EXACT is not None:
        return
    try:
        from . import i18n_en

        _EXACT = dict(i18n_en.EXACT)
        _TEMPLATES_RAW = dict(i18n_en.TEMPLATES)
    except Exception:  # noqa: BLE001
        _EXACT = {}
        _TEMPLATES_RAW = {}
    compiled: list[tuple[re.Pattern[str], str]] = []
    for ru, en in _TEMPLATES_RAW.items():
        parts = re.split(r"(\{\d+\})", ru)
        pattern = ""
        for part in parts:
            m = re.fullmatch(r"\{(\d+)\}", part)
            if m:
                pattern += f"(?P<g{m.group(1)}>.*?)"
            else:
                pattern += re.escape(part)
        try:
            rx = re.compile("^" + pattern + "$", re.S)
        except re.error:
            continue
        compiled.append((rx, en))
    # More specific (longer static text) templates win over generic ones.
    compiled.sort(key=lambda item: -len(item[0].pattern))
    _TEMPLATES = compiled


def _render_template(template: str, match: re.Match[str]) -> str:
    groups = match.groupdict()

    def repl(m: re.Match[str]) -> str:
        value = groups.get("g" + m.group(1))
        return value if value is not None else m.group(0)

    return _PLACEHOLDER_RE.sub(repl, template)


def tr(text: str) -> str:
    """Translate a Russian source string when the active language is English.

    Exact catalog matches are tried first; then f-string templates with ``{0}``,
    ``{1}`` ... placeholders are matched against the already formatted string.
    Unknown strings are returned unchanged (safe fallback to Russian).
    """
    if _LANGUAGE != "en" or not isinstance(text, str) or not text:
        return text
    cached = _CACHE.get(text)
    if cached is not None:
        return cached
    _load_catalog()
    assert _EXACT is not None
    result = _EXACT.get(text)
    if result is None:
        if not _CYRILLIC_RE.search(text):
            result = text
        else:
            result = text
            for rx, en in _TEMPLATES:
                m = rx.match(text)
                if m is not None:
                    result = _render_template(en, m)
                    break
    if len(_CACHE) < 20000:
        _CACHE[text] = result
    return result


def has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(text))


def catalog_sizes() -> tuple[int, int]:
    _load_catalog()
    return len(_EXACT or {}), len(_TEMPLATES_RAW)


def reset_cache() -> None:
    """Testing helper: clear the runtime translation cache."""
    _CACHE.clear()
