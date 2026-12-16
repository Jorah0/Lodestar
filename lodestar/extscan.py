"""Background board scan through the paired browser extension: LinkedIn, Indeed, Glassdoor, ZipRecruiter, SimplyHired.

Lodestar itself still never fetches these sites (apply_agent.forbidden, web_monitor.no_fetch). With pref `ext_scan` on,
the extension's background worker asks `due()` every half hour for the search pages to read (each board at most once
per a random 7 h 38 m - 8 h 22 m, drawn afresh after every read), opens each in your own
browser (your sign-ins), reads the visible job cards (extension/scan.js: read only, never a click) and hands them to
`ingest()`, which stores them in All jobs. A sign-in wall or a CAPTCHA backs that board off for a day: the scan never
signs in, never solves anything, never retries harder."""
import json
import random
import threading
import time
from urllib.parse import urlencode, urlsplit

from . import db, settings, util

HOSTS = {"LinkedIn": "linkedin.com", "Indeed": "indeed.com", "Glassdoor": "glassdoor.com",
         "ZipRecruiter": "ziprecruiter.com", "SimplyHired": "simplyhired.com"}  # = manifest host_permissions
SITES = tuple(HOSTS)
PER_SITE = 3  # search pages per board per run (your first saved searches)
MAX_ROWS = 100
BACKOFF = 24 * 3600  # a sign-in wall or CAPTCHA: that board rests a day
SCAN_GAP = (7 * 3600 + 38 * 60, 8 * 3600 + 22 * 60)  # seconds between reads of one board, drawn per read: no fixed rhythm
_LOCK = threading.RLock()  # two paired browsers, or a due() beside an ingest(): one meta read-modify-write at a time


class Bad(ValueError):
    """A page the scan may not report (not a known board's page): 400."""


class Off(Exception):
    """The pref was switched off mid-run: 409, and the worker stops."""


def search_url(site: str, q: str, loc: str = "") -> str:
    """The board's own search page. ponytail: twin of app.js siteSearchUrl (no level); change both together."""
    qs = lambda o: urlencode({k: v for k, v in o.items() if v})  # noqa: E731
    if site == "LinkedIn":
        return "https://www.linkedin.com/jobs/search/?" + qs({"keywords": q, "location": loc,
                                                              "f_WT": "2" if "remote" in loc.lower() else ""})
    if site == "Indeed":
        return "https://www.indeed.com/jobs?" + qs({"q": q, "l": loc})
    if site == "Glassdoor":
        return "https://www.glassdoor.com/Job/jobs.htm?" + qs({"sc.keyword": q, "locKeyword": loc})
    if site == "ZipRecruiter":
        return "https://www.ziprecruiter.com/jobs-search?" + qs({"search": q, "location": loc})
    return "https://www.simplyhired.com/search?" + qs({"q": q, "l": loc})


def _meta(site: str) -> dict:
    row = db.con().execute("SELECT value FROM meta WHERE key=?", (f"extscan:{site}",)).fetchone()
    try:
        return json.loads(row[0]) if row else {}
    except ValueError:
        return {}


def _set(site: str, **kw) -> None:
    with _LOCK:
        c = db.con()
        c.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (f"extscan:{site}", json.dumps(_meta(site) | kw)))
        c.commit()


def _searches() -> list[tuple[str, str]]:
    out = []
    for w in db.watches():
        if w["url"].startswith("search:") and (q := w["url"][7:].strip()):
            out.append((q, str(db.watch_filters(w).get("location") or "").strip()))
    return list(dict.fromkeys(out))[:PER_SITE]


def due(now: float | None = None) -> dict:
    """{urls: [{site, url}], note}: the search pages to read now. A board handed out is not due again for a random
    SCAN_GAP drawn at hand-out (a lost run waits too: never a burst)."""
    now = time.time() if now is None else now
    if not settings.pref("ext_scan"):
        return {"urls": [], "note": "Background scan is off (Setup > Preferences)."}
    searches = _searches()
    if not searches:
        return {"urls": [], "note": "Save a search as a watch (Jobs tab) for the scan to read."}
    urls = []
    with _LOCK:
        for site in SITES:
            m = _meta(site)
            if now < max(m.get("next", m.get("last", 0) + SCAN_GAP[0]), m.get("rest_until", 0)):  # older rows: last only
                continue
            _set(site, last=now, next=now + random.uniform(*SCAN_GAP))
            urls += [{"site": site, "url": search_url(site, q, loc)} for q, loc in searches]
    return {"urls": urls, "note": ""}


def _on(site: str, url) -> bool:
    """An https link whose registrable domain is exactly the board's (indeed.evil.xyz is not Indeed)."""
    u = str(url or "")
    try:
        parts = urlsplit(u)
    except ValueError:
        return False
    return len(u) <= 600 and parts.scheme == "https" and util.registrable(parts.hostname or "") == HOSTS[site]


def ingest(p: dict, now: float | None = None) -> dict:
    """What the extension read on one search page: {site, url, rows: [{title, company, location, url}], blocked}.
    Only links on that board are kept; a blocked page (sign-in wall, CAPTCHA) stores nothing and rests the board."""
    site = p.get("site")
    if site not in SITES or not _on(site, p.get("url")):
        raise Bad("not a scan page of a known job board")
    if not settings.pref("ext_scan"):
        raise Off("Background scan is off (Setup > Preferences).")
    if blocked := p.get("blocked"):
        now = time.time() if now is None else now
        first = _meta(site).get("rest_until", 0) < now
        _set(site, rest_until=now + BACKOFF)
        if first:
            what = "a sign-in page" if blocked == "login" else "a CAPTCHA / check page"
            util.notify(f"Background scan: {site} showed {what}; Lodestar leaves {site} alone for a day. "
                        f"Open {site} yourself if you want to sign in.")
        return {"stored": 0, "rested": True}
    rows = []
    for r in (p.get("rows") if isinstance(p.get("rows"), list) else [])[:MAX_ROWS]:
        if not isinstance(r, dict) or not _on(site, r.get("url")):
            continue
        title = " ".join(str(r.get("title") or "").split())[:300]
        if title:
            rows.append({"title": title, "company": " ".join(str(r.get("company") or "").split())[:200],
                         "location": " ".join(str(r.get("location") or "").split())[:200],
                         "url": str(r["url"]), "source": f"{site} (extension)", "desc": ""})
    if rows:
        from .web_monitor import annotate

        annotate(rows)
    _set(site, stored=len(rows))
    return {"stored": len(rows), "rested": False}
