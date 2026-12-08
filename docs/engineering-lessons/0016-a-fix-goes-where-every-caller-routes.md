# 0016: A fix goes where every caller routes, and every sibling caller is checked
Status: proposed
Date: 2026-12-05
Area: web actions, request input

Observed failure: a page action given a job id that is not a number answered "invalid literal for int() with base 10:
'x'"; one sent without an id answered "'NoneType' object is not subscriptable". The first fix made `web._job_id` and
used it in the task path (`_act`, `_check_pipeline`, `_do`), and its tests called `start_task` directly. The route's own
pre-check (`/api/run/qset` and five more job actions) still ran `int(p.get("id"))` before the task started, and so did
Open folder: the same request still came back with the same Python text.
Root cause: the fix followed the path the failing test named, not every place the same input is parsed. The tests
entered below the HTTP layer, so the route check was never exercised.
Evidence: the independent review found `web.py` still parsing `int(p.get("id"))` in the route check; POST
`/api/run/qset` with `{"id": "x"}` answered the old message.
Correction: the route check and Open folder use `_job_id` too;
`test_sweep_fixes.TaskInput.test_the_route_check_names_a_bad_or_missing_id_in_words` posts to the real route.
Lesson: before calling a parsing fix done, grep for every place that parses the same field, and test through the
outermost entry point a user reaches (the HTTP route), not only the function the fix lives in.
Promoted to: test (proposed: a static test that refuses `int(p["id"])` / `int(p.get("id"))` in web.py)
Approved by:
