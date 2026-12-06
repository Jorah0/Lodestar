"""Tests for pipeline_analytics.py: stage metrics, apply run stats, bottleneck detection,
and remediation recommendations. Uses a temp database with seeded test data."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

if "lodestar.config" not in sys.modules:
    os.environ["LODESTAR_HOME"] = tempfile.mkdtemp(prefix="lodestar-test-pipeline-analytics-")
    os.environ["LODESTAR_VAULT_SERVICE"] = ""

from lodestar import db, pipeline_analytics  # noqa: E402


class TestPipelineAnalytics(unittest.TestCase):
    """Test the pipeline analytics module with seeded test data."""

    @classmethod
    def setUpClass(cls):
        """Set up a test database with realistic pipeline data."""
        cls.conn = db.con()
        cls.conn.execute("PRAGMA journal_mode=WAL")
        cls._seed_jobs()
        cls._seed_apply_runs()
        cls._seed_questions()
        db.con().commit()

    @classmethod
    def _seed_jobs(cls):
        """Seed 30 jobs across pipeline stages."""
        now = datetime.now(timezone.utc)
        jobs = [
            # 10 jobs at 'applied' stage
            {"id": i, "title": f"Engineer {i}", "company": f"Company{i}", "status": "applied",
             "url": f"https://example.com/{i}", "jd": "JD text", "notes": "",
             "created_at": (now - timedelta(days=30 - i)).strftime("%Y-%m-%d %H:%M:%S"),
             "applied_at": (now - timedelta(days=25 - i)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": (now - timedelta(days=25 - i)).strftime("%Y-%m-%d %H:%M:%S"),
             "fit_score": 60 + i, "fit_applied": 60 + i, "resume_hash": f"hash{i}", "source": "board"}
            for i in range(1, 11)
        ]
        # 8 jobs at 'screening' stage
        jobs.extend([
            {"id": i, "title": f"Engineer {i}", "company": f"Company{i}", "status": "screening",
             "url": f"https://example.com/{i}", "jd": "JD text", "notes": "",
             "created_at": (now - timedelta(days=25)).strftime("%Y-%m-%d %H:%M:%S"),
             "applied_at": (now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": (now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S"),
             "fit_score": 70, "fit_applied": 70, "resume_hash": f"hash{i}", "source": "board"}
            for i in range(11, 19)
        ])
        # 5 jobs at 'interview' stage
        jobs.extend([
            {"id": i, "title": f"Engineer {i}", "company": f"Company{i}", "status": "interview",
             "url": f"https://example.com/{i}", "jd": "JD text", "notes": "",
             "created_at": (now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S"),
             "applied_at": (now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": (now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S"),
             "fit_score": 80, "fit_applied": 80, "resume_hash": f"hash{i}", "source": "referral"}
            for i in range(19, 24)
        ])
        # 3 jobs at 'offer' stage
        jobs.extend([
            {"id": i, "title": f"Engineer {i}", "company": f"Company{i}", "status": "offer",
             "url": f"https://example.com/{i}", "jd": "JD text", "notes": "",
             "created_at": (now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S"),
             "applied_at": (now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": (now - timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S"),
             "fit_score": 85, "fit_applied": 85, "resume_hash": f"hash{i}", "source": "referral"}
            for i in range(24, 27)
        ])
        # 2 jobs at 'accepted' stage
        jobs.extend([
            {"id": i, "title": f"Engineer {i}", "company": f"Company{i}", "status": "accepted",
             "url": f"https://example.com/{i}", "jd": "JD text", "notes": "",
             "created_at": (now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S"),
             "applied_at": (now - timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
             "fit_score": 90, "fit_applied": 90, "resume_hash": f"hash{i}", "source": "referral"}
            for i in range(27, 29)
        ])
        # 2 rejected jobs
        jobs.extend([
            {"id": i, "title": f"Engineer {i}", "company": f"Company{i}", "status": "rejected",
             "url": f"https://example.com/{i}", "jd": "JD text", "notes": "",
             "created_at": (now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S"),
             "applied_at": (now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": (now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S"),
             "fit_score": 50, "fit_applied": 50, "resume_hash": f"hash{i}", "source": "board"}
            for i in range(29, 31)
        ])

        for j in jobs:
            cls.conn.execute(
                "INSERT OR REPLACE INTO jobs(id, title, company, status, url, jd, notes, "
                "created_at, applied_at, updated_at, fit_score, fit_applied, resume_hash, source) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (j["id"], j["title"], j["company"], j["status"], j["url"], j["jd"], j["notes"],
                 j["created_at"], j["applied_at"], j["updated_at"],
                 j["fit_score"], j["fit_applied"], j["resume_hash"], j["source"])
            )

    @classmethod
    def _seed_apply_runs(cls):
        """Seed apply_runs with various outcomes."""
        now = datetime.now(timezone.utc)
        runs = [
            # 15 confirmed runs
            {"id": i, "job_id": i, "state": "confirmed", "mode": "stop", "ats": "greenhouse",
             "plan": json.dumps([{"page": 1}, {"page": 2}]), "error": None,
             "created_at": (now - timedelta(days=25)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": (now - timedelta(days=24)).strftime("%Y-%m-%d %H:%M:%S"),
             "submitted_by": "approved"}
            for i in range(1, 16)
        ]
        # 5 failed runs with CAPTCHA
        runs.extend([
            {"id": i, "job_id": i, "state": "failed", "mode": "stop", "ats": "greenhouse",
             "plan": "[]", "error": "CAPTCHA check failed",
             "created_at": (now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": (now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S"),
             "submitted_by": None}
            for i in range(16, 21)
        ])
        # 3 stopped runs
        runs.extend([
            {"id": i, "job_id": i, "state": "stopped", "mode": "review", "ats": "lever",
             "plan": "[]", "error": "User stopped the run",
             "created_at": (now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S"),
             "updated_at": (now - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S"),
             "submitted_by": None}
            for i in range(21, 24)
        ])

        for r in runs:
            cls.conn.execute(
                "INSERT OR REPLACE INTO apply_runs(id, job_id, state, mode, ats, plan, error, "
                "created_at, updated_at, submitted_by) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (r["id"], r["job_id"], r["state"], r["mode"], r["ats"],
                 r["plan"], r["error"], r["created_at"], r["updated_at"], r["submitted_by"])
            )

    @classmethod
    def _seed_questions(cls):
        """Seed questions table."""
        cls.conn.execute(
            "INSERT OR IGNORE INTO questions(id, key, text, kind, status, job_id) "
            "VALUES(1, 'q1', 'Describe experience', 'text', 'answered', 1)"
        )
        cls.conn.execute(
            "INSERT OR IGNORE INTO questions(id, key, text, kind, status, job_id) "
            "VALUES(2, 'q2', 'Work authorization', 'eligibility', 'answered', 2)"
        )
        cls.conn.execute(
            "INSERT OR IGNORE INTO questions(id, key, text, kind, status, job_id) "
            "VALUES(3, 'q3', 'Salary expectations', 'salary', 'open', 3)"
        )

    def test_stage_metrics_returns_all_stages(self):
        """stage_metrics returns metrics for every stage in STAGE_ORDER."""
        metrics = pipeline_analytics.stage_metrics()
        for stage in db.STAGE_ORDER:
            self.assertIn(stage, metrics)
            self.assertIn("reached", metrics[stage])
            self.assertIn("advanced", metrics[stage])
            self.assertIn("conversion", metrics[stage])

    def test_stage_metrics_conversion_rates(self):
        """Conversion rates are between 0 and 1 when data exists."""
        metrics = pipeline_analytics.stage_metrics()
        for stage, m in metrics.items():
            if m["conversion"] is not None:
                self.assertGreaterEqual(m["conversion"], 0)
                self.assertLessEqual(m["conversion"], 1)

    def test_apply_run_stats_returns_expected_keys(self):
        """apply_run_stats returns all expected keys."""
        stats = pipeline_analytics.apply_run_stats(days=30)
        expected_keys = [
            "total_runs", "confirmed", "failed", "stopped", "unknown",
            "success_rate", "failure_by_reason", "by_ats", "by_mode",
            "avg_pages_per_run", "median_run_seconds"
        ]
        for key in expected_keys:
            self.assertIn(key, stats)

    def test_apply_run_stats_counts(self):
        """Apply run stats counts match seeded data."""
        stats = pipeline_analytics.apply_run_stats(days=30)
        self.assertEqual(stats["confirmed"], 15)
        self.assertEqual(stats["failed"], 5)
        self.assertEqual(stats["stopped"], 3)
        self.assertEqual(stats["total_runs"], 23)

    def test_apply_run_stats_success_rate(self):
        """Success rate is correctly calculated."""
        stats = pipeline_analytics.apply_run_stats(days=30)
        expected_rate = round(15 / 23, 2)
        self.assertEqual(stats["success_rate"], expected_rate)

    def test_classify_failure_captcha(self):
        """CAPTCHA errors are classified correctly."""
        self.assertEqual(pipeline_analytics._classify_failure("CAPTCHA check failed"), "captcha")
        self.assertEqual(pipeline_analytics._classify_failure("recaptcha blocked"), "captcha")

    def test_classify_failure_timeout(self):
        """Timeout errors are classified correctly."""
        self.assertEqual(pipeline_analytics._classify_failure("form timeout exceeded"), "timeout")

    def test_classify_failure_forbidden(self):
        """Forbidden site errors are classified correctly."""
        self.assertEqual(pipeline_analytics._classify_failure("LinkedIn is forbidden"), "forbidden")

    def test_classify_failure_other(self):
        """Unknown errors default to 'other'."""
        self.assertEqual(pipeline_analytics._classify_failure("something went wrong"), "other")
        self.assertEqual(pipeline_analytics._classify_failure(""), "other")

    def test_detect_bottlenecks_returns_list(self):
        """detect_bottlenecks returns a list."""
        bottlenecks = pipeline_analytics.detect_bottlenecks()
        self.assertIsInstance(bottlenecks, list)

    def test_detect_bottlenecks_has_required_fields(self):
        """Each bottleneck has required fields."""
        bottlenecks = pipeline_analytics.detect_bottlenecks()
        for b in bottlenecks:
            self.assertIn("stage", b)
            self.assertIn("type", b)
            self.assertIn("severity", b)
            self.assertIn("detail", b)

    def test_get_recommendations_returns_list(self):
        """get_recommendations returns a list."""
        recs = pipeline_analytics.get_recommendations()
        self.assertIsInstance(recs, list)

    def test_get_recommendations_has_required_fields(self):
        """Each recommendation has required fields."""
        recs = pipeline_analytics.get_recommendations()
        for r in recs:
            self.assertIn("priority", r)
            self.assertIn("category", r)
            self.assertIn("title", r)
            self.assertIn("detail", r)
            self.assertIn("impact", r)
            self.assertIn("effort", r)

    def test_pipeline_report_returns_all_sections(self):
        """pipeline_report returns all expected sections."""
        report = pipeline_analytics.pipeline_report(days=30)
        for section in ["overview", "stages", "apply_runs", "bottlenecks",
                        "recommendations", "rejection_analysis", "compliance"]:
            self.assertIn(section, report)

    def test_generate_baseline_returns_simulated_data(self):
        """generate_baseline returns valid simulated data."""
        baseline = pipeline_analytics.generate_baseline(job_count=50)
        self.assertTrue(baseline["_simulated"])
        self.assertEqual(baseline["_job_count"], 50)
        self.assertIn("overview", baseline)
        self.assertIn("stages", baseline)

    def test_median_helper(self):
        """_median calculates correctly."""
        self.assertEqual(pipeline_analytics._median([1, 2, 3]), 2)
        self.assertEqual(pipeline_analytics._median([1, 2, 3, 4]), 2.5)
        self.assertIsNone(pipeline_analytics._median([]))


if __name__ == "__main__":
    unittest.main()

