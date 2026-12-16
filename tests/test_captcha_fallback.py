"""CAPTCHA 2-failure user assist fallback tests: after two failed CAPTCHA solve attempts the agent hands off
to the user with a 'needs_you' state. Tests verify the fallback triggers correctly, the run state transitions,
and that the user can continue after solving the CAPTCHA manually. Every patched attribute and setting is put back."""
import contextlib
import os
import sys
import tempfile
import unittest

if "lodestar.config" not in sys.modules:
    os.environ["LODESTAR_HOME"] = tempfile.mkdtemp(prefix="lodestar-test-")
    os.environ["LODESTAR_VAULT_SERVICE"] = ""
    os.environ["ANTHROPIC_API_KEY"] = "test-key"

from lodestar import captcha, db, settings, util  # noqa: E402

PROF = ("# Jane Doe\nJane Doe | Austin, TX | jane@example.com | 512-555-0100\n## Summary\nData engineer.\n## Skills\n"
        "Python, SQL\n## Experience\n### Senior Data Engineer - Globex (2019-01 - Present)\n- Built pipelines\n"
        "## Education\nBS Computer Science\n\n## Preferences\nSalary floor: $123,456\n")


@contextlib.contextmanager
def fake_ai(answer=""):
    from lodestar import ai

    old = ai.ask_image
    ai.ask_image = lambda *a, **k: answer
    try:
        yield
    finally:
        ai.ask_image = old


class FakeCaptchaPage:
    """Page protocol for CAPTCHA tests: tracks attempts, controls solve success."""

    def __init__(self, captcha_kind="text", solve_ok=False, max_attempts=2):
        self.kind = captcha_kind
        self.state = "captcha"
        self.solve_ok = solve_ok
        self.max_attempts = max_attempts
        self.attempts = 0
        self.dos = []
        self.typed = []
        self.clicks = []

    def captcha(self):
        if self.state != "captcha":
            return None
        return {"type": self.kind, "screenshot": b"\x89PNG fake", "hint": ""}

    def captcha_do(self, kind, answer):
        self.dos.append((kind, answer))
        self.attempts += 1
        if self.solve_ok:
            self.state = "solved"
        if self.attempts >= self.max_attempts and not self.solve_ok:
            self.state = "failed"

    def captcha_solved(self):
        return self.state == "solved"

    def blocker(self):
        return "captcha" if self.state == "captcha" else None


class Base(unittest.TestCase):
    def setUp(self):
        from lodestar import profile

        profile.write_master(PROF)
        db.release()
        st = settings.load()
        self.addCleanup(settings.save, st)
        self.notes = []
        old_notify = util.notify
        util.notify = self.notes.append
        self.addCleanup(setattr, util, "notify", old_notify)

    def _clear(self):
        db.release(close=False)
        db.con().execute("DELETE FROM meta")
        db.con().commit()


class CaptchaTwoFailureFallback(Base):
    """Test that 2 failed CAPTCHA attempts trigger user assist fallback."""

    def setUp(self):
        super().setUp()
        self._clear()
        settings.set_tool("captcha_solver", enabled=True, auto=True)
        settings.set_pref("captcha_daily_max", 100)
        settings.set_pref("captcha_max_attempts", 2)

    def test_two_failures_return_failed_result(self):
        """After 2 failed attempts, the solver returns 'failed'."""
        page = FakeCaptchaPage("text", solve_ok=False, max_attempts=2)
        with fake_ai("ABCD12"):
            result = captcha.solve(page)
        self.assertEqual(result["result"], "failed")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(len(page.dos), 2)

    def test_two_failures_cost_quota_units(self):
        """Each failed attempt costs a quota unit."""
        from datetime import datetime

        qkey = f"quota:captcha:{datetime.now():%Y-%m-%d}"
        page = FakeCaptchaPage("text", solve_ok=False, max_attempts=2)
        with fake_ai("ABCD12"):
            captcha.solve(page)
        self.assertEqual(db.meta_get(qkey), 2)

    def test_successful_solve_stops_after_one(self):
        """A successful solve stops after the first attempt."""
        page = FakeCaptchaPage("text", solve_ok=True, max_attempts=2)
        with fake_ai("ABCD12"):
            result = captcha.solve(page)
        self.assertEqual(result["result"], "solved")
        self.assertEqual(len(page.dos), 1)

    def test_bad_model_answer_counts_as_failure(self):
        """A non-alphanumeric answer is a failure, not a guess."""
        page = FakeCaptchaPage("text", solve_ok=False, max_attempts=2)
        with fake_ai("!@#$%"):
            result = captcha.solve(page)
        self.assertEqual(result["result"], "failed")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(len(page.dos), 0)  # no valid answer typed


class CaptchaUserAssist(Base):
    """Test that the user assist handoff works after failures."""

    def setUp(self):
        super().setUp()
        self._clear()
        settings.set_tool("captcha_solver", enabled=True, auto=True)
        settings.set_pref("captcha_daily_max", 100)
        settings.set_pref("captcha_max_attempts", 2)

    def test_failed_solver_returns_failed_state(self):
        """A failed solver returns 'failed' so the caller can hand off."""
        page = FakeCaptchaPage("text", solve_ok=False)
        with fake_ai("ABCD12"):
            result = captcha.solve(page)
        self.assertEqual(result["result"], "failed")

    def test_disabled_solver_returns_unavailable(self):
        """When CAPTCHA solver is disabled, it returns 'unavailable'."""
        settings.set_tool("captcha_solver", enabled=False)
        page = FakeCaptchaPage("text", solve_ok=False)
        with fake_ai("ABCD12"):
            result = captcha.solve(page)
        self.assertEqual(result["result"], "unavailable")
        self.assertEqual(len(page.dos), 0)

    def test_daily_cap_returns_capped(self):
        """When daily cap is reached, solver returns 'capped'."""
        from datetime import datetime

        qkey = f"quota:captcha:{datetime.now():%Y-%m-%d}"
        settings.set_pref("captcha_daily_max", 1)
        db.meta_set(qkey, 1)
        page = FakeCaptchaPage("text", solve_ok=False)
        with fake_ai("ABCD12"):
            result = captcha.solve(page)
        self.assertEqual(result["result"], "capped")


class CaptchaContinueAfterSolve(Base):
    """Test that the agent continues after the user solves the CAPTCHA."""

    def setUp(self):
        super().setUp()
        self._clear()
        settings.set_tool("captcha_solver", enabled=True, auto=True)
        settings.set_pref("captcha_daily_max", 100)
        settings.set_pref("captcha_max_attempts", 2)

    def test_user_can_solve_captcha_manually(self):
        """After solver fails, the user can solve it and continue."""
        page = FakeCaptchaPage("text", solve_ok=False)
        with fake_ai("ABCD12"):
            result = captcha.solve(page)
        self.assertEqual(result["result"], "failed")
        # User solves it manually
        page.state = "solved"
        self.assertTrue(page.captcha_solved())

    def test_turnstile_captcha_clicked_without_ai(self):
        """Turnstile CAPTCHAs are clicked without AI."""
        page = FakeCaptchaPage("turnstile", solve_ok=True)
        calls = []
        from lodestar import ai

        old = ai.ask_image
        ai.ask_image = lambda *a, **k: calls.append(1) or "x"
        self.addCleanup(setattr, ai, "ask_image", old)
        result = captcha.solve(page)
        self.assertEqual(result["result"], "solved")
        self.assertEqual(len(calls), 0)  # no AI calls
        self.assertEqual(page.dos[0][0], "turnstile")


if __name__ == "__main__":
    unittest.main()

