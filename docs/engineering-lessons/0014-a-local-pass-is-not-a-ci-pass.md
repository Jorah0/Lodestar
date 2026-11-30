# 0014: A local pass is not a CI pass
Status: proposed
Date: 2026-11-29
Area: CI, verification

Observed failure: work was reported verified after `verify.py --full` on one Windows machine, while GitHub CI had failed
on every listed push since 2026-11-23. CI's failures were real: a 420px overflow with Linux fonts, an Inbox email folding shut
when a refresh landed before its toggle event, a test that reached the real pip install where Playwright was missing,
and lxml 6.2.1 published without a Windows 3.14 wheel, which broke users' installs too.
Root cause: nobody read the CI result, and `fail-fast` (GitHub's default) cancelled seven of eight matrix jobs at the
first red one, so each push showed only a part of what was broken. The browser job was never green, so red looked normal.
Evidence: `gh run list`; runs 45675995677 and 46309115381; `e2e_helpers.test_narrow_window_420` and `e2e_mailview` fail
on Windows once the fonts are widened and the refresh is run in the same task as the click.
Correction: `--prefer-binary` in every installer and `PIP_PREFER_BINARY` in ci.yml, `fail-fast: false`, the layout and
the fold fixed, the test patched; `test_run_review.Packages.test_every_install_prefers_a_prebuilt_package`.
The first layout fix was still red in CI (run 46362034340): letter spacing alone was narrower than CI's font, and the test
stopped at the first bad tab. It now uses the font's own widths (Verdana, close to DejaVu Sans) and reports every tab.
Lesson: "verified" includes the CI run of that commit, on every platform it claims; reproduce a platform difference by
its cause (wider glyphs, event order, a missing package) instead of waiting for that platform.
Promoted to: test + CI (`fail-fast: false`)
Approved by:
