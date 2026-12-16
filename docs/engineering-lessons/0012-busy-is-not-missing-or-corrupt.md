# 0012: A file another thread is replacing is busy, not missing or corrupt
Status: proposed
Date: 2026-11-29
Area: shared data files (settings.json, profile.json, phone.json, extension.json, connections.json and others)

Observed failure: `e2e_primary.test_turn_the_council_off_and_on` failed once in two runs: `/api/state` answered 500 while
a setting was saved, and the page broke on the error object it stored as its state.
Root cause: on Windows, opening a file in the instant `os.replace` swaps it is refused (`PermissionError`). Writers
retried (`util.write_atomic`); no reader did. `settings.load` raised; `profile.load` caught `OSError` together with
`ValueError`, so it moved the real profile.json aside as "corrupt" and went on with an empty bank that the next save
would keep; `phone`, `extension` and `connections` read "busy" as "nothing stored". Two writers also shared one `.tmp`.
Evidence: a 20 s stress of readers and one writer: 39,591 reads saw an empty bank and profile.json was set aside 20
times; `web.state()` raised 22 times in 1,007. After the fix: 0 and 0 in 131,351 reads and 2,896 saves.
Correction: `util.read_shared` (retry, an in-process lock shared with `write_atomic`, None only when the file does not
exist, else the error is raised), used by the loaders of every file `write_atomic` writes (a caller that saves the
result again loads with `strict=True`, so a file that stays busy raises instead of reading as empty); a temporary file
per process and thread; the page keeps its state when a refresh fails. `tests/test_run_review.py` SharedFiles.
Lesson: an I/O error is never evidence about a file's content. Only "does not exist" and "does not parse" may lead to
defaults or to setting a file aside; a loader whose result is saved again must raise on anything else.
Promoted to: test (`test_run_review.SharedFiles`) + rule (CLAUDE.md > Gotcha, settings.json)
Approved by:
