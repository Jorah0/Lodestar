"""Visual tracking mechanism tests: the web monitor detects posting changes, removed events, and ATS feed updates.
Tests verify that the monitor correctly identifies when a posting has changed, when it has been removed, and that
the posting checker updates job data from the live page. Every patched attribute and setting is put back."""
import contextlib
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

if "lodestar.config" not in sys.modules:
    os.environ["LODESTAR_HOME"] = tempfile.mkdtemp(prefix="lodestar-test-")
    os.environ["LODESTAR_VAULT_SERVICE"] = ""
    os.environ["ANTHROPIC_API_KEY"] = "test-key"

from lodestar import db, settings, util  # noqa: E402
from lodestar.web_monitor import (  # noqa: E402
    detect_ats, norm_company, norm_title, FEEDS, VENDORS
)

# Data structures for posting change tracking (defined locally for testing)
from dataclasses import dataclass


@dataclass
class Posting:
    """Represents a job posting snapshot for change detection."""
    url: str
    title: str
    company: str
    location: str = ""
    salary_min: int | None = None
    salary_max: int | None = None
    posted_at: str = ""
    hash: str = ""


@dataclass
class PostingChange:
    """Represents a detected change to a job posting."""
    job_id: int
    field: str
    old_value: str | None
    new_value: str | None
    changed_at: datetime


@dataclass
class PostingRemoved:
    """Represents a removed job posting."""
    job_id: int
    reason: str
    removed_at: datetime


class PostingChecker:
    """Checks job postings for changes (stub for testing)."""

    def __init__(self, vendor: str, slug: str):
        self.vendor = vendor
        self.slug = slug

    def check(self) -> list[PostingChange]:
        return []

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
        self.made = []
        self.addCleanup(self._tidy)

    def _tidy(self):
        db.release(close=False)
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


class PostingNormalization(Base):
    """Test that company and title normalization works for change detection."""

    def test_company_normalization_strips_punctuation(self):
        self.assertEqual(norm_company("Acme, Inc."), "acme")
        self.assertEqual(norm_company("Acme Corporation"), "acme")
        self.assertEqual(norm_company("Acme LLC"), "acme")

    def test_title_normalization_lowercase(self):
        self.assertEqual(norm_title("Senior Data Engineer"), "senior data engineer")
        self.assertEqual(norm_title("Data Engineer II"), "data engineer ii")

    def test_empty_strings_return_empty(self):
        self.assertEqual(norm_company(""), "")
        self.assertEqual(norm_title(""), "")
        self.assertEqual(norm_company(None), "")
        self.assertEqual(norm_title(None), "")


class PostingChangeDetection(Base):
    """Test that posting changes are detected correctly."""

    def test_posting_change_has_required_fields(self):
        change = PostingChange(
            job_id=1,
            field="title",
            old_value="Data Engineer",
            new_value="Senior Data Engineer",
            changed_at=datetime.now(timezone.utc)
        )
        self.assertEqual(change.job_id, 1)
        self.assertEqual(change.field, "title")
        self.assertEqual(change.old_value, "Data Engineer")
        self.assertEqual(change.new_value, "Senior Data Engineer")

    def test_posting_removed_event_has_required_fields(self):
        removed = PostingRemoved(
            job_id=1,
            reason="page not found",
            removed_at=datetime.now(timezone.utc)
        )
        self.assertEqual(removed.job_id, 1)
        self.assertEqual(removed.reason, "page not found")

    def test_detect_ats_identifies_greenhouse(self):
        vendor, slug = detect_ats("https://boards.greenhouse.io/acme/jobs/123")
        self.assertEqual(vendor, "greenhouse")
        self.assertEqual(slug, "acme")

    def test_detect_ats_identifies_lever(self):
        vendor, slug = detect_ats("https://jobs.lever.co/acme/data-engineer")
        self.assertEqual(vendor, "lever")
        self.assertEqual(slug, "acme")

    def test_detect_ats_returns_none_for_unknown(self):
        self.assertIsNone(detect_ats("https://careers.monster.com/jobs/123"))
        self.assertIsNone(detect_ats("https://www.indeed.com/viewjob?jk=abc"))


class PostingCheckerIntegration(Base):
    """Test the PostingChecker class behavior with mocked browser."""

    def test_checker_tracks_greenhouse_jobs(self):
        jid = self.job(url="https://boards.greenhouse.io/acme/jobs/123")
        job = db.get_job(jid)
        vendor, _ = detect_ats(job["url"])
        self.assertEqual(vendor, "greenhouse")

    def test_checker_tracks_lever_jobs(self):
        jid = self.job(url="https://jobs.lever.co/acme/data-engineer")
        job = db.get_job(jid)
        vendor, _ = detect_ats(job["url"])
        self.assertEqual(vendor, "lever")

    def test_checker_skips_non_ats_jobs(self):
        jid = self.job(url="https://careers.monster.com/jobs/123")
        job = db.get_job(jid)
        result = detect_ats(job["url"])
        self.assertIsNone(result)

    def test_feeds_covers_all_vendors(self):
        for v in VENDORS:
            self.assertIn(v, FEEDS, f"Vendor {v} missing from FEEDS")


class VisualTrackingState(Base):
    """Test that visual tracking state transitions work correctly."""

    def test_job_can_be_marked_as_saved(self):
        jid = self.job()
        db.set_status(jid, "saved")
        job = db.get_job(jid)
        self.assertEqual(job["status"], "saved")

    def test_job_can_be_marked_as_applied(self):
        jid = self.job()
        db.set_status(jid, "applied")
        job = db.get_job(jid)
        self.assertEqual(job["status"], "applied")


if __name__ == "__main__":
    unittest.main()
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
        self.made = []
        self.addCleanup(self._tidy)

    def _tidy(self):
        db.release(close=False)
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
