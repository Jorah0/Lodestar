"""Pipeline analytics: stage-by-stage conversion rates, failure analysis, bottleneck detection,
and remediation recommendations.

The pipeline flows:
  saved → applied → screening → interview → offer → accepted
  (rejected / withdrawn are closed states)

Each stage transition has a conversion rate, median time, and failure reasons.
Bottlenecks are stages where conversion drops below threshold or time exceeds median.
"""
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db

# Minimum sample size for statistical significance in rates
MIN_N = 5

# Conversion rate thresholds (below these triggers a bottleneck alert)
CONVERSION_THRESHOLDS = {
    "applied": 0.30,       # 30% of saved jobs should reach applied
    "screening": 0.50,    # 50% of applied should reach screening
    "interview": 0.40,     # 40% of screened should reach interview
    "offer": 0.30,         # 30% of interviewed should reach offer
    "accepted": 0.60,      # 60% of offers should be accepted
}

# Median days thresholds (above these triggers a time bottleneck)
TIME_THRESHOLDS = {
    "applied": 7,          # should apply within 7 days of saving
    "screening": 14,       # screening response within 14 days
    "interview": 10,       # interview scheduled within 10 days of screening
    "offer": 14,           # offer received within 14 days of interview
    "accepted": 7,         # decision within 7 days of offer
}

# Failure reason categories for apply_runs
FAILURE_CATEGORIES = {
    "captcha": "CAPTCHA blocked",
    "timeout": "Form timeout exceeded",
    "forbidden": "Forbidden site (LinkedIn, Indeed, etc.)",
    "already_applied": "Already applied to this job",
    "user_stopped": "User stopped the run",
    "form_error": "Form validation error",
    "login_required": "Login/sign-up required",
    "network": "Network or browser error",
    "other": "Other / unknown",
}


def _days_between(ts_a: str | None, ts_b: str | None) -> float | None:
    """Days between two ISO timestamps, or None if either is missing."""
    if not ts_a or not ts_b:
        return None
    try:
        a = datetime.fromisoformat(ts_a)
        b = datetime.fromisoformat(ts_b)
        return (b - a).total_seconds() / 86400
    except (ValueError, TypeError):
        return None


def _median(values: list[float]) -> float | None:
    """Median of a list of numbers, or None if empty."""
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    if n % 2 == 1:
        return s[n // 2]
    return (s[n // 2 - 1] + s[n // 2]) / 2


# ----------------------------------------------------------------------------- stage metrics
def stage_metrics() -> dict[str, dict[str, Any]]:
    """Per-stage conversion rates, median times, and rejection counts.

    Returns:
        dict keyed by stage name with:
        - reached: jobs that reached this stage
        - advanced: jobs that moved to the next stage
        - conversion: rate of advancement (None if insufficient data)
        - median_days: median days to advance from this stage
        - rejected: jobs rejected from this stage
        - withdrawn: jobs withdrawn from this stage
    """
    stages = {}
    con = db.con()
    all_jobs = con.execute("SELECT id, status, created_at, applied_at, updated_at FROM jobs").fetchall()

    for i, stage in enumerate(db.STAGE_ORDER):
        next_stage = db.STAGE_ORDER[i + 1] if i < len(db.STAGE_ORDER) - 1 else None

        # Jobs that reached this stage (at this stage or past it)
        later_stages = db.STAGE_ORDER[i:]
        reached_jobs = [j for j in all_jobs if j["status"] in later_stages]
        reached = len(reached_jobs)

        # Jobs that advanced to next stage (or past it)
        if next_stage:
            later_for_advance = db.STAGE_ORDER[i + 1:]
            advanced_jobs = [j for j in all_jobs if j["status"] in later_for_advance]
        else:
            advanced_jobs = reached_jobs
        advanced = len(advanced_jobs)

        # Conversion rate
        conversion = round(advanced / reached, 2) if reached >= MIN_N else None

        # Median days to advance
        durations = []
        for j in reached_jobs:
            entry_ts = j["applied_at"] or j["created_at"]
            if entry_ts:
                if j["status"] == stage:
                    d = _days_between(entry_ts, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
                else:
                    d = _days_between(entry_ts, j["updated_at"])
                if d is not None:
                    durations.append(d)

        median_days = round(_median(durations), 1) if durations else None

        # Rejections and withdrawals from this stage
        reached_ids = {j["id"] for j in reached_jobs}
        rejected = sum(1 for j in all_jobs if j["status"] == "rejected" and j["id"] in reached_ids)
        withdrawn = sum(1 for j in all_jobs if j["status"] == "withdrawn" and j["id"] in reached_ids)

        stages[stage] = {
            "reached": reached,
            "advanced": advanced,
            "conversion": conversion,
            "median_days": median_days,
            "rejected": rejected,
            "withdrawn": withdrawn,
        }

    return stages


# ----------------------------------------------------------------------------- apply run analytics
def apply_run_stats(days: int = 30) -> dict[str, Any]:
    """Apply agent run statistics over the last N days.

    Returns:
        dict with:
        - total_runs: total apply attempts
        - confirmed: successful submissions
        - failed: failed runs
        - stopped: user-stopped runs
        - unknown: runs with unclear outcome
        - success_rate: confirmed / total
        - failure_by_reason: breakdown of failure reasons
        - by_ats: stats grouped by ATS platform
        - by_mode: stats grouped by run mode (stop/review/auto)
        - avg_pages_per_run: average pages filled per successful run
        - median_run_seconds: median time for completed runs
    """
    con = db.con()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

    runs = con.execute(
        "SELECT * FROM apply_runs WHERE created_at >= ? ORDER BY id", (cutoff,)
    ).fetchall()

    if not runs:
        return {
            "total_runs": 0, "confirmed": 0, "failed": 0, "stopped": 0, "unknown": 0,
            "success_rate": None, "failure_by_reason": {}, "by_ats": {}, "by_mode": {},
            "avg_pages_per_run": None, "median_run_seconds": None,
        }

    total = len(runs)
    confirmed = sum(1 for r in runs if r["state"] == "confirmed")
    failed = sum(1 for r in runs if r["state"] == "failed")
    stopped = sum(1 for r in runs if r["state"] == "stopped")
    unknown = sum(1 for r in runs if r["state"] == "unknown")

    success_rate = round(confirmed / total, 2) if total > 0 else None

    # Failure reason breakdown
    failure_reasons: dict[str, int] = defaultdict(int)
    for r in runs:
        if r["state"] in ("failed", "stopped"):
            error = (r["error"] or "").lower()
            reason = _classify_failure(error)
            failure_reasons[reason] += 1

    # By ATS platform
    by_ats: dict[str, dict] = defaultdict(lambda: {"total": 0, "confirmed": 0, "failed": 0})
    for r in runs:
        ats = r["ats"] or "unknown"
        by_ats[ats]["total"] += 1
        if r["state"] == "confirmed":
            by_ats[ats]["confirmed"] += 1
        elif r["state"] == "failed":
            by_ats[ats]["failed"] += 1

    by_ats_out = {}
    for ats, counts in by_ats.items():
        by_ats_out[ats] = {
            **counts,
            "success_rate": round(counts["confirmed"] / counts["total"], 2) if counts["total"] > 0 else None,
        }

    # By mode
    by_mode: dict[str, dict] = defaultdict(lambda: {"total": 0, "confirmed": 0, "failed": 0})
    for r in runs:
        mode = r["mode"] or "unknown"
        by_mode[mode]["total"] += 1
        if r["state"] == "confirmed":
            by_mode[mode]["confirmed"] += 1
        elif r["state"] == "failed":
            by_mode[mode]["failed"] += 1

    by_mode_out = {}
    for mode, counts in by_mode.items():
        by_mode_out[mode] = {
            **counts,
            "success_rate": round(counts["confirmed"] / counts["total"], 2) if counts["total"] > 0 else None,
        }

    # Average pages per confirmed run
    page_counts = []
    for r in runs:
        if r["state"] == "confirmed" and r["plan"]:
            try:
                plan = json.loads(r["plan"]) if isinstance(r["plan"], str) else r["plan"]
                if isinstance(plan, list):
                    page_counts.append(len(plan))
            except (json.JSONDecodeError, TypeError):
                pass

    avg_pages = round(sum(page_counts) / len(page_counts), 1) if page_counts else None

    # Median run duration (for completed runs)
    durations = []
    for r in runs:
        if r["state"] in ("confirmed", "failed", "stopped") and r["created_at"] and r["updated_at"]:
            try:
                created = datetime.fromisoformat(r["created_at"])
                updated = datetime.fromisoformat(r["updated_at"])
                durations.append((updated - created).total_seconds())
            except (ValueError, TypeError):
                pass

    median_seconds = round(_median(durations), 0) if durations else None

    return {
        "total_runs": total,
        "confirmed": confirmed,
        "failed": failed,
        "stopped": stopped,
        "unknown": unknown,
        "success_rate": success_rate,
        "failure_by_reason": dict(failure_reasons),
        "by_ats": by_ats_out,
        "by_mode": by_mode_out,
        "avg_pages_per_run": avg_pages,
        "median_run_seconds": median_seconds,
    }


def _classify_failure(error: str) -> str:
    """Classify an apply run error into a known category."""
    if not error:
        return "other"
    e = error.lower()
    if "captcha" in e or "recaptcha" in e or "check" in e:
        return "captcha"
    if "timeout" in e or "took over" in e or "time" in e:
        return "timeout"
    if "forbidden" in e or "linkedin" in e or "indeed" in e or "glassdoor" in e:
        return "forbidden"
    if "already applied" in e:
        return "already_applied"
    if "stopped" in e or "stop" in e:
        return "user_stopped"
    if "error" in e or "validation" in e or "fix it" in e:
        return "form_error"
    if "login" in e or "sign" in e or "account" in e:
        return "login_required"
    if "network" in e or "browser" in e or "connection" in e or "refused" in e:
        return "network"
    return "other"


# ----------------------------------------------------------------------------- bottleneck detection
def detect_bottlenecks() -> list[dict[str, Any]]:
    """Identify pipeline bottlenecks where conversion or time exceeds thresholds.

    Returns:
        list of bottleneck dicts with:
        - stage: the stage name
        - type: 'conversion' or 'time'
        - severity: 'high', 'medium', or 'low'
        - detail: human-readable description
        - current_value: the measured value
        - threshold: the threshold value
    """
    bottlenecks = []
    stages = stage_metrics()

    for stage, metrics in stages.items():
        # Check conversion threshold
        threshold = CONVERSION_THRESHOLDS.get(stage)
        if threshold and metrics["conversion"] is not None:
            if metrics["conversion"] < threshold:
                severity = "high" if metrics["conversion"] < threshold * 0.5 else \
                           "medium" if metrics["conversion"] < threshold * 0.75 else "low"
                bottlenecks.append({
                    "stage": stage,
                    "type": "conversion",
                    "severity": severity,
                    "detail": f"Conversion at {stage}: {metrics['conversion']:.0%} "
                              f"(threshold: {threshold:.0%})",
                    "current_value": metrics["conversion"],
                    "threshold": threshold,
                })

        # Check time threshold
        time_threshold = TIME_THRESHOLDS.get(stage)
        if time_threshold and metrics["median_days"] is not None:
            if metrics["median_days"] > time_threshold:
                severity = "high" if metrics["median_days"] > time_threshold * 2 else \
                           "medium" if metrics["median_days"] > time_threshold * 1.5 else "low"
                bottlenecks.append({
                    "stage": stage,
                    "type": "time",
                    "severity": severity,
                    "detail": f"Median time at {stage}: {metrics['median_days']}d "
                              f"(threshold: {time_threshold}d)",
                    "current_value": metrics["median_days"],
                    "threshold": time_threshold,
                })

    # Check apply agent success rate
    run_stats = apply_run_stats()
    if run_stats["success_rate"] is not None and run_stats["success_rate"] < 0.70:
        severity = "high" if run_stats["success_rate"] < 0.40 else \
                   "medium" if run_stats["success_rate"] < 0.55 else "low"
        bottlenecks.append({
            "stage": "apply_agent",
            "type": "conversion",
            "severity": severity,
            "detail": f"Apply agent success rate: {run_stats['success_rate']:.0%} "
                      f"(threshold: 70%)",
            "current_value": run_stats["success_rate"],
            "threshold": 0.70,
        })

    # Sort by severity
    severity_order = {"high": 0, "medium": 1, "low": 2}
    bottlenecks.sort(key=lambda b: severity_order.get(b["severity"], 3))

    return bottlenecks


# ----------------------------------------------------------------------------- remediation recommendations
def get_recommendations(bottlenecks: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Prioritized recommendations to improve pipeline reliability.

    Each recommendation has:
        - priority: 1 (highest) to 5 (lowest)
        - category: the area (fit, apply, timing, compliance, data)
        - title: short description
        - detail: what to do
        - impact: expected improvement
        - effort: low, medium, or high
    """
    if bottlenecks is None:
        bottlenecks = detect_bottlenecks()

    recommendations = []
    seen_categories = set()

    # High-severity bottlenecks get priority 1
    for b in bottlenecks:
        if b["severity"] == "high":
            rec = _make_recommendation(b, priority=1)
            if rec and rec["category"] not in seen_categories:
                recommendations.append(rec)
                seen_categories.add(rec["category"])

    # Medium-severity bottlenecks get priority 2-3
    for b in bottlenecks:
        if b["severity"] == "medium":
            rec = _make_recommendation(b, priority=2)
            if rec and rec["category"] not in seen_categories:
                recommendations.append(rec)
                seen_categories.add(rec["category"])

    # Low-severity bottlenecks get priority 3-4
    for b in bottlenecks:
        if b["severity"] == "low":
            rec = _make_recommendation(b, priority=3)
            if rec and rec["category"] not in seen_categories:
                recommendations.append(rec)
                seen_categories.add(rec["category"])

    # Always include general best practices if not already covered
    general_recs = [
        {
            "priority": 5,
            "category": "data",
            "title": "Track more jobs to improve statistical confidence",
            "detail": "Aim for at least 20 applications to get meaningful conversion rates. "
                      "Below this, rates are noisy and hard to act on.",
            "impact": "Better insight into what works",
            "effort": "low",
        },
        {
            "priority": 5,
            "category": "fit",
            "title": "Review fit score distribution",
            "detail": "If most jobs score below 50, adjust your target roles or upskill. "
                      "If most score above 75, aim higher — you're underselling yourself.",
            "impact": "Better job-target fit",
            "effort": "low",
        },
    ]
    for rec in general_recs:
        if rec["category"] not in seen_categories:
            recommendations.append(rec)
            seen_categories.add(rec["category"])

    recommendations.sort(key=lambda r: r["priority"])
    return recommendations


def _make_recommendation(bottleneck: dict, priority: int) -> dict[str, Any] | None:
    """Convert a bottleneck into a specific recommendation."""
    stage = bottleneck["stage"]
    btype = bottleneck["type"]

    rec_map = {
        ("applied", "conversion"): {
            "category": "fit",
            "title": "Improve application submission rate",
            "detail": "Many saved jobs aren't being applied to. Check: (1) are fit scores too low? "
                      "Raise the min_fit threshold or broaden your search. (2) Is the apply agent "
                      "hitting daily caps? Increase apply_agent_daily_cap in Tools.",
            "impact": "More applications submitted",
            "effort": "low",
        },
        ("screening", "conversion"): {
            "category": "resume",
            "title": "Improve resume-to-JD match",
            "detail": "Applications aren't passing ATS screening. Tailor resumes more aggressively: "
                      "use 'lodestar resume tailor <id>' for each application, check coverage scores "
                      "with 'lodestar resume cover <id>', and address missing keywords.",
            "impact": "More applications pass ATS screening",
            "effort": "medium",
        },
        ("screening", "time"): {
            "category": "timing",
            "title": "Speed up time-to-apply",
            "detail": "Jobs sit in 'saved' too long before applying. Apply within 48h of finding a "
                      "good match. Set up autopilot to auto-apply high-fit jobs.",
            "impact": "Faster applications, better chances before roles fill",
            "effort": "low",
        },
        ("interview", "conversion"): {
            "category": "interview",
            "title": "Improve interview conversion",
            "detail": "Screening passes aren't leading to interviews. Review: (1) are your cover "
                      "letters strong? (2) Do you have warm contacts at target companies? "
                      "(3) Practice with 'lodestar interview prep <id>'.",
            "impact": "More interviews scheduled",
            "effort": "medium",
        },
        ("interview", "time"): {
            "category": "timing",
            "title": "Follow up on screening responses",
            "detail": "Long wait between screening and interview. Set up follow-up reminders: "
                      "'lodestar tools set followup_days=7'. Send polite follow-ups after 5-7 days.",
            "impact": "Faster interview scheduling",
            "effort": "low",
        },
        ("offer", "conversion"): {
            "category": "interview",
            "title": "Improve interview performance",
            "detail": "Interviews aren't converting to offers. Use mock interviews: "
                      "'lodestar interview mock <id>'. Review common questions and prepare STAR "
                      "stories for each competency area.",
            "impact": "More offers from interviews",
            "effort": "high",
        },
        ("accepted", "conversion"): {
            "category": "negotiation",
            "title": "Review offer acceptance rate",
            "detail": "Many offers are being declined or withdrawn. Review: (1) are you targeting "
                      "roles that match your salary expectations? (2) Use market pay data to "
                      "negotiate: 'lodestar comp market <id>'.",
            "impact": "Higher offer acceptance",
            "effort": "low",
        },
        ("apply_agent", "conversion"): {
            "category": "apply",
            "title": "Fix apply agent reliability",
            "detail": "The apply agent is failing too often. Check failure reasons in the run log. "
                      "Common fixes: (1) increase daily CAPTCHA solve cap, (2) add more ATS sites "
                      "to your auto-allowed list, (3) ensure browser profile is fresh.",
            "impact": "More successful automated applications",
            "effort": "medium",
        },
    }

    key = (stage, btype)
    template = rec_map.get(key)
    if not template:
        if btype == "time":
            template = {
                "category": "timing",
                "title": f"Reduce wait time at {stage} stage",
                "detail": f"Jobs are spending too much time at the {stage} stage. "
                          f"Consider setting up follow-up reminders and checking for blockers.",
                "impact": f"Faster progression from {stage}",
                "effort": "low",
            }
        else:
            template = {
                "category": "pipeline",
                "title": f"Improve {stage} conversion rate",
                "detail": f"Conversion at {stage} is below threshold. Review the specific jobs "
                          f"at this stage and identify common blockers.",
                "impact": f"Better {stage} conversion",
                "effort": "medium",
            }

    return {
        "priority": priority,
        **template,
    }


# ----------------------------------------------------------------------------- compliance tracking
def _compliance_stats() -> dict[str, Any]:
    """Stats on eligibility and EEO question handling."""
    con = db.con()

    # Count open questions by kind
    questions = con.execute(
        "SELECT kind, COUNT(*) n FROM questions WHERE status='open' GROUP BY kind"
    ).fetchall()
    open_by_kind = {r["kind"]: r["n"] for r in questions}

    # Count answered questions by kind
    answered = con.execute(
        "SELECT kind, COUNT(*) n FROM questions WHERE status='answered' GROUP BY kind"
    ).fetchall()
    answered_by_kind = {r["kind"]: r["n"] for r in answered}

    # Count dismissed questions
    dismissed = con.execute(
        "SELECT COUNT(*) n FROM questions WHERE status='dismissed'"
    ).fetchone()["n"]

    # Eligibility/EEO questions that were asked (never AI-drafted)
    elig_eeo_asked = open_by_kind.get("eligibility", 0) + open_by_kind.get("eeo", 0)
    elig_eeo_answered = answered_by_kind.get("eligibility", 0) + answered_by_kind.get("eeo", 0)

    return {
        "open_questions_by_kind": open_by_kind,
        "answered_by_kind": answered_by_kind,
        "dismissed": dismissed,
        "eligibility_eeo_pending": elig_eeo_asked,
        "eligibility_eeo_answered": elig_eeo_answered,
    }


# ----------------------------------------------------------------------------- full pipeline report
def pipeline_report(days: int = 30) -> dict[str, Any]:
    """Complete pipeline analytics report.

    Returns:
        dict with:
        - overview: total jobs, applied, response rate, interview rate
        - stages: stage-by-stage metrics
        - apply_runs: apply agent statistics
        - bottlenecks: detected bottlenecks
        - recommendations: prioritized remediation steps
        - rejection_analysis: where rejections happen most
        - compliance: eligibility/EEO question stats
    """
    stats = db.stats()
    stages = stage_metrics()
    runs = apply_run_stats(days)
    bottlenecks = detect_bottlenecks()
    recommendations = get_recommendations(bottlenecks)
    funnel = db.funnel()
    compliance = _compliance_stats()

    return {
        "overview": stats,
        "stages": stages,
        "apply_runs": runs,
        "bottlenecks": bottlenecks,
        "recommendations": recommendations,
        "rejection_analysis": funnel.get("rejected_from", {}),
        "compliance": compliance,
    }


# ----------------------------------------------------------------------------- baseline simulation
def generate_baseline(job_count: int = 50) -> dict[str, Any]:
    """Generate simulated baseline data for demonstration.

    This creates realistic synthetic data based on typical job search patterns.
    Use this when you don't have enough real data yet.

    Returns:
        dict with simulated pipeline metrics
    """
    import random

    random.seed(42)  # reproducible

    # Simulate a realistic pipeline
    stages = {}
    remaining = job_count

    stage_names = ["applied", "screening", "interview", "offer", "accepted"]
    typical_conversions = [0.85, 0.55, 0.45, 0.35, 0.65]
    typical_days = [3, 10, 8, 12, 5]

    for i, (stage, conv, days) in enumerate(zip(stage_names, typical_conversions, typical_days)):
        advanced = int(remaining * conv)
        rejected = int((remaining - advanced) * 0.7)
        withdrawn = remaining - advanced - rejected

        stages[stage] = {
            "reached": remaining,
            "advanced": advanced,
            "conversion": round(advanced / remaining, 2) if remaining > 0 else None,
            "median_days": days,
            "rejected": rejected,
            "withdrawn": max(0, withdrawn),
        }
        remaining = advanced

    # Simulate apply run stats
    run_stats = {
        "total_runs": int(job_count * 0.85),
        "confirmed": int(job_count * 0.70),
        "failed": int(job_count * 0.10),
        "stopped": int(job_count * 0.04),
        "unknown": int(job_count * 0.01),
        "success_rate": 0.82,
        "failure_by_reason": {
            "captcha": 3,
            "timeout": 2,
            "form_error": 2,
            "other": 1,
        },
        "by_ats": {
            "greenhouse": {"total": 20, "confirmed": 18, "failed": 2, "success_rate": 0.90},
            "lever": {"total": 15, "confirmed": 12, "failed": 3, "success_rate": 0.80},
            "workday": {"total": 10, "confirmed": 8, "failed": 2, "success_rate": 0.80},
            "unknown": {"total": 10, "confirmed": 7, "failed": 3, "success_rate": 0.70},
        },
        "by_mode": {
            "stop": {"total": 30, "confirmed": 27, "failed": 3, "success_rate": 0.90},
            "review": {"total": 15, "confirmed": 12, "failed": 3, "success_rate": 0.80},
            "auto": {"total": 10, "confirmed": 8, "failed": 2, "success_rate": 0.80},
        },
        "avg_pages_per_run": 3.5,
        "median_run_seconds": 180,
    }

    return {
        "overview": {
            "counts": {s: stages.get(s, {}).get("reached", 0) for s in stage_names},
            "applied_total": job_count,
            "response_rate": 0.60,
            "interview_rate": 0.25,
        },
        "stages": stages,
        "apply_runs": run_stats,
        "bottlenecks": [],
        "recommendations": [],
        "rejection_analysis": {
            "applied": 5,
            "screening": 8,
            "interview": 3,
        },
        "compliance": {
            "open_questions_by_kind": {"text": 5, "salary": 2},
            "answered_by_kind": {"text": 30, "salary": 10, "eligibility": 5},
            "dismissed": 3,
            "eligibility_eeo_pending": 0,
            "eligibility_eeo_answered": 5,
        },
        "_simulated": True,
        "_job_count": job_count,
    }
