# 0013: A fake with a shape no producer emits proves nothing
Status: proposed
Date: 2026-11-29
Area: Model lab tests, commits

Observed failure: the Model lab was committed (0a54e9e) with every unit test green while every scratch design crashed on
Save, no trained model could be exported, a successful export was recorded as "no GGUF", and a machine without CUDA
passed the CUDA gates. The page showed "CUDA [object Object]" and no training progress.
Root cause: hand-written fakes. The tests fed `progress = {"msg": ...}` where `labtrain.poll` stores
`{"last": {"msg": ...}}`, `cuda = "12.6"` where the probe returns `{"available": ...}`, and replaced the folder the
worker writes to. The crash itself (`ok` read before it was set) hid behind a context gate that failed first. The browser
test that did catch it was red at that commit: the gate that ran was the fast verify, which has no browser tests.
Evidence: `e2e_lab` and `e2e_ui` fail on a clean checkout of b249bfa; `tests/test_run_review.py` Gates, Training, Release.
Correction: the defects, and the fakes replaced by the producers' own output (a real progress file read by `poll`, the
probe's dictionary, the worker's own folder).
Lesson: build a fake from what the producer really writes (call it, or copy its output), above all across a process or
file boundary; and a change with a page needs `verify.py --full` before it is committed, not the fast run.
Promoted to: test (`test_run_review`) + rule (CLAUDE.md > Model lab). Proposed, not added: a pre-push hook running
`verify.py --full` when `lodestar/static/` changed (about 20 minutes; adopting it is the user's call).
Approved by:
