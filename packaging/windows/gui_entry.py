"""Entry point for the standalone Windows GUI build (PyInstaller).

Usage: MT35E-Flasher.exe [--sim] [--port COM3] [--tab live]
"""

from __future__ import annotations

import sys


def main() -> int:
    from mt35e_flasher.gui import run_gui

    argv = list(sys.argv[1:])
    sim = "--sim" in argv
    port = None
    tab = None
    if "--port" in argv:
        i = argv.index("--port")
        if i + 1 < len(argv):
            port = argv[i + 1]
    if "--tab" in argv:
        i = argv.index("--tab")
        if i + 1 < len(argv):
            tab = argv[i + 1]
    lang = None
    if "--lang" in argv:
        i = argv.index("--lang")
        if i + 1 < len(argv):
            lang = argv[i + 1]
    for item in argv:
        if item.startswith("--lang="):
            lang = item.split("=", 1)[1]
    return run_gui(sim=sim, port=port, initial_tab=tab, language=lang)


if __name__ == "__main__":
    raise SystemExit(main())
