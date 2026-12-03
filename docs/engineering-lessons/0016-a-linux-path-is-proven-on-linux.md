# 0016: A Linux path is proven on Linux, from a clone
Status: proposed
Date: 2026-12-03
Area: install.sh, start.sh, desktop window, tests

Observed failure: in a clean Ubuntu 24.04 container, `./install.sh` (what the README says) answered "Permission denied";
with the GTK/WebKit packages installed, `lodestar desktop` still opened the browser, not a window; two unit tests failed
on Linux only.
Root cause: the scripts were committed from Windows as 100644, so a clone has no exec bit. pywebview's GTK backend needs
PyGObject (`gi`), which comes from apt, and the isolated venv install.sh and Denwright make cannot see it. One test
needed a real Edge or Chrome (`login_window`); a Linux box may have neither. The gate-timeout test failed only because
the container had no init to reap the killed helper (`docker run --init` fixes that; a desktop session has one).
Evidence: `scripts/linux-check.sh` in `ubuntu:24.04` before and after; `test_apply_engine.Surfaces` failed with "no Edge
or Chrome found".
Correction: exec bit on install.sh, start.sh, the hooks and the check script; `*.sh text eol=lf`;
`desktop._system_gi` imports `gi` alone from the system's site folder when a Linux venv lacks it
(`test_desktop_window.LinuxGtk`); the login test stubs `resume._browser`.
Lesson: a Linux path is done when it ran from a clone on Linux (`scripts/linux-check.sh`), not when it reads right on
Windows. A test that needs a program the host may lack stubs it.
Promoted to: test (`test_desktop_window.LinuxGtk`) + `scripts/linux-check.sh` (runs `./install.sh` itself)
Approved by:
