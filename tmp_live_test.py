"""Live test: real ATS board feeds (Greenhouse/Lever/Ashby) + the forbidden-host policy."""
from lodestar import web_monitor, apply_agent, apply_find

print("--- live board feeds")
for v, slugs in [("greenhouse", ["stripe", "gitlab", "airbnb", "roblox", "figma"]),
                 ("lever", ["hotjar", "plaid", "mistral", "circle"]),
                 ("ashby", ["openai", "linear", "ramp", "mistralai"])]:
    for b in slugs:
        try:
            jobs = web_monitor.feed(v, b, b.title())
            print(v, b, len(jobs), "|", jobs[0]["title"][:60] if jobs else "")
        except Exception as e:
            print(v, b, "ERR", str(e)[:90])

print("--- detect_ats")
for u in ["https://boards.greenhouse.io/acme/jobs/123", "https://job-boards.greenhouse.io/acme",
          "https://jobs.lever.co/acme/abc", "https://jobs.ashbyhq.com/acme/xyz",
          "https://acme.wd5.myworkdayjobs.com/en-US/careers/job/x",
          "https://smartrecruiters.com/acme/xyz"]:
    print(web_monitor.detect_ats(u), "<-", u)

print("--- apply_find on a real posting (no AI, read-only)")
job = {"title": "Software Engineer", "company": "Linear", "location": "New York",
       "url": "https://news.ycombinator.com/item?id=00000000", "jd": "", "notes": "", "apply_url": None}
try:
    print(apply_find.find(job, ai=False))
except SystemExit as e:
    print("refused:", str(e)[:300])

print("--- forbidden policy")
for u in ["https://www.linkedin.com/jobs/view/123", "https://in.indeed.com/viewjob?k=1",
          "https://www.glassdoor.co.in/Job/x", "https://www.ziprecruiter.com/jobs",
          "https://www.simplyhired.com/search", "https://lnkd.in/abc",
          "https://boards.greenhouse.io/x", "https://jobs.lever.co/x",
          "https://jobs.ashbyhq.com/x", "https://notlinkedin.com.evil.test/x",
          "https://workday.com", "https://myworkday.com"]:
    print(apply_agent.forbidden(u) or "allowed", "<-", u)
