"""Native desktop window for Lodestar: the local server and the monitor loop run in this process, the UI opens in an
Edge WebView2 window (pywebview). `lodestar desktop` is what the Desktop shortcut runs. If the window cannot be
created, the UI opens in the default browser instead so the app is never dead on arrival.
"""
import os
import socket
import threading
import webbrowser
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"
APP_ID = "Lodestar.Desktop"      # explicit AppUserModelID so the taskbar shows our emblem, not python.exe's
QUIT = False  # set by quit() / relaunch(): the next close really closes (else close_to_taskbar minimizes)
STOP = threading.Event()  # set by quit(): ends the browser fallback, which has no window to close
MINIMIZES = os.name == "nt"  # elsewhere a vetoed close also blocks Cmd+Q and the session's end: the close button closes
_MUTEX = None  # this process's hold on "one desktop window per data folder" (already_open)
WAIT = 20  # seconds a second start waits for the first one's window (already_open)
_MIN_THREADS: list = []  # the minimize threads _on_closing starts (tests join the last one)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"  # per user: no admin rights, removed by toggling off


def _on_closing(window):
    """The main window's close button: with pref close_to_taskbar (on by default) it minimizes to the taskbar and the
    server, loop and alerts keep running; Quit Lodestar (Setup) or a Restart really closes it. False cancels the close.
    pywebview runs this on the UI thread, so the minimize goes to its own thread."""
    from . import settings

    if not MINIMIZES or QUIT or _session_ending() or not settings.pref("close_to_taskbar"):
        return None  # a sign-out / shutdown always closes: never block Windows from ending the session
    t = threading.Thread(target=window.minimize, daemon=True)
    _MIN_THREADS[:] = [t]
    t.start()
    return False


def _session_ending() -> bool:
    """Windows is signing out or shutting down (GetSystemMetrics SM_SHUTTINGDOWN). With _watch_session_end's
    SessionEnding hook, a close Windows sends at session end is never turned into a minimize."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))  # SM_SHUTTINGDOWN
    except Exception:
        return False


def _watch_session_end() -> None:
    """SessionEnding (pythonnet, which pywebview's WinForms backend already loads) marks the app as quitting, so the
    close Windows sends next goes through. ponytail: best effort; _session_ending() covers a missing pythonnet."""
    try:
        __import__("clr")  # pythonnet: makes the .NET namespaces importable
        from Microsoft.Win32 import SystemEvents

        def ending(sender, args):
            global QUIT
            QUIT = True
        SystemEvents.SessionEnding += ending
    except Exception:
        pass


def quit() -> None:  # noqa: A001 (the desktop app's own Quit, not the builtin)
    """Setup > Quit Lodestar: close the window for real (the process then ends like a closed window always did)."""
    global QUIT
    QUIT = True
    STOP.set()
    try:
        import webview

        for w in list(webview.windows):
            w.destroy()
    except Exception:
        pass


def announce(port: int) -> None:
    """The desktop app's server is up: who runs it and where, for a second start (already_open)."""
    import json
    import time

    from . import util
    from .config import HOME

    try:
        util.write_atomic(HOME / "procs" / "desktop.json", json.dumps({"pid": os.getpid(), "port": port, "since": time.time()}))
    except OSError:
        pass


def _running() -> dict | None:
    """What another, living process announced: {pid, port, since}."""
    import json

    from . import updater, util
    from .config import HOME

    try:
        d = json.loads(util.read_shared(HOME / "procs" / "desktop.json") or "{}")
        pid, since = int(d["pid"]), float(d["since"])
        int(d["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return d if pid != os.getpid() and updater._alive(pid, since) else None


def retire() -> None:
    """The desktop app is ending: nothing to bring forward any more."""
    import json

    from .config import HOME

    f = HOME / "procs" / "desktop.json"
    try:
        if json.loads(f.read_text(encoding="utf-8"))["pid"] == os.getpid():
            f.unlink()
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _answers(port: int) -> bool:
    import http.client
    import urllib.request

    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{port}/", timeout=2) as r:
            return r.status == 200
    except (OSError, ValueError, http.client.HTTPException):  # nothing, or another program, is on that port
        return False


def already_open() -> bool:
    """Another desktop app of this data folder runs: its window (or, in the browser fallback, its page) was brought
    forward, and this start should end (two would run two monitor loops; the close button only minimizes, so a second
    click on the shortcut is how it happens). A Windows named mutex per data folder, freed by Windows however the
    process ends. Nothing answers for WAIT seconds (hung): False, and this start goes on. Elsewhere: False."""
    global _MUTEX
    if os.name != "nt" or _MUTEX:
        return False
    import ctypes
    import hashlib
    import time

    from . import util
    from .config import HOME

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype, k32.CloseHandle.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    name = "Local\\Lodestar-" + hashlib.sha256(os.path.normcase(os.path.realpath(HOME)).encode()).hexdigest()[:16]

    def alone() -> bool:
        global _MUTEX
        ctypes.set_last_error(0)
        h = k32.CreateMutexW(None, 0, name)
        if h and ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: someone else's. Not kept while waiting, so
            k32.CloseHandle(h)  # two waiting starts never take each other for the running one
            return False
        _MUTEX = h
        return True
    until = time.monotonic() + (10 if os.environ.pop("LODESTAR_RESTART", "") else 0)  # a Restart: the old one is ending
    while not alone():
        if time.monotonic() >= until:
            break
        time.sleep(0.25)
    else:
        return False
    until = time.monotonic() + WAIT
    while time.monotonic() < until:
        if d := _running():
            if _raise_window(int(d["pid"])):
                return True
            # its server is up and there is no window: the browser fallback. It must answer: after Quit (or hung) the
            # socket still accepts for a while
            if time.time() - float(d["since"]) > 10 and _answers(int(d["port"])):
                webbrowser.open(f"http://127.0.0.1:{int(d['port'])}/")
                return True
        time.sleep(0.25)  # the first start may still be opening its window, or ending after Quit
        if alone():
            return False
    _MUTEX = k32.CreateMutexW(None, 0, name)  # this start goes on beside a hung one: the next must see it
    lock = HOME / ".deps.lock"
    return lock.is_file() and not util.lock_abandoned(lock)  # still installing its window package: it opens by itself


def _raise_window(pid: int) -> bool:
    """Bring that process's Lodestar window (WinForms, titled exactly 'Lodestar') forward; False when it has none."""
    import ctypes
    from ctypes import wintypes

    u32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        owner = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            title, cls = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
            u32.GetWindowTextW(hwnd, title, 64)
            u32.GetClassNameW(hwnd, cls, 64)
            if title.value == "Lodestar" and cls.value.startswith("WindowsForms10."):
                found.append(hwnd)
        return not found
    u32.EnumWindows(each, 0)
    for hwnd in found:
        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        u32.SetForegroundWindow(hwnd)
    return bool(found)


def autostart_command() -> str:
    """What Windows runs at sign-in: the console-less launcher with `desktop --minimized` (the window waits on the
    taskbar). The standalone exe runs itself; an install runs lodestarw.exe beside its python, else pythonw -m."""
    import sys

    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{exe}" desktop --minimized'
    if (w := exe.parent / "lodestarw.exe").is_file() or (w := exe.parent / "Scripts" / "lodestarw.exe").is_file():
        return f'"{w}" desktop --minimized'
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.is_file() else exe}" -m lodestar desktop --minimized'


def _own_home() -> bool:
    """The data folder is the default one (~/.lodestar, or ~/.jobbot): the startup entry runs `lodestar desktop`
    without LODESTAR_HOME, so only that home may write it (like vault.namespace keeps temp homes off the real keys)."""
    from .config import HOME

    here, *default = (os.path.normcase(os.path.realpath(p)) for p in (HOME, Path.home() / ".lodestar", Path.home() / ".jobbot"))
    return here in default


def set_autostart(on: bool) -> None:
    """Pref start_on_boot: add or remove the 'Lodestar' value under the per-user Run key. Raises SystemExit with the
    reason when Windows refuses (settings.set_pref then keeps the old value)."""
    if os.name != "nt":
        raise SystemExit("start on boot is set up on Windows only (use your desktop's startup applications elsewhere)")
    if not _own_home():
        raise SystemExit("start on boot is for your own data folder (~/.lodestar): this Lodestar runs with another "
                         "LODESTAR_HOME (a test or a sandbox), so the Windows startup entry is left alone")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, "Lodestar", 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, "Lodestar")
                except FileNotFoundError:
                    pass  # already off
    except OSError as e:
        raise SystemExit(f"could not change the Windows startup entry: {e}") from None


def window_icon() -> str | None:
    """The emblem in the format each backend accepts: WinForms wants an .ico, GTK / Qt take the PNG."""
    p = ASSETS / ("lodestar.ico" if os.name == "nt" else "lodestar.png")
    return str(p) if p.is_file() else None


def free_port(start: int = 8765, tries: int = 50) -> int:
    """First free loopback port at or above `start`, so a second instance does not collide with the first."""
    for p in range(start, start + tries):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise SystemExit("no free port between 8765 and 8815")


def open_window(port: int, title: str = "Lodestar", minimized: bool = False) -> None:
    """Blocks until the window is closed. Falls back to the browser when pywebview or WebView2 is unavailable."""
    url = f"http://127.0.0.1:{port}/"
    try:
        import webview
    except ImportError:
        print("desktop window needs pywebview (pip install pywebview, or pip install -e .[desktop]); opening the browser")
        _browser(url)
        return
    try:
        if os.name == "nt":
            try:  # own taskbar identity: our emblem, our grouping, not python.exe's
                import ctypes

                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
            except Exception:
                pass
        if isinstance(getattr(webview, "settings", None), dict):
            webview.settings["ALLOW_DOWNLOADS"] = True  # the document viewer's Download buttons (a blob link) save files
        win = webview.create_window(title, url, width=1320, height=860, min_size=(960, 640), text_select=True,
                                    background_color="#0f1115",  # the UI's own dark tile, so no white flash on launch
                                    minimized=minimized)  # started at sign-in (start_on_boot): waits on the taskbar
        if win is not None:
            if os.name == "nt":
                _watch_session_end()
            win.events.closing += _on_closing  # the main window only: Lodestar's job-site browser windows close normally
        from . import browser

        browser.ON = True  # job-site links now open in Lodestar's own browser window (pass 52)
        webview.start(icon=window_icon(), private_mode=False)  # the emblem: .ico on Windows, PNG on GTK / Qt
    except Exception as e:  # missing WebView2 runtime, headless session, etc.
        print(f"desktop window failed ({e}); opening the browser instead")
        _browser(url)


def relaunch() -> None:
    """Setup > Updates > Restart: start a fresh `lodestar desktop` (same arguments, the updated code), then close this
    window so this process ends. The browser fallback has no window to close: the process ends after a few seconds."""
    import subprocess
    import sys

    cmd = [sys.executable, *sys.argv[1:]] if getattr(sys, "frozen", False) else [sys.executable, "-m", "lodestar", *sys.argv[1:]]
    from .util import NO_WINDOW

    subprocess.Popen(cmd, cwd=str(Path(__file__).resolve().parent.parent), creationflags=NO_WINDOW,  # no console
                     env=os.environ | {"LODESTAR_RESTART": "1"})  # already_open waits for this process to end
    from . import updater

    updater.unregister()  # os._exit below skips atexit; the new process must not wait on this one
    global QUIT
    QUIT = True  # close for real, not to the taskbar
    try:
        import webview

        for w in list(webview.windows):
            w.destroy()
    except Exception:  # no pywebview: the browser fallback
        pass
    t = threading.Timer(5, os._exit, (0,))
    t.daemon = True  # a closed window ends the process sooner; this is the backstop
    t.start()


def _browser(url: str) -> None:
    """Serve the browser until Enter here, Ctrl+C, or Quit Lodestar on the page. Started from the shortcut there is no
    console to read (sys.stdin is None): only Quit ends it."""
    import sys

    webbrowser.open(url)
    if sys.stdin is not None:
        print("Lodestar is running in your browser. Press Enter here to stop it. ", flush=True)
        threading.Thread(target=_enter, daemon=True).start()
    try:
        while not STOP.wait(1):  # short waits: Ctrl+C reaches a waiting main thread on Windows
            pass
    except KeyboardInterrupt:
        pass


def _enter() -> None:
    import sys

    try:
        line = sys.stdin.readline()
    except (OSError, ValueError, RuntimeError):
        return
    if line:  # "" = no console to read from (a closed or redirected stdin): keep serving
        STOP.set()
