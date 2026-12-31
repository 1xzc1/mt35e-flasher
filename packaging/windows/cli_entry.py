"""Entry point for the standalone Windows CLI build (PyInstaller)."""

from __future__ import annotations

from mt35e_flasher.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
