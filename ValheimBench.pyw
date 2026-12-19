#!/usr/bin/env python3
"""ValheimBench launcher - run with pythonw (no console window)."""

import sys
import time
import traceback
from pathlib import Path

BASE = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def _log_crash(text: str) -> None:
    try:
        data = BASE / "data"
        data.mkdir(parents=True, exist_ok=True)
        with open(data / "crash.log", "a", encoding="utf-8") as f:
            f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n{text}\n")
    except OSError:
        pass


def main() -> int:
    try:
        from vb.ui import main as ui_main
        ui_main()
    except Exception:
        text = traceback.format_exc()
        _log_crash(text)
        try:
            import tkinter.messagebox as mb
            mb.showerror("ValheimBench failed to start", text[-1500:])
        except Exception:
            print(text, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
