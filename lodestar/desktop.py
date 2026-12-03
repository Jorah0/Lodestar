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
WAIT = 20  # seconds a start waits for the one before it to end; then it is ended by force (already_open)
PATIENCE = 5  # seconds it keeps asking one that is busy; then that one stays, and is shown instead
FRESH = 10  # one opened this many seconds ago is a double click on the shortcut: shown, never replaced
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


def announce(port: int, window: bool = False) -> None:
    """Who runs this data folder's Lodestar and where, for the next start (already_open). Port 0: starting or ending;
    window: it opens a window of its own (else its page is in the browser)."""
    import json
    import time

    from . import util
    from .config import HOME

    try:
        (HOME / "procs").mkdir(exist_ok=True)
        util.write_atomic(HOME / "procs" / "desktop.json", json.dumps(
            {"pid": os.getpid(), "port": port, "since": time.time(), "window": window}))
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
    """This Lodestar is ending: no page to show any more, but the next start still knows which process to wait for (and
    to end, should it hang here)."""
    import json

    from .config import HOME

    f = HOME / "procs" / "desktop.json"
    try:
        if json.loads(f.read_text(encoding="utf-8"))["pid"] == os.getpid():
            announce(0) if os.name == "nt" else f.unlink()  # elsewhere nothing tells a reused pid from the old process
    except (OSError, ValueError, KeyError, TypeError):
        pass


def at_work(asking=None) -> str | None:
    """Why this Lodestar must not be closed by itself (a newer start, the idle limit): something is in flight, or typed
    text is not saved. None: nothing would be lost. Quit (your click, which asks) looks at updater.busy alone.
    asking: the request that wants to know (it is not in its own way)."""
    import sys

    from . import accounts, apply_agent, db, labtrain, loop, updater, web

    try:
        if why := updater.busy(include_update=True):
            return why
        if loop.HOLD.locked():
            return "the monitor is checking mail and searches"
        if any(r["state"] != "queued" and apply_agent.alive(r) for r in db.live_runs()):
            return "the apply agent has an application open"
        if accounts.session_live():
            return "an account window is open"
        if any(j and j["status"] == "running" and labtrain._alive(j) for j in labtrain.jobs(200)):
            return "Model lab is training"
        if len(getattr(sys.modules.get("webview"), "windows", ())) > 1:
            return "a job-site window is open"
        if any(t.name.startswith("pipeline-") for t in threading.enumerate()):
            return "a pipeline step is running"
        if any(r is not asking for r in list(web.POSTING)):
            return "a request is being answered"
        if web.UNSAVED:
            return "text you typed is not saved"
    except (Exception, SystemExit) as e:
        return f"could not tell whether something is running ({e})"
    return None


def watch_idle(quit_, tick: float = 30, counts: float = 30) -> threading.Event:
    """Close this Lodestar (quit_) after pref idle_close_minutes without you using it; at_work() only puts that off.
    Counted in ticks, so the hours a laptop sleeps are not idle time. Returns the event that ends the watch."""
    from . import db, log, settings, util, web

    end = threading.Event()

    def watch():
        idle, seen = 0.0, web.USED[0]
        while not end.wait(tick):
            web.age_unsaved()
            idle, seen = (idle + counts if web.USED[0] == seen else 0.0), web.USED[0]
            try:
                limit = settings.pref("idle_close_minutes") * 60
                if not limit or idle < limit or at_work():
                    continue
                log.get("desktop").info("closing: not used for %d minutes", idle // 60)
                if settings.pref("desktop_notifications"):
                    util.desktop_notify("Lodestar closed", f"You had not used it for {idle / 60:.0f} minutes. Open it again any "
                                        "time (Tools > Preferences > Close when idle).")
                return quit_()
            except (Exception, SystemExit):
                log.get("desktop").exception("idle check")
            finally:
                db.release()
    threading.Thread(target=watch, daemon=True, name="lodestar-idle").start()
    return end


def is_me(pid) -> bool:
    return pid == os.getpid()


def _ask_quit(d: dict) -> bool | str | None:
    """Ask that Lodestar to close: True (it does), why it will not now, False (another Lodestar answers on its port), or
    None (no answer)."""
    import http.client
    import json
    import re
    import urllib.error
    import urllib.request

    base, o = f"http://127.0.0.1:{int(d['port'])}", urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with o.open(base + "/", timeout=3) as r:
            token = re.search(rb'LODESTAR_TOKEN = "([^"]+)"', r.read(2_000_000))
        if not token:
            return None
        req = urllib.request.Request(base + "/api/desktop/quit", json.dumps({"pid": int(d["pid"])}).encode(),
                                     {"Content-Type": "application/json", "X-Lodestar-Token": token.group(1).decode()})
        try:
            with o.open(req, timeout=5) as r:
                return True if json.loads(r.read(100_000)).get("ok") else None
        except urllib.error.HTTPError as e:
            with e:
                said = json.loads(e.read(100_000)).get("error") or None
                return False if e.code == 409 else said if e.code == 400 else None
    except (OSError, ValueError, AttributeError, http.client.HTTPException):  # nothing, or another program, is there
        return None


def _claim(beside: bool = False) -> bool:
    """Take "the Lodestar of this data folder". Windows: a named mutex, freed by Windows however the process ends.
    Elsewhere: nobody else is announced. beside: hold it next to one that will not end, so the next start sees this one."""
    global _MUTEX
    if os.name != "nt":
        return _running() is None
    import ctypes
    import hashlib

    from .config import HOME

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype, k32.CloseHandle.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    name = "Local\\Lodestar-" + hashlib.sha256(os.path.normcase(os.path.realpath(HOME)).encode()).hexdigest()[:16]
    ctypes.set_last_error(0)
    h = k32.CreateMutexW(None, 0, name)
    if h and not beside and ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: someone else's. Not kept while waiting, so two
        k32.CloseHandle(h)  # waiting starts never take each other for the running one
        return False
    _MUTEX = h
    return True


def already_open() -> bool:
    """One Lodestar per data folder (desktop, app, ui): this start ends the one before it, asking first and by force when
    it hangs. True: this start should end instead, because that one only just opened (a double click) or would lose
    something (at_work, _in_flight): it is shown, with the reason."""
    import time

    from . import labtrain, updater

    if _MUTEX:
        return False
    until = time.monotonic() + (10 if os.environ.pop("LODESTAR_RESTART", "") else 0)  # a Restart: the old one is ending
    while not (mine := _claim()) and time.monotonic() < until:
        time.sleep(0.25)
    until, last, agreed, refused, why, due = time.monotonic() + WAIT, None, False, None, None, False
    while not mine and time.monotonic() < until:
        if d := _running():
            if not last or last["pid"] != d["pid"]:  # another start got in first: nothing said so far was about it
                agreed, refused, why = False, None, None
            if not last or (last["pid"], last["since"]) != (d["pid"], d["since"]):  # new, or a step further (its server is up)
                until, due = time.monotonic() + WAIT + PATIENCE, time.monotonic() + WAIT / 2
            last, age = d, time.time() - float(d["since"])
            if age < FRESH and _show(d):
                return True
            # asked once it is no longer fresh; a window still on its way gets half the wait, and is asked in any case
            if int(d["port"]) and not agreed and age >= FRESH and (
                    time.monotonic() >= due or not d.get("window") or _has_window(d)):
                r = _ask_quit(d)
                if r is True:
                    agreed, why, until = True, None, time.monotonic() + WAIT
                elif isinstance(r, str):
                    refused, why = refused or time.monotonic(), r
                    if time.monotonic() - refused > PATIENCE:
                        return _stays(d, r)
                elif r is False and os.name == "nt":  # alive, and out of reach: its port answers for another data folder
                    return _stays(d, "its page cannot be reached; close it with Setup > Updates > Quit Lodestar")
        time.sleep(0.25)
        mine = _claim()
    if not mine and last and (d := _running()) and d["pid"] == last["pid"]:
        if why := why or _in_flight():  # it said so, or it hangs and still holds something that must not be cut in half
            return _stays(last, why)
        if os.name == "nt" or agreed:  # elsewhere nothing tells a reused pid from the old process
            _end(int(last["pid"]))
            labtrain.pause_all()  # its training workers are processes of their own
        until = time.monotonic() + 5
        while not (mine := _claim()) and time.monotonic() < until:
            time.sleep(0.25)
    if not mine:
        if why := updater.updating():
            return _stays(None, why)
        _claim(beside=True)
    announce(0)
    return False


def _in_flight() -> str | None:
    """What another process of this data folder is in the middle of, as far as the disk says: an install, an update, a
    restore, a mail scan, an Inbox action, an application. Each of them expires (its holder died, or half an hour passed)."""
    from . import apply_agent, db, updater

    try:
        if why := updater.busy(include_update=True):
            return why
        if any(r["state"] != "queued" and apply_agent.alive(r) for r in db.live_runs()):
            return "the apply agent has an application open"
    except (Exception, SystemExit):
        pass  # an unreadable database says nothing about a process that hangs
    finally:
        db.release()
    return None


def _stays(d: dict | None, why: str) -> bool:
    from . import util

    if d:
        _show(d)
    msg = f"Lodestar was already open and stays open: {why}"
    print(msg)
    util.desktop_notify("Lodestar", msg)
    return True


def _show(d: dict) -> bool:
    """Bring that Lodestar forward: its window, or (app, ui, the browser fallback) its page when it answers."""
    if _raise_window(int(d["pid"])):
        return True
    if d.get("window") or not int(d["port"]) or not _answers(int(d["port"])):
        return False  # its window is still opening, or there is nothing to show
    webbrowser.open(f"http://127.0.0.1:{int(d['port'])}/")
    return True


def _answers(port: int) -> bool:
    import http.client
    import urllib.request

    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{port}/", timeout=2) as r:
            return r.status == 200
    except (OSError, ValueError, http.client.HTTPException):  # nothing, or another program, is on that port
        return False


def _end(pid: int) -> None:
    """That process only, never its tree: after a Restart this one is its child."""
    import signal

    try:
        os.kill(pid, signal.SIGTERM)  # on Windows: TerminateProcess
    except OSError:
        pass


def _has_window(d: dict) -> bool:
    return _raise_window(int(d["pid"]), raise_=False)


def _raise_window(pid: int, raise_: bool = True) -> bool:
    """Bring that process's Lodestar window (WinForms, titled exactly 'Lodestar') forward; False when it has none."""
    if os.name != "nt":
        return False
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
    for hwnd in found if raise_ else ():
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


def _system_gi() -> None:
    """Linux: pywebview's GTK window needs PyGObject (`gi`, apt python3-gi with gir1.2-webkit2-4.1), which a venv cannot
    see. `gi` alone is imported from the base Python's site folder that has it, then that folder leaves sys.path again,
    so no other system package stands in for one the venv lacks. A venv built on another Python version than the
    system's still cannot load it: the browser fallback, as before."""
    import importlib
    import sys

    if not sys.platform.startswith("linux") or sys.prefix == sys.base_prefix:
        return
    try:
        importlib.import_module("gi")
        return
    except ImportError:
        import site
    for p in site.getsitepackages([sys.base_prefix]):
        if os.path.isdir(os.path.join(p, "gi")):
            sys.path.append(p)
            try:
                importlib.import_module("gi")  # gi.repository and its overrides load through gi.__path__ from here on
            except ImportError:
                pass
            finally:
                sys.path.remove(p)
            return


def open_window(port: int, title: str = "Lodestar", minimized: bool = False) -> None:
    """Blocks until the window is closed. Falls back to the browser when pywebview or WebView2 is unavailable."""
    url = f"http://127.0.0.1:{port}/"
    _system_gi()
    try:
        import webview
    except ImportError:
        print("desktop window needs pywebview (pip install pywebview, or pip install -e .[desktop]); opening the browser")
        announce(port)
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
        announce(port)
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
