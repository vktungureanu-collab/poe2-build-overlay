"""Entry point for PoE2 Build Overlay."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


MUTEX_NAME = "Local\\PoE2BuildOverlay_single_instance"
ERROR_ALREADY_EXISTS = 183
_MUTEXES = []            # handles stay open until the process exits


def already_running(name=MUTEX_NAME):
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    handle = k32.CreateMutexW(None, False, name)
    err = ctypes.get_last_error()
    if not handle:
        return False                       # can't tell: let this instance run
    _MUTEXES.append(handle)
    return err == ERROR_ALREADY_EXISTS


def main():
    args = sys.argv[1:]
    if args[:1] == ["--test"]:
        from cli import cli_test
        cli_test(*args[1:])
        return
    if already_running():
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, "PoE2 Build Overlay is already running.\nPress F6 to show it.",
                "PoE2 Build Overlay", 0x40)
        except Exception:
            pass
        return
    from ui import Overlay
    app = Overlay()
    for a in args:                      # "app.exe <mobalytics link>" imports it on start
        if a.startswith("http"):
            app.root.after(1500, lambda u=a: app.add_from_link(u))
    app.run()


if __name__ == "__main__":
    main()
