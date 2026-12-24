"""What a launcher (Denwright) sees and sets: DENWRIGHT_LOGINS names a file that gets the state of each key and of the
mailbox (states and times only, never without the variable, never by Full AI, never a failure of Lodestar's own), and a
provider it chose for this run is named as its choice. Fake keyring, HTTP and mail; every patch is put back."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

if "lodestar.config" not in sys.modules:  # same temp home as test_lodestar.py when that file was imported first
    os.environ["LODESTAR_HOME"] = tempfile.mkdtemp(prefix="lodestar-test-")
    os.environ["LODESTAR_VAULT_SERVICE"] = ""  # never the real keyring (test_pass17_isolation guards it)
    os.environ["ANTHROPIC_API_KEY"] = "test-key"

sys.path.insert(0, str(Path(__file__).parent))
import test_connections_keys as keys  # noqa: E402

from lodestar import ai, config, connections, desktop, mailconn, oauth, selfcheck, settings, updater, vault, web  # noqa: E402

KEY, PW, ADDRESS = keys.KEY, keys.PW, "me@example.com"
UTC = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"


class Wired(keys.Base):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="lodestar-test-", ignore_cleanup_errors=True)
        self.addCleanup(self.dir.cleanup)
        self.file = Path(self.dir.name) / "logins.json"
        for p in (mock.patch.dict(os.environ, DENWRIGHT_LOGINS=str(self.file)), mock.patch.object(config, "DOTENV", set()),
                  mock.patch.object(mailconn, "_imap", lambda c, pw: "in"), mock.patch.object(mailconn, "_smtp", lambda c, pw: "in")):
            p.start()
            self.addCleanup(p.stop)
        super().setUp()  # after the patches: its tearDown puts the environment back before they end

    def said(self) -> dict:
        return json.loads(self.file.read_text(encoding="utf-8"))["logins"]

    def states(self) -> dict:
        return {n: v["state"] for n, v in self.said().items() if v["state"] != "none"}


class LoginsFile(Wired):
    def test_every_change_is_written_with_states_and_times_only(self):
        connections.link("anthropic", KEY)
        self.assertEqual(self.states(), {"anthropic": "works"})
        mailconn.connect("gmail", ADDRESS, PW)
        mailconn.test()
        self.assertEqual(self.states(), {"anthropic": "works", "mail": "works"})
        whole = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual((set(whole), whole["v"]), ({"v", "at", "logins"}, 1))
        self.assertRegex(whole["at"], UTC)
        self.assertEqual(set(whole["logins"]), {"anthropic", "openai", "gemini", "groq", "openrouter", "mistral", "adzuna",
                                                "usajobs", "mail"})  # ollama has no login
        for name, v in whole["logins"].items():
            self.assertLessEqual(set(v), {"state", "checked", "until"}, name)
            for t in ("checked", "until"):
                self.assertRegex(v.get(t, "2026-01-01T00:00:00Z"), UTC, name)
        text = self.file.read_text(encoding="utf-8")
        for secret in (KEY, PW, ADDRESS, "example", connections.fp(KEY), "claude"):
            self.assertNotIn(secret, text)
        connections.unlink("anthropic")
        self.assertEqual(self.states(), {"mail": "works"})
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["logins.json"])  # no temporary file stays

    def test_each_answer_has_its_state(self):
        for reply, state in (((200, keys.body("api.anthropic.com")), "works"), ((401, ""), "refused"), ((429, ""), "works"),
                             ((402, ""), "works"), ((500, ""), "unreachable")):  # 429 / 402: the key itself was accepted
            self.reply = lambda url, r=reply: r
            connections.link("anthropic", KEY)
            self.assertEqual(self.states(), {"anthropic": state}, reply)
        self.store[(vault.SERVICE, "ANTHROPIC_API_KEY")] = KEY + "X"  # changed since: not checked yet
        connections.tell()
        self.assertEqual(self.said()["anthropic"], {"state": "saved"})

    def test_a_sign_in_that_ends_or_was_refused(self):
        for n, v in {"EMAIL_AUTH": "oauth", "IMAP_USER": ADDRESS, "OAUTH_PROVIDER": "google", "OAUTH_REFRESH": "r" * 40,
                     "OAUTH_REFRESH_EXPIRES": "2026-12-30 08:00:00"}.items():
            vault.set(n, v)
        connections.tell()
        self.assertEqual(self.said()["mail"], {"state": "saved", "until": "2026-12-30T08:00:00Z"})
        with oauth._LOCK, self.assertRaises(SystemExit):  # as access_token calls it: with its lock held
            oauth._expired("google", f"invalid_grant for {ADDRESS}")
        self.assertEqual(self.said()["mail"]["state"], "refused")
        self.assertNotIn(ADDRESS, self.file.read_text(encoding="utf-8"))

    def test_a_key_the_launcher_passed_is_not_lodestars_own(self):
        with mock.patch.dict(os.environ, OPENAI_API_KEY="sk-abcdefgh"):  # secret-scan: fake
            connections.check("openai")
            self.assertEqual(self.states(), {})
            self.store[(vault.SERVICE, "OPENAI_API_KEY")] = "sk-own-own-own"
            connections.tell()
            self.assertEqual(self.said()["openai"], {"state": "saved"})  # the check was of the other key
            config.DOTENV.add("OPENAI_API_KEY")  # a line in your own .env is Lodestar's own
            connections.check("openai")
            self.assertEqual(self.states(), {"openai": "works"})

    def test_it_is_written_at_start_even_with_the_startup_check_off(self):
        self.store[(vault.SERVICE, "GROQ_API_KEY")] = "gsk_abcdefgh"
        connections._STARTED = False
        with mock.patch.dict(os.environ, LODESTAR_NO_STARTUP_CHECK="1"):
            connections.start_checks(delay=0)
            for t in [t for t in threading.enumerate() if t.name == "lodestar-checks"]:
                t.join(10)
            self.assertEqual((self.states(), self.calls, connections._STARTED), ({"groq": "saved"}, [], False))
        self.file.unlink()
        self.assertTrue(connections.start_checks(delay=0))
        for t in [t for t in threading.enumerate() if t.name == "lodestar-checks"]:  # it may have ended already
            t.join(10)
        self.assertEqual(self.states(), {"groq": "works"})

    def test_nothing_is_written_without_a_usable_path_or_by_full_ai(self):
        for path in ("", "logins.json", str(self.file.parent / "nowhere" / "logins.json")):
            with mock.patch.dict(os.environ, DENWRIGHT_LOGINS=path):
                connections.link("anthropic", KEY)
        config.FULL_AI.on = True
        try:
            connections.tell()
        finally:
            config.FULL_AI.on = False
        self.assertEqual((list(self.file.parent.iterdir()), Path("logins.json").exists()), ([], False))

    def test_a_failed_write_never_disturbs_lodestar(self):
        with mock.patch.dict(os.environ, DENWRIGHT_LOGINS=self.dir.name):  # a folder: the rename is refused
            self.assertEqual(connections.link("anthropic", KEY)["status"], "verified")
        with mock.patch.object(connections, "status", side_effect=SystemExit("keyring locked")):
            connections.tell()
        self.assertEqual(list(self.file.parent.iterdir()), [])
        self.assertEqual(connections.status()["keys"]["anthropic"]["status"], "verified")

    def test_the_page_s_vault_and_mail_forms_write_it_too(self):
        from lodestar import desktop

        self.port = desktop.free_port(8990)
        srv = web.start_server(self.port)
        post = lambda path, body: keys.SetupAndRoutes.req(self, "POST", path, body)  # noqa: E731
        told = threading.Event()
        real = connections.tell
        try:
            with mock.patch.object(connections, "tell", lambda: (real(), told.set())):  # it follows the answer
                for path, body, want in (("/api/vault", {"name": "GROQ_API_KEY", "value": "gsk_abcdefgh"}, {"groq": "saved"}),
                                         ("/api/email/connect", {"preset": "gmail", "user": ADDRESS, "password": PW},
                                          {"groq": "saved", "mail": "saved"}),
                                         ("/api/email/disconnect", {}, {"groq": "saved"}),
                                         ("/api/vault", {"name": "GROQ_API_KEY", "delete": True}, {})):
                    told.clear()
                    self.assertEqual(post(path, body)[0], 200)
                    self.assertTrue(told.wait(10), path)
                    self.assertEqual(self.states(), want, path)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_throwaway_copies_of_lodestar_never_write_it(self):
        seen = []
        wired = {"LODESTAR_PROVIDER": "ollama", "OLLAMA_MODEL": "m", "OLLAMA_LIGHT_MODEL": "m", "OLLAMA_VISION_MODEL": "m"}
        with mock.patch.dict(os.environ, wired), mock.patch.object(updater, "_run", lambda cmd, cwd, t, env: seen.append(env)), \
                mock.patch.object(updater, "_proc", lambda cmd, cwd, t, env: seen.append(env) or (0, "all good", "")):
            updater._gate(Path(__file__).resolve().parent.parent)
            with self.assertRaises(SystemExit):
                selfcheck.page(Path(self.dir.name) / "none.json")
        self.assertEqual([e["DENWRIGHT_LOGINS"] for e in seen], ["", "", ""])
        for env in seen[:2]:  # the new code's tests expect no chosen AI either
            self.assertEqual({env[k] for k in wired}, {""})


class Provider(Wired):
    def test_the_launchers_provider_is_named_and_your_pick_waits(self):
        connections.link("anthropic", KEY)
        self.assertNotIn("launcher", ai.primary())
        with mock.patch.dict(os.environ, LODESTAR_PROVIDER="ollama", OLLAMA_MODEL="gemma3:4b"):
            run = {"provider": "ollama", "model": "gemma3:4b", "launcher": True}
            self.assertEqual(web.state()["primary"], run)
            self.assertEqual(settings.pref("provider"), "")  # used, never saved
            self.assertEqual(ai.set_primary("anthropic"), run)  # saved for later; this run keeps the launcher's
            config.DOTENV.add("LODESTAR_PROVIDER")  # your own .env line is not a launcher
            self.assertEqual(ai.primary(), {"provider": "ollama", "model": "gemma3:4b"})
        self.assertEqual(ai.primary()["provider"], "anthropic")

    def test_an_unknown_provider_never_breaks_the_page(self):
        with mock.patch.dict(os.environ, LODESTAR_PROVIDER="skynet"):
            self.assertEqual(web.state()["primary"], {"provider": "skynet", "model": "unknown provider", "launcher": True})

    def test_lines_of_a_env_file_are_told_from_the_environment(self):
        env = Path(self.dir.name) / ".env"
        env.write_text("LODESTAR_PROVIDER=groq\nGROQ_MODEL=mine\nMISTRAL_MODEL=same\n", encoding="utf-8")
        with mock.patch.dict(os.environ, GROQ_MODEL="theirs", MISTRAL_MODEL="same"):  # same: a Restart passes it on
            config._load_dotenv(env)
            self.assertEqual([config.launched(n) for n in ("LODESTAR_PROVIDER", "GROQ_MODEL", "MISTRAL_MODEL", "OPENAI_MODEL")],
                             [False, True, False, False])
            os.environ.pop("LODESTAR_PROVIDER", None)

    def test_a_restart_reads_your_env_lines_again(self):
        started, away = [], Path(self.dir.name)
        with mock.patch.dict(os.environ, LODESTAR_PROVIDER="groq", GROQ_MODEL="theirs"), \
                mock.patch.object(subprocess, "Popen", lambda cmd, **kw: started.append(kw["env"])), \
                mock.patch.object(threading, "Timer"), mock.patch.object(desktop, "QUIT", False), \
                mock.patch.object(updater, "unregister", lambda: None):
            config.DOTENV.add("LODESTAR_PROVIDER")  # the line may have been edited since; GROQ_MODEL came from outside
            desktop.relaunch()
            (away / ".env").write_text("LODESTAR_PROVIDER=groq\n", encoding="utf-8")
            with mock.patch.object(Path, "cwd", lambda: away):  # the new process starts in the install folder: this
                desktop.relaunch()                              # file would be lost, so its lines are handed on
        self.assertEqual([(e.get("LODESTAR_PROVIDER"), e["GROQ_MODEL"], e["LODESTAR_RESTART"]) for e in started],
                         [(None, "theirs", "1"), ("groq", "theirs", "1")])


if __name__ == "__main__":
    unittest.main()
