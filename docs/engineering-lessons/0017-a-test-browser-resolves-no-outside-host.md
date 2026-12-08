# 0017: A test browser that loads the extension resolves no outside host
Status: proposed
Date: 2026-12-08
Area: E2E harness, browser extension

Observed failure: the first run of `e2e_extension.Extension.test_background_scan_reads_a_board_results_page_into_all_jobs`
loaded the real https://www.indeed.com twice. The test served the board page through `ctx.route`, but the background
worker opened it with `chrome.windows.create({url})`, and Playwright's route never saw that window's first navigation;
only a later subresource (Cloudflare's challenge script) reached the route.
Root cause: the test trusted request routing as the only fence between the test browser and the internet. Routing
attaches to a page after the browser creates it, so a navigation that starts with the window can pass it by.
Evidence: the route handler's list held only `https://www.indeed.com/cdn-cgi/challenge-platform/...` URLs, never the
search page the worker asked for.
Correction: the extension class launches with `--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1`, so a missed
route fails instead of fetching; the worker opens `about:blank` first and then navigates, so routing sees the board
request.
Lesson: a browser under test that can open pages by itself (an extension, a service worker, a popup) gets a
name-resolution fence, not only request routing; routing decides what a page sees, the fence decides what can leave.
Promoted to: test (proposed: a static check that every `launch_persistent_context` / `launch` in tests/e2e passes
`--host-resolver-rules` or a `MAP` rule)
Approved by:
