"""Fixes from the full test sweep (2026-12-05), each named by the failure it prevents: a page action given a job id that
is not a number, or none, answers in words (never "invalid literal for int()" or "'NoneType' object is not
subscriptable"); lint takes any text value; a client that hangs up mid-request leaves no traceback in the console
log; white text on the accent and the light theme's ok pill meet WCAG AA contrast (4.5:1). No network."""
import http.client
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

if "lodestar.config" not in sys.modules:  # same temp home as test_lodestar.py when that file was imported first
    os.environ["LODESTAR_HOME"] = tempfile.mkdtemp(prefix="lodestar-test-")
    os.environ["LODESTAR_VAULT_SERVICE"] = ""
    os.environ["ANTHROPIC_API_KEY"] = "test-key"

sys.path.insert(0, str(Path(__file__).parent))
from test_pass21_fit import patched  # noqa: E402

from lodestar import web  # noqa: E402

CSS = (Path(web.__file__).parent / "static" / "app.css").read_text(encoding="utf-8")


def run_task(action, params):
    tid = web.start_task(action, params)
    for _ in range(250):
        if web.TASKS[tid]["status"] != "running":
            break
        time.sleep(0.02)
    return web.TASKS[tid]


class TaskInput(unittest.TestCase):
    def test_a_job_id_that_is_not_a_number_is_named_in_words(self):
        t = run_task("match", {"id": "x"})
        self.assertEqual((t["status"], t["error"]), ("error", "id must be a job number, not 'x'"))

    def test_an_action_on_a_job_without_an_id_says_the_id_is_missing(self):
        for action in ("match", "dup_check", "task_ideas", "look_pick", "export_pdf"):
            with self.subTest(action):
                t = run_task(action, {})
                self.assertEqual((t["status"], t["error"]), ("error", "this action needs 'id', which was not sent"))

    def test_the_route_check_names_a_bad_or_missing_id_in_words(self):
        from lodestar import desktop

        port = desktop.free_port(9190)
        srv = web.start_server(port)
        try:
            for body, said in (({"id": "x"}, "id must be a job number, not 'x'"), ({}, "missing field: id")):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c.request("POST", "/api/run/qset", json.dumps(body), {"Content-Type": "application/json",
                          "Host": f"127.0.0.1:{port}", "X-Lodestar-Token": web.TOKEN})
                r = c.getresponse()
                self.assertEqual((r.status, json.loads(r.read())), (400, {"error": said}))
                c.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_lint_checks_text_that_arrives_as_a_number(self):
        t = run_task("lint", {"text": 7})
        self.assertEqual(t["status"], "done", t.get("error"))


class Disconnects(unittest.TestCase):
    def _error(self, exc):
        err = io.StringIO()
        with patched(sys, stderr=err):
            try:
                raise exc
            except Exception:
                web.Server.handle_error(web.Server.__new__(web.Server), None, ("127.0.0.1", 1))
        return err.getvalue()

    def test_a_client_that_hangs_up_leaves_no_traceback(self):
        for exc in (ConnectionAbortedError(10053, "aborted"), ConnectionResetError(10054, "reset"), BrokenPipeError()):
            with self.subTest(type(exc).__name__):
                self.assertEqual(self._error(exc), "")

    def test_any_other_error_is_still_printed(self):
        self.assertIn("ValueError: boom", self._error(ValueError("boom")))


def _lum(hexc):
    c = [int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in c]
    return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]


def ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + .05) / (lb + .05)


def mix(a, b, w):  # color-mix(in srgb, a w, b): w of a over b
    return "#" + "".join(f"{round(int(a[i:i + 2], 16) * w + int(b[i:i + 2], 16) * (1 - w)):02x}" for i in (1, 3, 5))


def var(block, name):
    return re.search(rf"--{name}:\s*(#[0-9a-f]{{6}})", block).group(1)


class Contrast(unittest.TestCase):
    def test_white_on_the_accent_meets_aa_in_every_theme(self):
        solid = var(CSS.split("\n", 3)[1], "acc-solid")  # :root, inherited by the light theme
        self.assertGreaterEqual(ratio("#ffffff", solid), 4.5)
        for rule in (r"nav \.badge \{", r"^\.b \{", r"^\.me \{"):
            line = next(ln for ln in CSS.splitlines() if re.search(rule, ln))
            self.assertIn("background: var(--acc-solid); color: #fff", line, rule)

    def test_the_light_themes_ok_pill_meets_aa(self):
        for block in re.findall(r"--bg: #f5f6f8;[^}]*", CSS):  # both light-theme blocks
            ok, panel = var(block, "ok"), var(block, "panel")
            self.assertGreaterEqual(ratio(ok, mix(ok, panel, .16)), 4.5)


if __name__ == "__main__":
    unittest.main()
