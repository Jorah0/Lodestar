# 0015: What is known about a process ends with that process
Status: proposed
Date: 2026-11-29
Area: desktop app, processes

Observed failure: the first version of "a new start ends the one before it" kept "it agreed to close" for the whole wait.
With two starts at once, the slower one waited out the winner and ended it by force, work in flight or not. Typed text
was protected by a clock that also runs while a laptop sleeps, so it was unprotected at the moment of waking. Two
servers could share a port on Windows (SO_REUSEADDR), so one that was alive looked hung. All passed the first tests.
Root cause: the tests had one old and one new process; nothing tested a third one, a sleep, or a shared port.
Evidence: the independent review reproduced each by running it (exit 15 of a process that reported work in flight).
Correction: everything learned is per pid, protection is counted in watcher ticks, the disk is asked before force, the
server does not share its port; `test_one_instance.Takeover.test_two_starts_at_once_never_end_each_other` and others.
Lesson: before code ends a process or drops protection, test a third process arriving, a clock that jumped, and an
answer that comes from somebody else. "No answer" is not "hung" until what it holds on disk was checked.
Promoted to: test
Approved by:
