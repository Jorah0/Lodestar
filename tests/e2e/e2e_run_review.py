"""The page behaviour fixed by running the whole app (2026-11-29): a refresh or an action that does not reach the server
keeps the page and frees its button, a profile that cannot be read is never shown as "undefined", a file over the
server's limit is refused before it is sent, the apply agent installs from the drawer, and Model lab > Training shows
what the worker reports, offers Check / Resume / Evaluate and says why an export did not start."""
import contextlib
import unittest

from harness import E2ETestCase

from lodestar import apply_agent, jobmodel, labtrain, modelcat, modellab, profile  # noqa: E402  (after harness: the temp home)


@contextlib.contextmanager
def patched(obj, **kw):
    old = {k: getattr(obj, k) for k in kw}
    for k, v in kw.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


class RunReview(E2ETestCase):
    def test_a_refresh_that_fails_keeps_the_page(self):
        self.allow_console(r"ERR_FAILED|status of 5\d\d")
        jobs = self.page.evaluate("S.jobs.length")
        for answer in (lambda r: r.abort(), lambda r: r.fulfill(status=500, json={"error": "Permission denied"})):
            self.page.route("**/api/state", answer)
            self.page.evaluate("load()")
            self.expect_toast("could not refresh", "err")
            self.assertEqual(self.page.evaluate("S.jobs.length"), jobs)  # it became an error object, and every tab broke
            self.page.unroute("**/api/state")
        self.go("board")
        self.assertGreater(self.page.locator(".card").count(), 0)

    def test_a_lost_server_frees_the_button_and_says_so(self):
        self.allow_console(r"ERR_FAILED")
        self.go("profile")
        self.page.evaluate("() => { const b = document.createElement('button'); b.id = 'probe'; b.textContent = 'Probe'; document.body.append(b) }")
        probe = "() => { run('lint', {}, () => {}, document.querySelector('#probe')) }"
        self.page.route("**/api/run/lint", lambda r: r.abort())
        self.page.evaluate(probe)
        self.expect_toast("did not answer", "err")
        self.assertEqual((self.page.text_content("#probe"), self.page.is_disabled("#probe")), ("Probe", False))
        self.page.unroute("**/api/run/lint")
        missed = []

        def poll(route):  # one missed poll is not a failure
            missed.append(1)
            route.abort() if len(missed) == 1 else route.fulfill(json={"status": "done", "result": {}})
        self.page.route("**/api/run/lint", lambda r: r.fulfill(json={"task": "t-probe"}))
        self.page.route("**/api/tasks/t-probe", poll)
        self.page.evaluate(probe)
        self.page.wait_for_function("() => document.querySelector('#probe').textContent === 'Probe'")
        self.assertEqual(len(missed), 2)

    def test_an_unreadable_profile_is_said_and_never_shown(self):
        self.allow_console(r"status of 5\d\d")
        self.go("profile")
        text = self.page.input_value("#pText")
        self.assertIn("Pat Rivera", text)
        self.page.route("**/api/profile", lambda r: r.fulfill(status=500, json={"error": "in use"}) if r.request.method == "GET" else r.continue_())
        self.page.evaluate("loadProfile()")
        self.expect_toast("could not read your profile", "err")
        self.assertEqual(self.page.input_value("#pText"), text)  # it showed "undefined", and Save would have kept it

    def test_saving_preferences_on_the_jobs_tab_refreshes_the_profile_editor(self):
        self.go("profile")
        before = self.page.input_value("#pText")
        self.addCleanup(profile.write_master, profile.master_text())
        self.go("search")
        self.page.evaluate("document.querySelectorAll('section#search details').forEach(d => d.open = true)")
        self.page.fill("#spRoles", "Platform Engineer")
        self.run_click("#sProfile >> text=Save to my Preferences")
        self.expect_toast("saved to Preferences", "ok")
        self.go("profile")
        self.page.wait_for_function("t => document.querySelector('#pText').value !== t", arg=before)
        self.assertIn("Platform Engineer", self.page.input_value("#pText"))
        self.page.evaluate("saveProfile()")  # it answered "changed since you opened it (an import or an AI change ...)"
        self.expect_toast("profile saved", "ok")
        self.page.fill("#pText", self.page.input_value("#pText") + "\ntyped, not saved")
        self.go("search")
        self.page.fill("#spRoles", "Data Engineer")
        self.run_click("#sProfile >> text=Save to my Preferences")
        self.assertIn("typed, not saved", self.page.input_value("#pText"))  # unsaved text is never replaced

    def test_a_file_over_the_limit_is_refused_before_it_is_sent(self):
        big = {"name": "archive.zip", "mimeType": "application/zip", "buffer": b"x" * 15_000_001}
        sent = []
        self.page.on("request", lambda r: "/api/run/" in r.url and sent.append(r.url))
        self.go("contacts")
        self.page.set_input_files("#ctFile", big)
        self.page.evaluate("importContacts(document.createElement('button'))")
        self.expect_toast("upload Connections.csv alone", "err")
        self.go("profile")
        self.page.set_input_files("#pFile", big | {"name": "resume.docx"})
        self.page.evaluate("importToBank('pFile', false, document.createElement('button'))")
        self.expect_toast("resume.docx is larger than 15 MB", "err")
        self.assertEqual(sent, [])

    def test_the_apply_agent_installs_from_the_drawer(self):
        done = []
        why = "the apply agent needs Playwright: pip install -e .[apply]"
        with patched(apply_agent, available=lambda: None if done else why, installable=lambda: not done,
                     install_playwright=lambda: done.append(1)):
            self.reload_state()
            d = self.open_job(self.ids["saved"])
            self.assertEqual(d.get_by_role("button", name="Fill application").count(), 0)
            self.run_click(d.get_by_role("button", name="Install the apply agent"))
            self.expect_toast("ready", "ok")
            d.get_by_role("button", name="Fill application").wait_for()  # redrawn by itself
            self.assertEqual(done, [1])
        self.reload_state()


class Lab(E2ETestCase):
    def test_training_shows_what_the_worker_reports(self):
        keep = {k: jobmodel._meta(k) for k in (modellab.REL_KEY, modellab.SEL_KEY, "lab:hw")}
        self.addCleanup(lambda: [jobmodel._set_meta(k, v) for k, v in keep.items()])
        modellab._save_rel({"active": None, "previous": [], "candidates": [
            {"n": 1, "tag": "lodestar-jobs:cand-1", "sel_id": 1, "rev": 1, "kind": "lora", "status": "training", "error": "<b>GPU in use</b>"},
            {"n": 2, "tag": "lodestar-jobs:cand-2", "sel_id": 1, "rev": 1, "kind": "lora", "status": "replaced"}]})
        jobs = [{"id": 1, "kind": "lora", "status": "running", "plan": {}, "progress": {"pid": 1, "last": {"step": 7, "loss": 1.25, "tok_per_s": 88}}},
                {"id": 2, "kind": "lora", "status": "failed", "plan": {}, "progress": {"reason": "out of memory", "last": {"msg": "older"}}}]
        env = {"exists": True, "python": "x", "packages": {"torch": None}, "cuda": None, "error": None, "checked": False}
        full = env | {"packages": {"torch": "2.14.1"}, "cuda": {"available": True, "version": "12.6", "device": "RTX"}, "checked": True}
        started = []
        with patched(labtrain, env_status=lambda cached=False: env if cached else full, jobs=lambda limit=50: jobs,
                     recover=lambda: [], start=started.append), patched(modelcat, ollama_variants=lambda: ([], "off")):
            self.go("lab")
            self.idle()
            self.assertEqual(self.page.locator("#labEnv").get_by_role("button", name="Finish setting it up").count(), 0)  # not broken: unchecked
            self.run_click(self.page.locator("#labEnv").get_by_role("button", name="Check it"))
            self.assertIn("CUDA 12.6", self.page.text_content("#labEnv"))
            text = self.page.text_content("#labJobs")
            for part in ("step 7", "loss 1.250", "88 tok/s", "out of memory"):
                self.assertIn(part, text)
            self.assertNotIn("[object Object]", self.page.text_content("#lab"))
            self.run_click(self.page.locator("#labJobs").get_by_role("button", name="Resume"))
            self.assertEqual(started, [2])
            rel = self.page.locator("#labRel")
            self.assertIn("<b>GPU in use</b>", rel.text_content())  # the reason, escaped
            self.assertEqual(rel.locator('[data-tag="lodestar-jobs:cand-2"]').get_by_role("button", name="Evaluate").count(), 1)
            self.assertEqual(self.page.locator("#labRoute option").evaluate_all("o => o.map(x => x.value)"), ["inference", "adapter"])


if __name__ == "__main__":
    unittest.main()
