"""Multi-site application flow tests: the apply agent handles different ATS platforms (Greenhouse, Lever, Ashby,
SmartRecruiters, etc.), validates ATS detection, tests cross-site deduplication, and verifies the agent respects per-site
daily caps and auto-ATS allowlists. Every patched attribute and setting is put back."""
import contextlib
import os
import sys
import tempfile
import unittest

if "lodestar.config" not in sys.modules:
    os.environ["LODESTAR_HOME"] = tempfile.mkdtemp(prefix="lodestar-test-")
    os.environ["LODESTAR_VAULT_SERVICE"] = ""
    os.environ["ANTHROPIC_API_KEY"] = "test-key"

from lodestar import apply_agent, apply_ats, db, settings, util  # noqa: E402
from lodestar.web_monitor import detect_ats, FEEDS, VENDORS  # noqa: E402

PROF = ("# Jane Doe\nJane Doe | Austin, TX | jane@example.com | 512-555-0100\n## Summary\nData engineer.\n## Skills\n"
        "Python, SQL\n## Experience\n### Senior Data Engineer - Globex (2019-01 - Present)\n- Built pipelines\n"
        "## Education\nBS Computer Science\n\n## Preferences\nSalary floor: $123,456\n")


@contextlib.contextmanager
def patched(obj, **kw):
    old = {k: getattr(obj, k) for k in kw}
    for k, v in kw.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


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
        apply_agent.STOP.unlink(missing_ok=True)
        apply_agent._EVENT.clear()
        apply_agent._OWNED.clear()
        self.made = []
        self.addCleanup(self._tidy)

    def _tidy(self):
        db.release(close=False)
        apply_agent.STOP.unlink(missing_ok=True)
        apply_agent._EVENT.clear()
        for jid in self.made:
            with contextlib.suppress(SystemExit):
                db.delete_job(jid)
        db.con().commit()

    N = [0]

    def job(self, company="Acme Robotics", url=None, **fields):
        self.N[0] += 1
        jid = db.add_job(
            company, "Data Engineer", url or f"https://boards.greenhouse.io/acme/jobs/{self.N[0]}",
            "Python SQL", None, **fields
        )
        self.made.append(jid)
        return jid


class ATSDetection(Base):
    """Test ATS detection for multi-site support."""

    def test_greenhouse_urls_detected(self):
        for url in (
            "https://boards.greenhouse.io/acme",
            "https://job-boards.greenhouse.io/acme/jobs/123",
            "greenhouse:acme",
        ):
            vendor, slug = detect_ats(url)
            self.assertEqual(vendor, "greenhouse", f"Failed for {url}")
            self.assertEqual(slug, "acme", f"Failed for {url}")

    def test_lever_urls_detected(self):
        for url in (
            "https://jobs.lever.co/acme",
            "lever:acme",
        ):
            vendor, slug = detect_ats(url)
            self.assertEqual(vendor, "lever", f"Failed for {url}")

    def test_ashby_urls_detected(self):
        for url in (
            "https://jobs.ashbyhq.com/acme",
            "ashby:acme",
        ):
            vendor, slug = detect_ats(url)
            self.assertEqual(vendor, "ashby", f"Failed for {url}")

    def test_smartrecruiters_urls_detected(self):
        for url in (
            "https://jobs.smartrecruiters.com/acme/123456",
            "smartrecruiters:acme",
        ):
            vendor, slug = detect_ats(url)
            self.assertEqual(vendor, "smartrecruiters", f"Failed for {url}")

    def test_recruitee_subdomain_detected(self):
        vendor, slug = detect_ats("https://acme.recruitee.com/")
        self.assertEqual(vendor, "recruitee")
        self.assertEqual(slug, "acme")

    def test_personio_subdomain_detected(self):
        vendor, slug = detect_ats("https://acme.jobs.personio.de/")
        self.assertEqual(vendor, "personio")
        self.assertEqual(slug, "acme")

    def test_unknown_url_returns_none(self):
        self.assertIsNone(detect_ats("https://careers.monster.com/jobs"))
        self.assertIsNone(detect_ats("https://www.indeed.com/viewjob"))
        self.assertIsNone(detect_ats("not-a-url"))

    def test_feeds_dict_covers_all_vendors(self):
        """Every vendor in VENDORS has a feed URL template."""
        for v in VENDORS:
            self.assertIn(v, FEEDS, f"Vendor {v} missing from FEEDS")

    def test_ats_of_returns_vendor_for_known_hosts(self):
        self.assertEqual(apply_ats.ats_of("boards.greenhouse.io"), "greenhouse")
        self.assertEqual(apply_ats.ats_of("jobs.lever.co"), "lever")
        self.assertEqual(apply_ats.ats_of("jobs.ashbyhq.com"), "ashby")
        self.assertIsNone(apply_ats.ats_of("careers.monster.com"))


class PerSiteDailyCap(Base):
    """Test per-site daily application limits."""

    def test_site_key_normalizes_greenhouse_hosts(self):
        self.assertEqual(apply_agent.site_key("https://boards.greenhouse.io/acme"), "greenhouse")
        self.assertEqual(apply_agent.site_key("https://job-boards.greenhouse.io/acme"), "greenhouse")

    def test_site_key_returns_vendor_for_lever(self):
        self.assertEqual(apply_agent.site_key("https://jobs.lever.co/acme"), "lever")

    def test_site_key_returns_host_for_unknown_ats(self):
        self.assertEqual(apply_agent.site_key("https://careers.acme.example/apply"), "careers.acme.example")

    def test_site_daily_cap_refuses_over_limit(self):
        jid = self.job(url="https://boards.greenhouse.io/acme/apply")
        settings.set_pref("apply_agent_site_daily_cap", 1)
        with patched(apply_agent, _site_today=lambda site: 1):
            results = apply_agent.enqueue([jid], "stop", start=False)
        self.assertIn("error", results[0])
        self.assertIn("applications started today", results[0]["error"])

    def test_site_daily_cap_allows_under_limit(self):
        jid = self.job(url="https://boards.greenhouse.io/acme/apply")
        settings.set_pref("apply_agent_site_daily_cap", 5)
        with patched(apply_agent, _site_today=lambda site: 0):
            results = apply_agent.enqueue([jid], "stop", start=False)
        self.assertIn("run_id", results[0])


class AutoATSAllowlist(Base):
    """Test that auto mode respects the ATS allowlist preference."""

    def test_auto_blocked_when_ats_not_in_allowlist(self):
        jid = self.job(url="https://boards.greenhouse.io/acme/apply")
        settings.set_tool("apply_agent", enabled=True, auto=True)
        settings.set_pref("apply_agent_auto_ats", "lever")
        db.update_job(jid, fit_score=95)
        for _ in range(2):
            rid = db.add_run(self.job(company="Seed Co", url="https://jobs.lever.co/seed/apply"), "review")
            db.update_run(rid, state="confirmed", ats="greenhouse", submitted_by="approved")
        mode, reasons = apply_agent.effective_mode(db.get_job(jid), "greenhouse", "auto")
        self.assertEqual(mode, "review")
        self.assertTrue(any("not on your list" in r for r in reasons))

    def test_auto_allowed_when_ats_in_allowlist(self):
        jid = self.job(url="https://boards.greenhouse.io/acme/apply")
        settings.set_tool("apply_agent", enabled=True, auto=True)
        settings.set_pref("apply_agent_auto_ats", "greenhouse")
        db.update_job(jid, fit_score=95)
        for _ in range(2):
            rid = db.add_run(self.job(company="Seed Co", url="https://boards.greenhouse.io/seed/apply"), "review")
            db.update_run(rid, state="confirmed", ats="greenhouse", submitted_by="approved")
        mode, reasons = apply_agent.effective_mode(db.get_job(jid), "greenhouse", "auto")
        self.assertEqual(mode, "auto")
        self.assertEqual(reasons, [])


class CrossSiteDeduplication(Base):
    """Test that the same role on different sites is not applied twice."""

    def test_same_role_different_sites_blocked(self):
        first = self.job(company="Acme", url="https://boards.greenhouse.io/acme/jobs/1")
        db.set_status(first, "applied")
        second = self.job(company="Acme", url="https://jobs.lever.co/acme/jobs/2")
        why = apply_agent.already_submitted(second)
        self.assertIsNotNone(why)

    def test_same_role_different_status_not_blocked(self):
        first = self.job(company="Acme", url="https://boards.greenhouse.io/acme/jobs/1")
        db.set_status(first, "saved")
        second = self.job(company="Acme", url="https://jobs.lever.co/acme/jobs/2")
        why = apply_agent.already_submitted(second)
        self.assertIsNone(why)


class MultiSiteFlow(Base):
    """Integration: queue jobs on different ATS platforms and verify isolation."""

    def test_runs_on_different_sites_are_independent(self):
        gh_job = self.job(company="GH Co", url="https://boards.greenhouse.io/ghco/apply")
        lv_job = self.job(company="Lever Co", url="https://jobs.lever.co/lvco/apply")
        settings.set_pref("apply_agent_site_daily_cap", 10)
        results = apply_agent.enqueue([gh_job, lv_job], "stop", start=False)
        self.assertEqual(len(results), 2)
        self.assertIn("run_id", results[0])
        self.assertIn("run_id", results[1])
        run1 = db.get_run(results[0]["run_id"])
        run2 = db.get_run(results[1]["run_id"])
        self.assertEqual(run1["ats"], "greenhouse")
        self.assertEqual(run2["ats"], "lever")


if __name__ == "__main__":
    unittest.main()
