/* Background board scan (Lodestar pref ext_scan, lodestar/extscan.py). Every 30 minutes: ask the paired Lodestar which
   board search pages are due, open each in a minimized, unfocused window of this browser (your sign-ins), read its job
   cards with scan.js (read only), close the window and send the cards back. Lodestar decides what and when (it answers
   nothing while the pref is off); this worker never signs in, clicks, types, or retries a page that showed a sign-in
   wall or a CAPTCHA. Only the paired port, after its signed proof: the popup re-finds a Lodestar that moved. */
"use strict";
importScripts("api.js");

const BOARD = /^https:\/\/([a-z0-9-]+\.)*(linkedin|indeed|glassdoor|ziprecruiter|simplyhired)\.com\//;  // = manifest hosts
const SETTLE_MS = 4000;  // ponytail: boards render cards after 'complete'; a fixed wait, a DOM watch if this misses cards
let running = false;

function schedule() {
  chrome.alarms.get("scan").then((a) => a || chrome.alarms.create("scan", { periodInMinutes: 30, delayInMinutes: 2 }));
}
chrome.runtime.onInstalled.addListener(schedule);
chrome.runtime.onStartup.addListener(schedule);
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "scan") scanOnce(); });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function loaded(tabId) {  // the board page's 'complete' (not the blank start), at most 30 s
  return new Promise((resolve) => {
    const done = () => { chrome.tabs.onUpdated.removeListener(on); clearTimeout(t); resolve(); };
    const on = (id, info, tab) => { if (id === tabId && info.status === "complete" && BOARD.test(tab.url || "")) done(); };
    const t = setTimeout(done, 30000);
    chrome.tabs.onUpdated.addListener(on);
  });
}

async function readPage(url) {
  // blank first, then the board: a browser under test has its request routing on before the board request starts
  const win = await chrome.windows.create({ url: "about:blank", focused: false, state: "minimized" });
  try {
    const tabId = win.tabs[0].id;
    const ready = loaded(tabId);
    await chrome.tabs.update(tabId, { url });
    await ready;
    await sleep(SETTLE_MS);
    const [{ result }] = await chrome.scripting.executeScript({ target: { tabId }, files: ["scan.js"] });
    return result && Array.isArray(result.rows) ? result : { rows: [] };
  } catch (e) {
    return { rows: [] };  // a page we may not script (an error page): nothing read
  } finally {
    chrome.windows.remove(win.id).catch(() => {});
  }
}

async function scanOnce() {  // also the E2E hook
  if (running) return "busy";
  running = true;
  try {
    const { cred } = await chrome.storage.local.get("cred");
    if (!cred || !cred.secret) return "unpaired";
    const ok = await LodestarApi.ping(cred, cred.port);
    if (!ok || !ok.version) return "no lodestar";
    const { status, data } = await LodestarApi.post(cred, cred.port, "/api/ext/scan", {});
    if (status !== 200) return `scan ${status}`;
    let n = 0;
    const resting = new Set();  // sites that showed a sign-in or check page: never opened again in this run
    for (const { site, url } of (data.urls || []).slice(0, 20)) {
      if (typeof url !== "string" || !BOARD.test(url)) continue;
      if (resting.has(site)) continue;
      const { rows, blocked } = await readPage(url);
      const answer = await LodestarApi.post(cred, cred.port, "/api/ext/listings", { site, url, rows: rows.slice(0, 100), blocked: blocked || "" });
      if (answer.status === 409) break;  // switched off mid-run
      if (blocked || answer.data.rested) resting.add(site);
      n += 1;
    }
    return `read ${n}`;
  } catch (e) {
    return "failed";  // Lodestar closed mid-run: the next alarm tries again
  } finally {
    running = false;
  }
}
