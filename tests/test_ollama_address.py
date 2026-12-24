"""LODESTAR_OLLAMA_URL (a launcher names this computer's Ollama): every Ollama path follows it, only a loopback http
address is accepted (resume and mail text goes there), unset or refused is the default, nothing is saved, and Ollama
calls skip HTTP_PROXY and never follow a redirect. Real loopback servers and a fresh process; every patch is put back."""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

if "lodestar.config" not in sys.modules:  # same temp home as test_lodestar.py when that file was imported first
    os.environ["LODESTAR_HOME"] = tempfile.mkdtemp(prefix="lodestar-test-")
    os.environ["LODESTAR_VAULT_SERVICE"] = ""  # never the real keyring (test_pass17_isolation guards it)
    os.environ["ANTHROPIC_API_KEY"] = "test-key"

from lodestar import ai, connections, jobmodel, labtrain, settings, updater  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
AI_REAL = {n: getattr(ai, n) for n in ("_post", "list_models", "pick_model", "available", "model_for")}  # at import: some older tests leave fakes behind
VAR = "LODESTAR_OLLAMA_URL"
DEFAULT = "http://localhost:11434"
GOOD = {"http://127.0.0.1:11500": "http://127.0.0.1:11500", "http://localhost:1": "http://localhost:1",
        "http://[::1]:65535": "http://[::1]:65535", "http://127.0.0.1": "http://127.0.0.1",
        " HTTP://LocalHost:11500 ": "http://localhost:11500"}
BAD = ["", "   ", "https://127.0.0.1:11500", "http://192.168.1.5:11434", "http://example.com", "http://0.0.0.0:11434",
       "http://127.0.0.2:11434", "http://[::]:11434", "http://[::ffff:127.0.0.1]:11434", "http://localhost.example.com",
       "http://127.0.0.1.example.com:11434", "http://127.0.0.1@example.com", "http://me:pw@127.0.0.1:11500",
       "http://@127.0.0.1:11500", "http://127.0.0.1:11500/", "http://127.0.0.1:11500/v1", "http://127.0.0.1:11500?",
       "http://127.0.0.1:11500?a=1", "http://127.0.0.1:11500#", "http://127.0.0.1:11500#a", "http://127.0.0.1:0",
       "http://127.0.0.1:65536", "http://127.0.0.1:", "http://127.0.0.1:1x", "http://127.0.0.1:١", "http://localhoſt",
       "http://127.0.0.1\\@example.com", "http://127.0.0.1:11500\nhttp://example.com", "http://2130706433", "http://127.1",
       "127.0.0.1:11500", "//127.0.0.1:11500", "localhost", "file:///etc/hosts", "http://"]
PROBE = """
import importlib, json, os, sys
from lodestar import ai, config, connections, jobmodel, media
out = []
for v in json.loads(sys.stdin.read()):
    if v is None:
        os.environ.pop("LODESTAR_OLLAMA_URL", None)
    else:
        os.environ["LODESTAR_OLLAMA_URL"] = v
    importlib.reload(ai)
    out.append([ai.PROVIDERS["ollama"]["url"], connections._url("ollama"), jobmodel._base_url(),
                media.registry()["ollama_image"]["base"], ai.PROVIDERS["ollama"]["model"], ai.available(),
                (config.HOME / "settings.json").exists()])
print(json.dumps(out))
"""


def fresh(values: list) -> list:
    """What a new Lodestar process uses for each value of the variable (the address is read when it starts)."""
    with tempfile.TemporaryDirectory(prefix="lodestar-test-", ignore_cleanup_errors=True) as home:
        env = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_MODEL")) and k != "LODESTAR_PROVIDER"}
        env |= {"LODESTAR_HOME": home, "LODESTAR_VAULT_SERVICE": "", "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8",
                "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring"}
        p = subprocess.run([sys.executable, "-c", PROBE], input=json.dumps(values), cwd=home, env=env, capture_output=True,
                           text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise AssertionError(p.stderr)
    return json.loads(p.stdout)


@contextlib.contextmanager
def server(status: int = 200, location: str = ""):
    """A loopback HTTP server: yields (base address, [request lines it got])."""
    hits = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(f"{self.command} {self.path}")
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.dumps({"data": [{"id": "llama3.1"}], "choices": [{"message": {"content": "hi"}}]}).encode()
            self.send_response(status)
            if location:
                self.send_header("Location", location + self.path)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *a):
            pass

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{s.server_address[1]}", hits
    finally:
        s.shutdown()
        s.server_close()


def at(base: str):
    return mock.patch.dict(ai.PROVIDERS["ollama"], url=base + "/v1/chat/completions")


class Address(unittest.TestCase):
    def test_only_a_loopback_http_address_is_used_and_anything_else_is_the_default(self):
        got = fresh([*GOOD, *BAD, None])
        for (value, want), row in zip([*GOOD.items(), *((b, DEFAULT) for b in BAD), (None, DEFAULT)], got, strict=True):
            self.assertEqual(row[0], want + "/v1/chat/completions", repr(value))

    def test_every_ollama_path_follows_it_and_nothing_is_saved_or_turned_on(self):
        moved, unset = fresh(["http://127.0.0.1:11500", None])
        self.assertEqual(moved[:4], ["http://127.0.0.1:11500/v1/chat/completions", "http://127.0.0.1:11500/v1/models",
                                     "http://127.0.0.1:11500", "http://127.0.0.1:11500"])
        self.assertEqual(unset[:4], [DEFAULT + "/v1/chat/completions", DEFAULT + "/v1/models", DEFAULT,
                                     "http://127.0.0.1:11434"])
        for row in (moved, unset):  # no provider, model or setting comes from it
            self.assertEqual(row[4:], ["llama3.1", [], False])

    def test_the_local_only_message_names_the_address_in_use(self):
        with mock.patch.dict(os.environ, OLLAMA_MODEL=""), mock.patch.object(ai, "pick_model", lambda name: None):
            with at(DEFAULT):
                self.assertIn("Ollama is not reachable at localhost:11434 or serves no model.", ai.local_preset())
            with at("http://127.0.0.1:11500"):
                self.assertIn("Ollama is not reachable at 127.0.0.1:11500 or serves no model.", ai.local_preset())

    def test_an_exported_model_goes_to_the_same_ollama(self):
        with mock.patch.dict(os.environ, {VAR: "http://127.0.0.1:11500", "OLLAMA_HOST": "http://127.0.0.1:9"}):
            self.assertEqual(labtrain.worker_env()["OLLAMA_HOST"], "http://127.0.0.1:11500")
            for v in ("", "http://example.com"):  # not wired: the worker gets your own OLLAMA_HOST, as before
                os.environ[VAR] = v
                self.assertEqual(labtrain.worker_env()["OLLAMA_HOST"], "http://127.0.0.1:9")

    def test_the_update_gate_never_hands_it_to_the_new_codes_tests(self):
        seen = []
        with mock.patch.dict(os.environ, {VAR: "http://127.0.0.1:11500"}), \
                mock.patch.object(updater, "_run", lambda cmd, cwd, t, env: seen.append(env)), \
                mock.patch.object(updater, "_proc", lambda cmd, cwd, t, env: seen.append(env) or (0, "all good", "")):
            updater._gate(ROOT)
        self.assertEqual([env[VAR] for env in seen], ["", ""])


class Cloud(unittest.TestCase):
    """A model Ollama lists as ':cloud' / '-cloud' runs at ollama.com. No call leaves the test: the model list is given."""
    def setUp(self):
        self.addCleanup(settings.save, settings.load())
        self.served = ["gemma3:27b-cloud", "qwen3.5:397b-cloud", "qwen3:8b"]
        for p in (mock.patch.dict(os.environ, OLLAMA_MODEL="", LODESTAR_PROVIDER=""),
                  mock.patch.multiple(ai, **AI_REAL | {"list_models": lambda name: self.served, "_post": None})):
            p.start()
            self.addCleanup(p.stop)

    def test_one_is_never_chosen_for_you(self):
        self.assertEqual(ai.pick_from("ollama", self.served), "qwen3:8b")
        self.assertIsNone(ai.pick_from("ollama", ["glm-4.6:cloud", "GPT-OSS:120b-Cloud"]))
        self.assertEqual(ai.pick_from("openrouter", ["some/model-cloud"]), "some/model-cloud")  # Ollama's naming only
        self.assertIn("model qwen3:8b", ai.local_preset())
        self.assertEqual(settings.pref("models")["ollama"], "qwen3:8b")
        self.assertEqual(ai.local_vision_models(), ["qwen3:8b"])  # a screenshot stays here too

    def test_the_local_only_preset_is_refused_when_only_the_cloud_is_left(self):
        before = settings.load()
        self.served = ["glm-4.6:cloud"]
        self.assertIn("NOT applied", ai.local_preset())
        with mock.patch.dict(os.environ, OLLAMA_MODEL="gpt-oss:120b-cloud"):
            said = ai.local_preset()
        self.assertIn("NOT applied", said)
        self.assertIn("OLLAMA_MODEL names gpt-oss:120b-cloud, which runs at ollama.com", said)
        self.assertEqual(settings.load(), before)

    def test_one_you_named_yourself_is_used_and_said_to_run_elsewhere(self):
        with mock.patch.dict(os.environ, LODESTAR_PROVIDER="ollama", OLLAMA_MODEL="gpt-oss:120b-cloud"):
            self.assertEqual((ai.primary()["model"], ai.primary().get("cloud")), ("gpt-oss:120b-cloud", True))
            os.environ["OLLAMA_MODEL"] = "qwen3:8b"
            self.assertNotIn("cloud", ai.primary())


class Calls(unittest.TestCase):
    def setUp(self):
        real = mock.patch.multiple(ai, **AI_REAL)
        real.start()
        self.addCleanup(real.stop)

    def calls(self) -> list:
        """Every way Lodestar asks Ollama: chat, the model list, the link check, the job model."""
        return [lambda: ai._post(ai.PROVIDERS["ollama"]["url"], {}, {"model": "llama3.1", "messages": []}, retries=0),
                lambda: ai.list_models("ollama"), lambda: connections.verify_key("ollama"),
                lambda: jobmodel._post("/api/show", {"model": "llama3.1"})]

    def test_ollama_calls_skip_the_proxy(self):
        with server() as (proxy, proxied), server() as (base, hits), at(base), \
                mock.patch.dict(os.environ, HTTP_PROXY=proxy, http_proxy=proxy, NO_PROXY="", no_proxy=""), \
                mock.patch.object(urllib.request, "_opener", None):  # urllib reads the proxy when it builds its opener
            for call in self.calls():
                call()
        self.assertEqual(proxied, [])
        self.assertEqual(hits, ["POST /v1/chat/completions", "GET /v1/models", "GET /v1/models", "POST /api/show"])

    def test_ollama_calls_never_follow_a_redirect(self):
        with server() as (elsewhere, followed), server(302, elsewhere) as (base, hits), at(base):
            for call in self.calls():
                with contextlib.suppress(RuntimeError, urllib.error.HTTPError):
                    call()
            self.assertNotEqual(connections.verify_key("ollama")["status"], "verified")
        self.assertEqual(followed, [])
        self.assertEqual(len(hits), 5)

    def test_other_providers_keep_urllibs_own_opener(self):
        with mock.patch.object(urllib.request, "urlopen", side_effect=urllib.error.URLError("x")) as real:
            with self.assertRaises(RuntimeError):
                ai._post(ai.PROVIDERS["openai"]["url"], {}, {"model": "m"}, retries=0)
            with self.assertRaises(urllib.error.URLError):
                ai.list_models("openai")
        self.assertEqual(real.call_count, 2)


if __name__ == "__main__":
    unittest.main()
