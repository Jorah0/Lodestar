# 0018: Loosening a guard scopes it to the one case, never the shared callable
Status: proposed
Date: 2026-12-16
Area: apply agent (apply_agent.py, apply_ats.py), CAPTCHA solver

Observed failure: the first cut of pref `apply_on_boards` passed `apply_agent.blocked` (forbidden unless the pref is on)
into `apply_ats.open_browser` as the browser's one `forbidden` callable. The reviewer found two effects no test showed:
every run's guard (route, post-navigation check, DNS block) stopped refusing LinkedIn and the other boards, so a
Greenhouse run's "Apply with LinkedIn" hop or the account window (`accounts._session` uses the same `_driver`) could load
a board signed in as you; and a board run reached `_fill`'s CAPTCHA branch, where the auto-solver (on by default) would
clear the board's own challenge, which nobody asked for.
Root cause: one callable answered two questions ("is this a board?" and "may this tab load it?"), and the change
answered the second for every caller of the first. Guards the old rule made unreachable (the solver's "never on a
board" promise held only because the agent could never reach a board) were not re-checked.
Evidence: `gfy affected "_driver()"` lists `accounts._session`; `captcha.solve` has no board check of its own.
Correction: the browser keeps `forbidden` and takes `boards=`; `apply_ats.decide` / `navigated` let a board through only in
an application tab whose run hosts include it. `apply_agent.boards_open()` keeps the boards closed while the
`captcha_solver` tool is on. Tests: `test_apply_engine.Policy.test_apply_on_boards_opens_the_five_boards_to_the_agent_only`.
Lesson: when a rule is relaxed for one case, pass the case (the run, the host) to the guard instead of swapping the
guard's predicate, and list every guard whose safety leaned on the old rule being absolute before calling it done.
Promoted to: test (the Policy test above pins other runs, popups and a closed browser still refused)
Approved by:
