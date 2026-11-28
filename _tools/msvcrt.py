"""msvcrt shim: Linux/Termux implementation, or forward to the real
Windows module when running on Windows (so the same file ships in both).

On Windows the standard library's msvcrt is a compiled extension
(DLLs/msvcrt*.pyd). Because _tools/ is on sys.path when running
_tools/tui_live.py, this file would otherwise shadow it - so on Windows
we locate the real extension and re-export everything from it.
"""
import sys, os

if os.name == "nt":
    import importlib.util
    import glob

    _real_path = None
    for _prefix in filter(None, (getattr(sys, "base_prefix", None), sys.prefix)):
        for _sub in ("DLLs", "lib", ""):
            _hits = glob.glob(os.path.join(_prefix, _sub, "msvcrt*.pyd"))
            if _hits:
                _real_path = _hits[0]
                break
        if _real_path:
            break

    if _real_path is None:
        raise ImportError("msvcrt shim: cannot find the real msvcrt*.pyd on Windows")

    _spec = importlib.util.spec_from_file_location("_real_msvcrt", _real_path)
    _real = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_real)

    # Re-export every public name so `from msvcrt import getwch` works.
    for _n in dir(_real):
        if not _n.startswith("__"):
            globals()[_n] = getattr(_real, _n)

    # Also register the real module under its proper name so any *later*
    # `import msvcrt` (in other modules) gets the genuine article.
    sys.modules["msvcrt"] = _real

else:
    # ------------------------------------------------------------------
    # Linux / Termux implementation
    # ------------------------------------------------------------------
    import select, termios, tty, atexit

    _fd = sys.stdin.fileno()
    _orig = None
    _pending = []

    def _enable_raw():
        global _orig
        if _orig is None and sys.stdin.isatty():
            _orig = termios.tcgetattr(_fd)
            tty.setraw(_fd)
            atexit.register(_restore)

    def _restore():
        if _orig is not None:
            try:
                termios.tcsetattr(_fd, termios.TCSADRAIN, _orig)
            except Exception:
                pass

    def kbhit():
        if _pending:
            return True
        if not sys.stdin.isatty():
            return False
        r, _, _ = select.select([sys.stdin], [], [], 0)
        return bool(r)

    def getwch():
        _enable_raw()
        if _pending:
            return _pending.pop(0)
        b = os.read(_fd, 1)
        if not b:
            return ""
        if b == b"\x1b":
            r, _, _ = select.select([sys.stdin], [], [], 0.05)
            if not r:
                return "\x1b"
            b2 = os.read(_fd, 1)
            if b2 in (b"[", b"O"):
                r2, _, _ = select.select([sys.stdin], [], [], 0.05)
                if not r2:
                    return "\x00"
                b3 = os.read(_fd, 1)
                m = {b"A": "H", b"B": "P", b"C": "M", b"D": "K",
                     b"H": "G", b"F": "O"}
                if b3 in m:
                    return "\x00" + m[b3]
                for x in b3:
                    _pending.append(chr(x))
                return "\x00"
            else:
                _pending.append(b2.decode("utf-8", "replace"))
                return "\x1b"
        data = b
        while True:
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError:
                r, _, _ = select.select([sys.stdin], [], [], 0.05)
                if not r:
                    return data.decode("utf-8", "replace")
                data += os.read(_fd, 1)