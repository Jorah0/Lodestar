/* Background scan, page side (injected by background.js into a board's search page it opened): the job cards the page
   shows, as {rows: [{title, company, location, url}], blocked}. Read only: no click, no typing, no navigation, no
   network, no extension storage (test_extension_client). blocked: "login" (a sign-in wall) or "check" (a CAPTCHA /
   bot check) when the page shows no cards: Lodestar then leaves that board alone for a day. */
(() => {
  "use strict";
  const host = location.hostname.replace(/^www\./, "");
  const text = (el) => (el ? (el.innerText || el.textContent || "") : "").replace(/\s+/g, " ").trim();
  const firstLine = (el) => ((el && (el.innerText || el.textContent)) || "").split("\n").map((s) => s.trim()).find(Boolean) || "";

  function keep(a, params) {  // the link without tracking: path plus the job-id parameters
    const u = new URL(a.href), q = new URLSearchParams();
    for (const p of params) if (u.searchParams.get(p)) q.set(p, u.searchParams.get(p));
    return `https://${u.hostname}${u.pathname}${q.toString() ? "?" + q : ""}`;
  }
  // [host, job link, canonical link, company, place]. ponytail: boards rename classes; the card's own lines are the fallback
  const BOARDS = [
    [/(^|\.)linkedin\.com$/, 'a[href*="/jobs/view/"]',
      (a) => { const m = /\/jobs\/view\/(?:[^/?#]*-)?(\d+)/.exec(a.href); return m && `https://www.linkedin.com/jobs/view/${m[1]}/`; },
      ".base-search-card__subtitle, .artdeco-entity-lockup__subtitle, .job-card-container__primary-description",
      ".job-search-card__location, .artdeco-entity-lockup__caption, .job-card-container__metadata-item"],
    [/(^|\.)indeed\.com$/, "a[data-jk], a[href*='jk=']",
      (a) => { const u = new URL(a.href); const jk = a.dataset.jk || u.searchParams.get("jk") || u.searchParams.get("vjk");
        return jk && /^[0-9a-f]{8,32}$/i.test(jk) && `https://www.indeed.com/viewjob?jk=${jk}`; },
      '[data-testid="company-name"], .companyName', '[data-testid="text-location"], .companyLocation'],
    [/(^|\.)glassdoor\.com$/, 'a[href*="/job-listing/"], a[data-test="job-title"]', (a) => keep(a, ["jl"]),
      '[data-test="employer-name"], [class*="EmployerProfile"] span', '[data-test="emp-location"], [data-test="location"]'],
    [/(^|\.)ziprecruiter\.com$/, 'a[href*="/c/"][href*="/Job/"], a[href*="jid="]', (a) => keep(a, ["jid", "lvk"]),
      '[data-testid="job-card-company"], .company_name, a[href*="/co/"]', '[data-testid="job-card-location"], .company_location'],
    [/(^|\.)simplyhired\.com$/, 'a[href*="/job/"]', (a) => keep(a, []),
      '[data-testid="companyName"]', '[data-testid="searchSerpJobLocation"]'],
  ];
  const board = BOARDS.find(([rx]) => rx.test(host));
  if (!board) return { rows: [] };
  const [, linkSel, canon, coSel, placeSel] = board;

  const seen = new Set(), rows = [];
  for (const a of document.querySelectorAll(linkSel)) {
    let url = null;
    try { url = canon(a); } catch (e) { /* a link we cannot read */ }
    if (!url || seen.has(url)) continue;
    // from the parent: Indeed's title link carries data-jk itself
    const card = (a.parentElement && a.parentElement.closest('li, article, [data-job-id], [data-jk], [data-testid*="job"], .job_seen_beacon'))
      || a.parentElement || a;
    const title = (firstLine(a) || a.getAttribute("aria-label") || "").slice(0, 300);
    if (!title) continue;
    const lines = (card.innerText || card.textContent || "").split("\n").map((s) => s.trim()).filter((s) => s && s !== title);
    seen.add(url);
    rows.push({ title, url, company: text(card.querySelector(coSel)) || lines[0] || "",
                location: text(card.querySelector(placeSel)) || lines[1] || "" });
    if (rows.length >= 100) break;
  }
  if (rows.length) return { rows };
  if (document.querySelector('iframe[src*="challenges.cloudflare.com"], iframe[src*="recaptcha"], iframe[src*="hcaptcha"], .cf-turnstile, #challenge-form')
      || /just a moment|security check|verify you are human|are you a robot/i.test(document.title)) return { rows, blocked: "check" };
  if (/\/(authwall|login|signin|checkpoint|uas\/login)\b/i.test(location.pathname) || document.querySelector('input[type="password"]'))
    return { rows, blocked: "login" };
  return { rows };
})();
