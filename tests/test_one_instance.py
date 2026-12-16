"""One Lodestar per data folder: a new start (desktop, app, ui) ends the one before it (asked first, by force when it
hangs, never while something is in flight or typed text is unsaved), and one left idle closes itself."""
import contextlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

os.environ.setdefault("LODESTAR_HOME", tempfile.mkdtemp(prefix="lodestar-test-"))
os.environ["LODESTAR_VAULT_SERVICE"] = ""
from lodestar import accounts, apply_agent, db, desktop, labtrain, loop, settings, updater, util, web  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ENV = os.environ | {"LODESTAR_VAULT_SERVICE": "", "LODESTAR_NO_STARTUP_CHECK": "1",
                    "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring"}
HIDE = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
# the real commands, without the waits a person needs and without toasts or a browser
PRE = ("import sys, time, webbrowser; from lodestar import cli, desktop, util, updater; "
       "webbrowser.open = lambda u, *a: print('opened', u, flush=True); "
       "util.desktop_notify = lambda t, b: print('said', b, flush=True) or True; "
       "desktop.FRESH = 0; desktop.WAIT = 4; desktop.PATIENCE = 1; ")


@contextlib.contextmanager
def patched(mod, **kw):
    old = {k: getattr(mod, k) for k in kw}
    for k, v in kw.items():
        setattr(mod, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(mod, k, v)


def free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Takeover(unittest.TestCase):
    def setUp(self):
        self.home, self.procs = tempfile.mkdtemp(prefix="lodestar-one-"), []
        self.addCleanup(self._end)

    def _end(self):
        for p in self.procs:
            p.kill()
            p.communicate(timeout=30)

    def start(self, code: str, home=None) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-u", "-c", PRE + code], cwd=ROOT, env=ENV | {"LODESTAR_HOME": home or self.home},
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **HIDE)
        self.procs.append(p)
        return p

    def out(self, code: str) -> str:
        return self.start(code).communicate(timeout=90)[0]

    def ui(self, extra="", home=None, at=None):
        """The real `lodestar ui`, answering."""
        at = at or free()
        p = self.start(f"{extra}cli.build().parse_args(['ui', '--no-open', '--port', '{at}']).f("
                       f"cli.build().parse_args(['ui', '--no-open', '--port', '{at}']))", home)
        f, until = Path(home or self.home) / "procs" / "desktop.json", time.monotonic() + 60
        while time.monotonic() < until and p.poll() is None:
            with contextlib.suppress(OSError, ValueError):
                d = json.loads(f.read_text(encoding="utf-8"))
                if d["port"] == at and updater._alive(d["pid"], d["since"]) and d["pid"] not in self.seen():
                    urllib.request.urlopen(f"http://127.0.0.1:{at}/", timeout=2).close()
                    p.real = d["pid"]  # sys.executable may be the venv's launcher: the real one is its child
                    return p, at
            time.sleep(0.1)
        self.fail(f"it did not start: {p.poll()}")

    def seen(self):
        return [getattr(p, "real", None) for p in self.procs]

    def test_a_new_start_ends_the_one_before_it(self):
        old, at = self.ui()
        other, _ = self.ui(home=tempfile.mkdtemp(prefix="lodestar-two-"))
        new, _ = self.ui(at=at)  # the same port too: the old one is gone before the new one binds it
        self.assertEqual(old.wait(20), 0)  # it ended by itself (asked), not by force
        self.assertIsNone(new.poll())
        self.assertIsNone(other.poll())  # another data folder is another Lodestar

    def test_work_in_flight_is_never_killed(self):
        old, at = self.ui("desktop.at_work = lambda *a: 'a letter is being sent'; ")
        out = self.out("print('ended', desktop.already_open(), flush=True)")
        self.assertIn("said", out)
        self.assertIn("a letter is being sent", out)  # why, and the running one is shown instead
        self.assertIn(f"opened http://127.0.0.1:{at}/", out)
        self.assertIn("ended True", out)
        self.assertIsNone(old.poll())

    @unittest.skipUnless(os.name == "nt", "the mutex and the start-time check are Windows'")
    def test_a_hung_one_is_ended_by_force(self):
        for hung in ("desktop.announce(1)", "pass"):  # its server never answers; it hung before it had one
            old = self.start(f"print(desktop.already_open(), flush=True); {hung}; time.sleep(120)")
            self.assertEqual(old.stdout.readline().strip(), "False")
            out = self.out("print(desktop.already_open(), flush=True)")
            self.assertIn("False", out.split(), out)
            self.assertEqual(old.wait(5) != 0, True, hung)

    @unittest.skipUnless(os.name == "nt", "Windows: elsewhere there is no mutex to hold")
    def test_one_that_agreed_but_does_not_end_is_ended_by_force(self):
        old, _ = self.ui("import atexit; atexit.register(lambda: time.sleep(120)); ")
        out = self.out("print(desktop.already_open(), flush=True)")
        self.assertIn("False", out.split(), out)
        self.assertNotEqual(old.wait(5), 0)

    @unittest.skipUnless(os.name == "nt", "a Windows named mutex")
    def test_an_install_or_an_update_is_never_killed(self):
        for lock in (".deps.lock", ".update.lock", ".restore.lock", ".email.lock"):
            old = self.start("import os; from lodestar import config; print(desktop.already_open(), flush=True); "
                             f"(config.HOME / '{lock}').write_text(str(os.getpid())); print('locked', flush=True); time.sleep(120)")
            self.assertEqual([old.stdout.readline().strip() for _ in "12"], ["False", "locked"])
            out = self.out("print(desktop.already_open(), flush=True)")
            self.assertIn("True", out.split(), (lock, out))
            self.assertIsNone(old.poll(), lock)
            d = json.loads((Path(self.home) / "procs" / "desktop.json").read_text(encoding="utf-8"))
            os.kill(d["pid"], 15)  # the real process: the launcher's kill would leave it, and its mutex
            old.wait(20)
            (Path(self.home) / lock).unlink()

    @unittest.skipUnless(os.name == "nt", "a Windows named mutex")
    def test_two_starts_at_once_never_end_each_other(self):
        old, at = self.ui()
        pre = "desktop.at_work = lambda *a: 'a letter is being sent'; "
        two = [self.start(pre + f"a = cli.build().parse_args(['ui', '--no-open', '--port', '{free()}']); a.f(a)") for _ in "12"]
        self.assertEqual(old.wait(40), 0)
        t = time.monotonic()
        while time.monotonic() - t < 30 and all(p.poll() is None for p in two):
            time.sleep(0.2)
        time.sleep(6)  # beyond WAIT: the loser took the winner for the hung old one and ended it, work in flight or not
        self.assertEqual(sorted(str(p.poll()) for p in two), ["0", "None"])  # one runs, one ended by itself

    @unittest.skipUnless(os.name == "nt", "off Windows a 409 only ends the wait")
    def test_one_reached_only_through_another_lodestar_s_port_is_not_taken_for_hung(self):
        other, at = self.ui(home=tempfile.mkdtemp(prefix="lodestar-two-"))
        old = self.start(f"print(desktop.already_open(), flush=True); desktop.announce({at}); print('up', flush=True); time.sleep(120)")
        self.assertEqual([old.stdout.readline().strip() for _ in "12"], ["False", "up"])
        out = self.out("print(desktop.already_open(), flush=True)")
        self.assertIn("True", out.split(), out)
        self.assertIsNone(old.poll())
        self.assertIsNone(other.poll())

    @unittest.skipUnless(os.name == "nt", "elsewhere the second bind is refused by the system")
    def test_two_servers_never_share_a_port(self):
        srv = web.start_server(0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with self.assertRaises(OSError):
            web.start_server(srv.server_address[1])

    def test_one_that_just_opened_in_the_browser_shows_its_page(self):
        old, at = self.ui()
        t = time.monotonic()
        out = self.out("desktop.FRESH = 60; print('ended', desktop.already_open(), flush=True)")
        self.assertIn(f"opened http://127.0.0.1:{at}/", out)
        self.assertIn("ended True", out)
        self.assertLess(time.monotonic() - t, 30)
        self.assertIsNone(old.poll())

    @unittest.skipUnless(os.name == "nt", "a Windows named mutex")
    def test_a_double_click_shows_the_window_that_just_opened(self):
        old = self.start("print(desktop.already_open(), flush=True); desktop.announce(1, True); print('up', flush=True); time.sleep(120)")
        self.assertEqual([old.stdout.readline().strip() for _ in "12"], ["False", "up"])
        out = self.out("desktop.FRESH = 60; desktop._raise_window = lambda pid: print('raised', flush=True) or True; "
                       "print(desktop.already_open(), flush=True)")
        self.assertEqual(out.split()[:2], ["raised", "True"])
        self.assertIsNone(old.poll())

    @unittest.skipUnless(os.name == "nt", "a Windows named mutex")
    def test_a_restart_waits_for_the_old_one_instead_of_asking_it(self):
        old = self.start("print(desktop.already_open(), flush=True); time.sleep(2)")
        self.assertEqual(old.stdout.readline().strip(), "False")
        t = time.monotonic()
        out = self.out("import os; os.environ['LODESTAR_RESTART'] = '1'; desktop._ask_quit = lambda d: 1 / 0; "
                       "print(desktop.already_open(), flush=True)")
        self.assertIn("False", out.split(), out)
        self.assertLess(time.monotonic() - t, 12)
        self.assertEqual(old.wait(5), 0)

    @unittest.skipUnless(os.name == "nt", "the start-time check is Windows'")
    def test_a_reused_pid_is_never_ended(self):
        by = subprocess.Popen([sys.executable, "-c", "import os, time; print(os.getpid(), flush=True); time.sleep(90)"],
                              stdout=subprocess.PIPE, text=True, **HIDE)
        self.procs.append(by)
        (Path(self.home) / "procs").mkdir()
        (Path(self.home) / "procs" / "desktop.json").write_text(json.dumps(
            {"pid": int(by.stdout.readline()), "port": 1, "since": time.time() - 9000}), encoding="utf-8")  # long before it
        out = self.out("print(desktop.already_open(), flush=True)")
        self.assertIn("False", out.split(), out)
        self.assertIsNone(by.poll())

    def decide(self, running, answers):
        """(this start ends, what was ended by force) when the one before it announces `running` (seconds from now ->
        what) and answers `answers` in turn, the last one for good."""
        t0, ended, asked = time.monotonic(), [], []

        def now():
            return next(d for at, d in reversed(running) if time.monotonic() - t0 >= at)

        def ask(d):
            asked.append(d)
            return answers[min(len(asked), len(answers)) - 1]
        announced = []
        with patched(desktop, _MUTEX=None, WAIT=1.5, PATIENCE=0.4, FRESH=0.8, _claim=lambda beside=False: bool(ended) or beside,
                     _running=now, _raise_window=lambda pid, raise_=True: False, _answers=lambda port: False, _ask_quit=ask,
                     _end=ended.append, announce=lambda *a: announced.append(a)), \
                patched(util, desktop_notify=lambda t, b: True), patched(labtrain, pause_all=lambda: []), \
                contextlib.redirect_stdout(open(os.devnull, "w")) as null:
            r = desktop.already_open()
        null.close()
        return r, ended, len(asked)

    def test_one_that_said_it_is_busy_is_never_ended_by_force(self):
        t = time.time()
        one = {"pid": 4242, "port": 8, "since": t - 60, "window": False}
        fallback = [(0, one | {"port": 0, "since": t}), (0.9, one | {"since": t + 0.9, "window": True})]
        for name, running, answers in (("busy", [(0, one)], ["text is not saved"]),
                                       ("busy, then too slow to answer", [(0, one)], ["text is not saved", None]),
                                       ("its server came up late in the wait", fallback, ["text is not saved"]),
                                       ("no window ever", [(0, one | {"since": t, "window": True})], ["text is not saved"])):
            for d in running:
                d[1]["since"] += time.time() - t
            ends, forced, asked = self.decide(running, answers)
            self.assertEqual((ends, forced), (True, []), name)
            self.assertGreater(asked, 0, name)
            t = time.time()

    @unittest.skipUnless(os.name == "nt", "off Windows only one that agreed is ended")
    def test_one_that_never_answers_is_ended_after_it_was_asked(self):
        ends, forced, asked = self.decide([(0, {"pid": 4242, "port": 8, "since": time.time() - 60, "window": True})], [None])
        self.assertEqual((ends, forced), (False, [4242]))
        self.assertGreater(asked, 0)

    def test_the_request_names_the_process_it_means(self):
        srv, got, work = web.start_server(0), threading.Event(), ["typed text is not saved"]
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        at = srv.server_address[1]
        with patched(web, QUIT=got.set), patched(updater, busy=lambda include_update=False: None), \
                patched(desktop, at_work=lambda *a: work[0]):
            self.assertIs(desktop._ask_quit({"pid": os.getpid() + 1, "port": at}), False)  # another Lodestar has that port
            self.assertIn("not saved", desktop._ask_quit({"pid": os.getpid(), "port": at}))
            self.assertFalse(got.wait(1))
            work[0] = None
            self.assertIs(desktop._ask_quit({"pid": os.getpid(), "port": at}), True)
            self.assertTrue(got.wait(5))
        self.assertIsNone(desktop._ask_quit({"pid": os.getpid(), "port": free()}))  # nothing there


class Idle(unittest.TestCase):
    def setUp(self):
        self.addCleanup(settings.set_pref, "idle_close_minutes", settings.pref("idle_close_minutes"))
        self.addCleanup(web.UNSAVED.clear)
        self.gone = []
        web.UNSAVED.clear()
        self.srv = web.start_server(0)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, path, body, token=web.TOKEN):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}{path}", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "X-Lodestar-Token": token})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            with e:
                return e.code

    def watch(self, seconds, work=lambda: None, during=lambda: None):
        """How often the watcher quit, on a clock where every 30 ms count as a minute."""
        quits = []
        with patched(desktop, at_work=work), patched(util, desktop_notify=lambda t, b: True):
            stop, end = desktop.watch_idle(lambda: quits.append(1), tick=0.03, counts=60), time.monotonic() + seconds
            while time.monotonic() < end and not quits and not self.gone:
                during()
                time.sleep(0.005)
            stop.set()
            time.sleep(0.1)
        return len(quits)

    def test_it_closes_after_the_time_you_set_and_not_before(self):
        self.assertEqual((settings.PREFS["idle_close_minutes"], settings.RANGES["idle_close_minutes"]), (120, (0, 10080)))
        settings.set_pref("idle_close_minutes", 5)
        t = time.monotonic()
        self.assertEqual(self.watch(5), 1)
        self.assertGreaterEqual(time.monotonic() - t, 0.14)  # five ticks
        settings.set_pref("idle_close_minutes", 0)  # never
        self.assertEqual(self.watch(0.6), 0)

    def test_your_input_keeps_it_open_and_the_page_s_own_refresh_does_not(self):
        settings.set_pref("idle_close_minutes", 40)  # 1.2 s on this clock: a slow machine's requests still come in time
        self.assertEqual(self.watch(2.5, during=lambda: self.post("/api/active", {"id": "p", "used": True})), 0)
        n = web.USED[0]
        self.assertEqual(self.post("/api/active", {"id": "p", "used": False}), 200)
        self.assertEqual(self.post("/api/active", {"id": "p", "used": True}, token="wrong"), 403)
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}/api/state",
                                                      headers={"X-Lodestar-Token": web.TOKEN}), timeout=30).close()
        self.assertEqual(web.USED[0], n)
        for path in ("/api/nothing_here", "/api/ext/capture"):
            self.assertIn(self.post(path, {}, token="wrong"), (401, 403))  # any web page can post here: it is not you
        self.assertEqual(web.USED[0], n)
        self.post("/api/nothing_here", {})  # anything else the page posts is something you did
        self.assertEqual(web.USED[0], n + 1)

    def test_work_in_flight_only_puts_it_off(self):
        settings.set_pref("idle_close_minutes", 5)
        self.assertEqual(self.watch(0.6, work=lambda: "a search is running"), 0)
        calls = []
        self.assertEqual(self.watch(5, work=lambda: calls.append(1) or ("working" if len(calls) < 3 else None)), 1)

    def test_unsaved_text_is_work_until_it_is_saved_or_its_page_is_gone(self):
        with patched(updater, busy=lambda include_update=False: None):
            self.assertIsNone(desktop.at_work())
            self.post("/api/active", {"id": "a", "used": True, "unsaved": True})
            self.post("/api/active", {"id": "b", "used": True, "unsaved": False})  # another page says nothing about it
            self.assertIn("not saved", desktop.at_work())
            self.post("/api/active", {"id": "a", "used": False, "unsaved": False})
            self.assertIsNone(desktop.at_work())
            self.post("/api/active", {"id": "a", "used": False, "unsaved": True})
            self.assertEqual(web.UNSAVED["a"], web.UNSAVED_TICKS)  # counted in the watcher's ticks: a laptop asleep for
            # hours wakes with the text still protected (a clock would have run out before the page could say so again)
            settings.set_pref("idle_close_minutes", 0)
            self.watch(5, during=lambda: web.UNSAVED or self.gone.append(1))
            self.assertTrue(self.gone)  # its page stopped saying so: it, or its browser, was closed
            self.assertIsNone(desktop.at_work())

    def test_what_counts_as_work(self):
        run = {"id": 1, "state": "running", "heartbeat": None}
        with patched(updater, busy=lambda include_update=False: "an Inbox action is being sent"):
            self.assertIn("being sent", desktop.at_work())
        with patched(updater, busy=lambda include_update=False: None):
            with loop.HOLD:
                self.assertIn("mail and searches", desktop.at_work())
            with patched(db, live_runs=lambda: [run]), patched(apply_agent, alive=lambda r: True):
                self.assertIn("apply agent", desktop.at_work())
            with patched(db, live_runs=lambda: [run]), patched(apply_agent, alive=lambda r: False):
                self.assertIsNone(desktop.at_work())  # a dead run from before
            with patched(db, live_runs=lambda: [run | {"state": "queued"}]), patched(apply_agent, alive=lambda r: True):
                self.assertIsNone(desktop.at_work())
            with patched(accounts, session_live=lambda: True):
                self.assertIn("account window", desktop.at_work())
            with patched(labtrain, jobs=lambda n=50: [{"status": "running"}], _alive=lambda j: True):
                self.assertIn("training", desktop.at_work())
            hold = threading.Event()
            t = threading.Thread(target=hold.wait, name="pipeline-7", daemon=True)  # pipeline.kick: a paid AI step, no task
            t.start()
            try:
                self.assertIn("pipeline", desktop.at_work())
            finally:
                hold.set()
                t.join(5)
            me = object()
            web.POSTING.add(me)  # a request the page waits for, such as an AI answer
            try:
                self.assertIn("request", desktop.at_work())
                self.assertIsNone(desktop.at_work(me))  # the one that asks is not in its own way
            finally:
                web.POSTING.discard(me)
            old = sys.modules.get("webview")
            try:
                sys.modules["webview"] = type("M", (), {"windows": [1, 2]})()
                self.assertIn("job-site window", desktop.at_work())
            finally:
                sys.modules.pop("webview") if old is None else sys.modules.__setitem__("webview", old)
        with patched(updater, busy=lambda include_update=False: 1 / 0):
            self.assertIn("could not", desktop.at_work())  # unsure is never "nothing"


if __name__ == "__main__":
    unittest.main()
