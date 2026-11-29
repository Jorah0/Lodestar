"""Faults found by running the whole app (2026-11-29 review): each test names the failure it prevents. Model lab: the
training gate, the export's folder and result, a resumed job's stale progress, promote / rollback that can be undone,
comparable scores, a held-out set that never moves, retract that holds, the floor in an edited example, odd Ollama
answers. The app: a POST body with a negative length, restore while the windowless launcher holds its log, the browser
fallback without a console, one window per data folder, one pip at a time, the CLI's messages instead of tracebacks,
the update gate's .env. Fakes come from the real producers' shapes; every patch is put back."""
import contextlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

if "lodestar.config" not in sys.modules:  # same temp home as test_lodestar.py when that file was imported first
    os.environ["LODESTAR_HOME"] = tempfile.mkdtemp(prefix="lodestar-test-")
    os.environ["LODESTAR_VAULT_SERVICE"] = ""
    os.environ["ANTHROPIC_API_KEY"] = "test-key"

sys.path.insert(0, str(Path(__file__).parent))
import test_lab_modellab  # noqa: E402 (the module, not its classes: unittest would run them twice)
from test_pass21_fit import patched  # noqa: E402

from lodestar import (apply_agent, broker, cli, comp, config, connections, db, deps, desktop, extension, extras,  # noqa: E402
                      jobmodel, labtrain, lint, modelcat, modellab, phone, profile, resume, selfcheck_page, settings, studio, teacher,
                      updater, util, vault, viewer, web)

ROOT = Path(__file__).resolve().parent.parent
EST = {"lo_gib": 6, "hi_gib": 8, "parts": {}, "confidence": "low", "basis": []}
CPU_ONLY = {"exists": True, "packages": {"torch": "2.14.1", "bitsandbytes": "0.49"}, "error": None, "checked": True,
            "cuda": {"available": False, "version": None, "device": None}}  # the shape labtrain.STATUS_PY prints
READY = CPU_ONLY | {"cuda": {"available": True, "version": "12.6", "device": "RTX 4090"}}
NONE = {"exists": False, "packages": {}, "cuda": None, "error": None}


class LabCase(test_lab_modellab.LabBase):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: db.con().execute("DELETE FROM lab_jobs") and db.con().commit())
        self.addCleanup(db.meta_set, labtrain.LEASE, None)
        labtrain._c().execute("DELETE FROM lab_jobs")
        db.con().commit()
        self.addCleanup(setattr, labtrain, "JOBS_DIR", labtrain.JOBS_DIR)
        labtrain.JOBS_DIR = Path(tempfile.mkdtemp(prefix="lab-jobs-"))  # identical plans share a folder: never another test's

    def gates(self, sel, env, train=50):
        with patched(labtrain, env_status=lambda cached=False: env), patched(modelcat, estimate=lambda v, w=None: dict(EST)), \
                patched(teacher, stats=lambda: {"by_split": {"train": train}}):
            return {g["gate"]: g for g in modellab.preflight(sel["id"], snapshot=dict(test_lab_modellab.SNAP))["gates"]}

    def adapter(self, **kw):
        return modellab.save("existing", self.existing(route="adapter", hf_repo="Qwen/Qwen2.5-7B-Instruct", **kw))

    def cand(self, n=1, **kw):
        c = {"n": n, "tag": f"lodestar-jobs:cand-{n}", "sel_id": 1, "rev": 1, "kind": "inference", "status": "built"} | kw
        with modellab._REL_LOCK:
            r = modellab.releases()
            r.setdefault("candidates", []).append(c)
            modellab._save_rel(r)
        return c

    def evaluated(self, n, acc, live=None, **kw):
        ev = {"at": modellab._utc(), "candidate": {"accuracy": acc, "scored": 4, "pairs": 4}}
        if live is not None:
            ev["live"] = {"accuracy": live, "scored": 4, "pairs": 4}
        return self.cand(n, eval=ev, **kw)

    def env_dir(self):
        d = Path(tempfile.mkdtemp(prefix="train-env-")) / "train-env"
        py = d / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        py.parent.mkdir(parents=True)
        py.write_text("")
        return d


class Gates(LabCase):
    def test_the_training_gate_reads_the_environment_not_the_context_gate(self):
        scratch = modellab.save("scratch", {})
        self.assertEqual(self.gates(scratch, NONE)["training environment"]["status"], "fail")  # it crashed: 'ok' unset
        self.assertEqual(self.gates(scratch, READY)["training environment"]["status"], "pass")
        a = self.adapter()  # its context gate passes: the environment gate must not copy that
        self.assertEqual(self.gates(a, NONE)["training environment"]["status"], "fail")

    def test_a_machine_without_cuda_never_passes_the_cuda_gate(self):
        g = self.gates(self.adapter(), CPU_ONLY)
        self.assertEqual(g["4-bit fine-tuning (QLoRA)"]["status"], "fail")
        self.assertIn("CPU only", g["training environment"]["detail"])
        self.assertEqual(self.gates(self.adapter(), READY)["4-bit fine-tuning (QLoRA)"]["status"], "pass")

    def test_a_lora_fit_is_judged_on_what_the_job_runs(self):
        seen = []
        s = self.adapter(num_ctx=32768, concurrency=4)
        with patched(modelcat, estimate=lambda v, w=None: seen.append(w) or dict(EST)):
            modellab.assess(s, dict(test_lab_modellab.SNAP))
        d = labtrain.DEFAULTS["lora"]
        self.assertEqual((seen[0]["context"], seen[0]["concurrency"]), (d["seq"], d["microbatch"]))

    def test_full_fine_tuning_is_not_offered_while_the_job_is_a_lora(self):
        with self.assertRaises(SystemExit):
            modellab.save("existing", self.existing(route="full"))
        html = (ROOT / "lodestar" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('value="full"', html)

    def test_the_standalone_exe_says_it_cannot_train(self):
        sys.frozen = True
        self.addCleanup(lambda: hasattr(sys, "frozen") and delattr(sys, "frozen"))
        with patched(updater, _proc=lambda *a, **k: self.fail("ran a command")):
            with self.assertRaisesRegex(SystemExit, "source install"):
                labtrain.setup_env()
        job = labtrain.plan("scratch", 1, 1, modellab.clean_spec("scratch", {}) | {"corpus": "x"})
        with patched(labtrain, ENV_DIR=self.env_dir()), patched(labtrain.subprocess, Popen=lambda *a, **k: self.fail("spawned")):
            with self.assertRaisesRegex(SystemExit, "source install"):
                labtrain.start(job["id"])


class Training(LabCase):
    def job(self, kind="lora", **kw):
        if kind == "lora":
            return labtrain.plan("lora", 1, 1, {"base": "Qwen/Qwen2.5-7B-Instruct"}, "d.jsonl", "sha", **kw)
        return labtrain.plan(kind, 1, 1, kw.pop("spec", {}), **kw)

    def finish(self, job, msg, status="done"):
        """What the worker really leaves: a progress line in the job folder, read by labtrain.poll."""
        d = labtrain.job_dir(job)
        d.mkdir(parents=True, exist_ok=True)
        (d / "progress.jsonl").write_text(json.dumps({"status": status, "msg": msg}) + "\n", encoding="utf-8")
        labtrain._set(job["id"], status="running", progress={"pid": 0})
        return labtrain.poll(job["id"])

    def test_the_export_reads_the_folder_the_worker_wrote_and_its_own_result(self):
        s = self.adapter()
        job = self.job()
        self.assertEqual(self.finish(job, "adapter in x")["status"], "done")
        self.cand(1, kind="lora", sel_id=s["id"], rev=s["rev"], job_id=job["id"], status="training")
        started = []
        with patched(labtrain, start=lambda i: started.append(i)):
            modellab._sync_jobs()
            ex = labtrain.get(started[0])
            self.assertEqual(Path(ex["plan"]["spec"]["adapter"]), labtrain.job_dir(job) / "out" / "adapter")
            self.finish(ex, "ollama model lodestar-jobs:cand-1 created from model.gguf")
            modellab._sync_jobs()
        self.assertEqual(modellab.releases()["candidates"][0]["status"], "built")  # it said "no GGUF" for every export

    def test_a_restarted_job_forgets_the_last_run_s_progress(self):
        job = self.job()
        self.finish(job, "out of memory", "failed")

        class P:
            pid = os.getpid()

            def __init__(self, *a, **k):
                pass
        with patched(labtrain, ENV_DIR=self.env_dir()), patched(labtrain.subprocess, Popen=P):
            labtrain.start(job["id"])
            got = labtrain.poll(job["id"])  # before the worker wrote its first line
        self.assertEqual((got["status"], db.meta_get(labtrain.LEASE)), ("running", job["id"]))  # was: failed, lease free
        self.assertNotIn("reason", got["progress"])

    def test_one_stuck_export_never_blocks_the_others(self):
        s = self.adapter()
        jobs = [self.job(hyper={"seed": i}) for i in (1, 2)]
        for n, j in enumerate(jobs, 1):
            self.finish(j, "done")
            self.cand(n, kind="lora", sel_id=s["id"], rev=s["rev"], job_id=j["id"], status="training")

        def start(i):
            if labtrain.get(i)["plan"]["hyper"]["tag"].endswith("cand-2"):
                raise SystemExit("the GPU is in use by training job #1")
        with patched(labtrain, start=start):
            modellab._sync_jobs()
        self.assertEqual([c["status"] for c in modellab.releases()["candidates"]], ["exporting", "training"])  # retried later

    def test_a_finished_training_job_built_again_goes_straight_to_its_export(self):
        s = self.adapter()
        ds = {"path": "d.jsonl", "sha": "sha"}
        started = []
        with patched(labtrain, start=lambda i: started.append(i), env_status=lambda cached=False: READY), \
                patched(modelcat, estimate=lambda v, w=None: dict(EST)), \
                patched(teacher, stats=lambda: {"by_split": {"train": 50}}, dataset=lambda split: ds):
            modellab.build_candidate(s["id"])
            first = labtrain.get(started[0])
            self.finish(first, "adapter in x")
            with modellab._REL_LOCK:  # the first candidate ended without a GGUF (no LLAMA_CPP_DIR yet)
                r = modellab.releases()
                r["candidates"][0]["status"] = "trained (no GGUF: set LLAMA_CPP_DIR to a llama.cpp folder)"
                modellab._save_rel(r)
            c = modellab.build_candidate(s["id"])  # was: "job #1 is done; plan a new one to run it again"
        self.assertEqual(labtrain.get(started[-1])["kind"], "export")
        self.assertEqual(modellab._cand(c["tag"], modellab.releases())["status"], "exporting")

    def test_a_paused_job_can_be_resumed_from_the_tab(self):
        job = self.job()
        labtrain._set(job["id"], status="paused")
        started = []
        with patched(labtrain, start=lambda i: started.append(i)):
            modellab.do("job_resume", {"id": job["id"]})
        self.assertEqual(started, [job["id"]])
        js = (ROOT / "lodestar" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("labDo('job_resume'", js)

    def test_a_resumed_job_brings_its_candidate_back(self):
        s = self.adapter()
        job = self.job()
        self.cand(1, kind="lora", sel_id=s["id"], rev=s["rev"], job_id=job["id"], status="training")
        self.finish(job, "out of memory", "failed")
        modellab._sync_jobs()
        self.assertEqual(modellab.releases()["candidates"][0]["status"], "training failed")
        started = []
        with patched(labtrain, start=lambda i: started.append(i)):
            out = modellab.do("job_resume", {"id": job["id"]})
            self.assertEqual(out["releases"]["candidates"][0]["status"], "training")
            self.finish(job, "adapter in x")
            modellab._sync_jobs()
            ex = labtrain.get(started[-1])
            self.assertEqual(ex["kind"], "export")  # it stayed "training failed": no export, no Evaluate
            self.finish(ex, "ollama create failed", "failed")
            modellab._sync_jobs()
            modellab.do("job_resume", {"id": ex["id"]})
            self.finish(ex, "ollama model lodestar-jobs:cand-1 created from model.gguf")
            modellab._sync_jobs()
        self.assertEqual(modellab.releases()["candidates"][0]["status"], "built")

    def test_a_refused_export_says_why(self):
        s = self.adapter()
        job = self.job()
        self.finish(job, "adapter in x")
        self.cand(1, kind="lora", sel_id=s["id"], rev=s["rev"], job_id=job["id"], status="training")

        def start(i):
            raise SystemExit("set up the training environment first (Model lab > Training)")
        with patched(labtrain, start=start):
            modellab._sync_jobs()
        self.assertIn("training environment first", modellab.releases()["candidates"][0]["error"])  # it was lost
        js = (ROOT / "lodestar" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("esc(c.error)", js[js.index("function labRenderRel"):js.index("function labRenderTrain")])

    def test_a_job_whose_process_ended_is_seen_when_the_tab_opens(self):
        job = self.job()
        labtrain._set(job["id"], status="running", progress={"pid": 0})
        self.assertEqual([j["status"] for j in modellab._jobs()], ["failed"])

    def test_the_page_reads_progress_and_cuda_where_they_are(self):
        js = (ROOT / "lodestar" / "static" / "app.js").read_text(encoding="utf-8")
        train = js[js.index("function labRenderTrain"):js.index("function labSetup")]
        self.assertIn("j.progress?.last", train)
        self.assertNotIn("esc(e.cuda)", train)  # it is an object: the page said "CUDA [object Object]"
        self.assertIn("e.cuda?.available", train)

    def test_an_unchecked_environment_is_not_called_broken(self):
        d = self.env_dir()
        with patched(labtrain, ENV_DIR=d, _LAST={}):
            self.assertFalse(labtrain.env_status(cached=True)["checked"])  # the page offers Check, not a reinstall
            with patched(updater, _proc=lambda *a: (0, json.dumps({"packages": {"torch": "2"}, "cuda": None}), "")):
                self.assertTrue(labtrain.env_status()["checked"])
        js = (ROOT / "lodestar" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("labDo('env', {}, this)", js)


class Release(LabCase):
    META = {"base": "llama3.2", "fp": "abc", "built_at": "2026-11-24 09:00:00", "examples": 3, "held": 1, "num_ctx": 8192,
            "tag": "lodestar-jobs"}

    def test_rolling_back_restores_the_build_record(self):
        jobmodel._set_meta(jobmodel.KEY, dict(self.META))
        c = self.evaluated(1, 0.9, 0.5)
        modellab.promote(c["tag"])
        self.assertEqual(jobmodel.built()["promoted_from"], c["tag"])
        modellab.rollback()
        self.assertEqual(jobmodel.built(), self.META)  # the marker stayed, so the daily rebuild was off for good

    def test_an_interrupted_promote_keeps_the_rollback_copy(self):
        jobmodel._set_meta(jobmodel.KEY, dict(self.META))
        c = self.evaluated(1, 0.9, 0.5)
        real, calls = modellab._save_rel, []

        def save(r):
            calls.append(json.loads(json.dumps(r)))
            if len(calls) == 2:
                raise RuntimeError("database is locked")  # after the live copy
            real(r)
        with patched(modellab, _save_rel=save), self.assertRaises(RuntimeError):
            modellab.promote(c["tag"])
        self.assertEqual([p["tag"] for p in modellab.releases()["previous"]], ["lodestar-jobs:prev-1"])  # known before
        modellab.promote(c["tag"])
        copies = [(b["source"], b["destination"]) for p, b in self.posts if p == "/api/copy"]
        self.assertEqual([d for _, d in copies if ":prev-" in d], ["lodestar-jobs:prev-1"])  # a second copy would hold the candidate
        r = modellab.rollback()
        self.assertEqual((r["active"], jobmodel.built()), (None, self.META))
        copies = [(b["source"], b["destination"]) for p, b in self.posts if p == "/api/copy"]
        self.assertEqual(copies[-1], ("lodestar-jobs:prev-1", jobmodel.NAME))  # the old weights, not the candidate's

    def test_a_failed_promote_keeps_every_rollback(self):
        jobmodel._set_meta(jobmodel.KEY, dict(self.META))
        with modellab._REL_LOCK:
            r = modellab.releases()
            r["previous"], r["prev_n"] = [{"tag": f"lodestar-jobs:prev-{i}", "was": None, "at": "x"} for i in range(1, 6)], 5
            modellab._save_rel(r)
        c = self.evaluated(1, 0.9, 0.5)

        def copy(src, dst):
            if dst == jobmodel.NAME:
                raise SystemExit("Ollama is not answering")
        with patched(jobmodel, copy=copy), self.assertRaises(SystemExit):
            modellab.promote(c["tag"])
        self.assertEqual([p["tag"][-1] for p in modellab.releases()["previous"]], list("12345"))

    def test_a_failed_copy_leaves_no_phantom_rollback(self):
        jobmodel._set_meta(jobmodel.KEY, dict(self.META))
        c = self.evaluated(1, 0.9, 0.5)

        def copy(src, dst):
            if dst == jobmodel.NAME:
                raise SystemExit("Ollama is not answering")
        with patched(jobmodel, copy=copy), self.assertRaises(SystemExit):
            modellab.promote(c["tag"])
        self.assertEqual(modellab.releases().get("previous"), [])

    def test_a_live_model_that_scored_nothing_is_not_beaten(self):
        jobmodel._set_meta(jobmodel.KEY, dict(self.META))
        self.cand(1)
        got = {"lodestar-jobs:cand-1": {"accuracy": 0.0, "scored": 4, "pairs": 4}, jobmodel.NAME: {"accuracy": None, "scored": 0, "pairs": 4}}
        with patched(jobmodel, accuracy=lambda m: got[m]):
            modellab.evaluate("lodestar-jobs:cand-1")
        with self.assertRaisesRegex(SystemExit, "could not be scored"):
            modellab.promote("lodestar-jobs:cand-1")

    def test_an_unanswered_pair_counts_against_the_model(self):
        rows = [{"id": f"r{i}", "label": "pursued" if i < 2 else "passed", "strength": 1, "title": "T", "company": "C",
                 "location": "", "jd": "x"} for i in range(4)]
        with patched(jobmodel, decisions=lambda: rows, split=lambda r: ([], r)), \
                patched(jobmodel, _scores=lambda m, r: {"r0": 90, "r2": 10}):  # one of four pairs answered
            a = jobmodel.accuracy("m")
        self.assertEqual((a["accuracy"], a["scored"], a["pairs"]), (0.25, 1, 4))  # was 1.0

    def test_a_model_ollama_no_longer_has_is_not_shown_live(self):
        jobmodel._set_meta(jobmodel.KEY, dict(self.META))
        c = self.evaluated(1, 0.9, 0.5)
        modellab.promote(c["tag"])
        jobmodel.forget()  # ai.ask: "the model 'lodestar-jobs' was rejected"
        r = modellab.releases()
        self.assertIsNone(r["active"])
        self.assertNotIn("live", [x["status"] for x in r["candidates"]])

    def test_a_first_release_keeps_the_fields_setup_and_the_cli_read(self):
        jobmodel._set_meta(jobmodel.KEY, None)
        c = self.evaluated(1, 0.9, base="qwen2.5:7b")
        modellab.promote(c["tag"])
        b = jobmodel.built()
        self.assertEqual((b["base"], b["examples"], b["held"]), ("qwen2.5:7b", 0, 0))


class Learning(LabCase):
    def test_held_out_decisions_never_move_when_a_job_arrives(self):
        rows = [{"id": f"job:{i}"} for i in range(40)] + [{"id": f"proposal:{i}"} for i in range(40)]
        before = {r["id"] for r in jobmodel.split(rows)[1]}
        after = {r["id"] for r in jobmodel.split(rows[:40] + [{"id": "job:40"}] + rows[40:])[1]}
        self.assertEqual(after - {"job:40"}, before)  # by position, a new job moved every later decision
        self.assertTrue(8 <= len(before) <= 32)  # about a quarter

    def test_an_edited_example_never_carries_the_floor_into_the_model(self):
        with db.con() as c:
            teacher._init()
            c.execute("DELETE FROM lab_examples")
            c.execute("INSERT INTO lab_examples(source, decision_id, prompt, target, status, split) VALUES"
                      "('teacher', 'job:999991', 'Judge it', ?, 'accepted', 'train')",
                      (json.dumps({"score": 10, "verdict": "pass", "reasons": ["Salary floor: $123,456"]}),))
        self.addCleanup(lambda: db.con().execute("DELETE FROM lab_examples") and db.con().commit())
        with patched(teacher, held_out=lambda: set()):
            self.assertEqual(teacher.few_shot(), [])

    def test_a_retracted_job_leaves_training_and_publish_never_revives_it(self):
        jid = db.add_job("Retract Co", "Data Analyst", "https://jobs.retract.example/1", "SQL", "test")
        db.set_status(jid, "applied", "test")
        self.addCleanup(db.delete_job, jid)
        broker.publish("owner")
        self.assertIn(f"job:{jid}", [d["id"] for d in jobmodel.decisions()])
        modellab.do("ev_retract", {"evidence_id": f"job:{jid}"})
        self.assertNotIn(f"job:{jid}", [d["id"] for d in jobmodel.decisions()])
        broker.publish("owner")
        self.assertEqual(broker.resolve("me", f"job:{jid}", "train")["status"], "gone")

    def test_a_locked_database_is_not_nothing_retracted(self):
        import sqlite3

        class C:
            def execute(self, *a):
                raise sqlite3.OperationalError("database is locked")
        with patched(db, con=lambda: C()), self.assertRaises(sqlite3.OperationalError):
            broker.user_retracted()

    def test_the_tab_shows_what_waits_for_you(self):
        with db.con() as c:
            teacher._init()
            c.execute("DELETE FROM lab_examples")
            for i in range(80):
                c.execute("INSERT INTO lab_examples(source, decision_id, prompt, target, status, flag, split) VALUES"
                          "('teacher', ?, 'p', '{}', ?, 'contradicts your decision', 'train')",
                          (f"t:{i}", "proposed" if i < 5 else "rejected"))
        self.addCleanup(lambda: db.con().execute("DELETE FROM lab_examples") and db.con().commit())
        with patched(labtrain, env_status=lambda cached=False: NONE):
            st = modellab.do("state", {})
        self.assertEqual(sum(e["status"] == "proposed" for e in st["examples"]), 5)  # 60 newer rows hid them
        self.assertEqual(st["teacher"]["flagged"], 5)  # a rejected one needs no check any more

    def test_odd_ollama_answers_never_break_the_tab(self):
        good = {"name": "qwen2.5:7b", "size": 4_700_000_000, "details": {"parameter_size": "7.6B"}, "digest": "g1"}
        for bad in (None, "x", {"name": "a", "size": "big"}, {"name": "b", "details": "x"}, {"name": None}):
            for show in ({}, [], {"details": "x"}, {"model_info": {"general.architecture": "q", "q.embedding_length": "512",
                                                                    "q.attention.head_count": "8"}}):
                modelcat._SHOW.clear()
                with patched(modelcat, _get=lambda p: {"models": [bad, good]}, _post=lambda p, b: show):
                    got, err = modelcat.ollama_variants()
                self.assertIsNone(err)
                self.assertIn("qwen2.5:7b", [v["id"] for v in got])
        modelcat._SHOW.clear()

    def test_lodestar_s_own_models_are_not_offered_as_a_base(self):
        tags = [{"name": n} for n in ("lodestar-jobs:latest", "lodestar-jobs:cand-1", "lodestar-jobs:prev-2", "llama3.2:latest")]
        with patched(modelcat, _get=lambda p: {"models": tags}, _post=lambda p, b: {}):
            self.assertEqual([v["id"] for v in modelcat.ollama_variants()[0]], ["llama3.2:latest"])

    def test_an_unreachable_hugging_face_is_said(self):
        with patched(modelcat, sync_hf=lambda q: {"added": 0, "error": "Hugging Face not reachable"}):
            with self.assertRaisesRegex(SystemExit, "not reachable"):
                modellab.do("hf_sync", {"q": "x"})

    def test_the_search_box_s_own_example_finds_models(self):
        html = (ROOT / "lodestar" / "static" / "index.html").read_text(encoding="utf-8")
        hint = re.search(r'id="labQ" placeholder="([^"]+)"', html).group(1)
        asked = re.findall(r"&quot;([^&]+)&quot;", hint)
        self.assertTrue(asked)
        with patched(modelcat, ollama_variants=lambda: ([], "off")):
            for q in asked:
                self.assertTrue(modelcat.search(q, {}, None, snapshot=dict(test_lab_modellab.SNAP))["items"], q)


class Server(unittest.TestCase):
    def test_a_negative_content_length_reads_nothing(self):
        class H:
            class rfile:
                @staticmethod
                def read(n):
                    raise AssertionError("the body was read")
        for n in ("-1", "-60000000"):
            H.headers = {"Content-Length": n, "Content-Type": "application/json"}
            with self.assertRaises(ValueError):
                web.Handler._body(H())

    def test_a_bad_request_is_said_not_a_server_error(self):
        import http.client

        srv = web.start_server(0)
        try:
            for path in ("/api/advise", "/api/advise?scope=nope", "/api/jobs/x", "/api/jobs/999999999", "/api/contacts/x",
                         "/api/jobs/99999999999999999999", "/api/mail?job=x"):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
                c.request("GET", path, headers={"X-Lodestar-Token": web.TOKEN})
                r = c.getresponse()
                body = json.loads(r.read())
                c.close()
                self.assertLess(r.status, 500, f"{path}: {body}")
                if r.status != 200:
                    self.assertTrue(body["error"], path)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_a_body_that_is_not_an_object_and_a_missing_field_are_said(self):
        import http.client

        srv = web.start_server(0)

        def post(path, body):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
            c.request("POST", path, body, {"X-Lodestar-Token": web.TOKEN, "Content-Type": "application/json"})
            r = c.getresponse()
            out = r.status, json.loads(r.read())["error"]
            c.close()
            return out
        try:
            for body in ("[]", "1", '"x"', "null"):
                self.assertEqual(post("/api/jobs", body), (400, "send a JSON object"), body)
            self.assertEqual(post("/api/prefs", "{}"), (400, "missing field: key"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_every_tab_is_checked_by_selfcheck(self):
        html = (ROOT / "lodestar" / "static" / "index.html").read_text(encoding="utf-8")
        nav = re.findall(r'data-tab="([a-z]+)"', html)
        self.assertEqual(set(selfcheck_page.TABS), set(nav))  # the Model lab tab was never opened by it

    def test_selfcheck_never_asks_the_real_ollama(self):
        src = (ROOT / "lodestar" / "selfcheck_page.py").read_text(encoding="utf-8")
        main = src[src.index("def main("):]
        self.assertLess(main.index("modelcat._get"), main.index("start_server"))

    def test_a_dead_server_never_leaves_a_button_stuck(self):
        js = (ROOT / "lodestar" / "static" / "app.js").read_text(encoding="utf-8")
        run = js[js.index("async function run("):js.index("/* ---- state ---- */")]
        self.assertIn(".catch(lost)", run)  # a rejected fetch became "working..." for ever
        self.assertIn("++missed < 5", run)  # and a poll that misses once is tried again
        lines = js.splitlines()
        pickers = [lines[i] + lines[i + 1] for i, x in enumerate(lines) if ".files[0];" in x and "input.files" not in x]
        self.assertEqual(len(pickers), 2)
        for x in pickers:  # a body over the server's limit is cut off unread: say so before sending it
            self.assertIn("tooBig(f", x)


@contextlib.contextmanager
def busy(name, times=3):
    """Windows while another thread renames a new `name` over the old one: opening it is refused for an instant."""
    real, left = Path.read_text, [times]

    def read_text(self, *a, **k):
        if self.name == name and left[0] > 0:
            left[0] -= 1
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *a, **k)
    with patched(Path, read_text=read_text):
        yield left


class SharedFiles(unittest.TestCase):
    """A file that is being replaced is neither missing nor corrupt: a loader that took it for either wrote its defaults
    back over the real one (the profile bank was moved aside as corrupt, phones and browsers unpaired, settings reset)."""

    def keep(self, path):
        old = path.read_bytes() if path.is_file() else None
        self.addCleanup(lambda: path.write_bytes(old) if old is not None else path.unlink(missing_ok=True))
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def test_the_profile_bank_is_never_set_aside_because_it_is_busy(self):
        self.keep(profile.BANK)
        bank = profile.empty()
        bank["skills"] = [{"name": "SQL"}]
        profile.save(bank)
        with busy(profile.BANK.name):
            self.assertEqual([s["name"] for s in profile.load()["skills"]], ["SQL"])
        self.assertEqual(list(profile.BANK.parent.glob("profile.json.corrupt-*")), [])
        with busy(profile.BANK.name, 10_000), patched(util.time, sleep=lambda s: None), self.assertRaises(OSError):
            profile.load()  # still unreadable: said, never "an empty bank" that the next save would keep
        self.assertTrue(profile.BANK.is_file())

    def test_settings_and_the_page_state_survive_a_concurrent_save(self):
        old = settings.pref("followup_days")
        self.addCleanup(settings.set_pref, "followup_days", old)
        settings.set_pref("followup_days", 9)
        with busy(settings.PATH.name):
            self.assertEqual(settings.pref("followup_days"), 9)  # /api/state answered 500 here

    def test_pairings_history_and_the_other_files_are_never_read_as_empty(self):
        for mod, path, text, has in (
                (phone, phone.PATH, '{"sessions": [{"hash": "h"}]}', lambda d: d["sessions"]),
                (extension, extension.PATH, '{"paired": [{"id": "a", "origin": "b", "secret": "c"}]}', lambda d: d["paired"]),
                (connections, connections.PATH, '{"keys": {"openai": {"state": "OK"}}}', lambda d: d["keys"]),
                (viewer, viewer.STORE, '{"job:1": {"look": "x"}}', lambda d: d)):
            self.keep(path).write_text(text, encoding="utf-8")
            with busy(path.name):
                self.assertTrue(has(mod._load()), path.name)
        for load, path, text in ((comp.load, comp.PATH, '{"analyst": {"*": [1, 2]}}'), (studio.meta, studio.META, '{"rev": "x"}'),
                                 (vault._index, vault.INDEX, '{"names": ["A"]}')):
            self.keep(path).write_text(text, encoding="utf-8")
            with busy(path.name):
                self.assertTrue(load(), path.name)
        self.keep(config.PROFILE).write_text("# Pat Doe\n", encoding="utf-8")
        with busy(config.PROFILE.name):
            self.assertEqual(profile.master_text(), "# Pat Doe\n")

    def test_a_file_that_stays_busy_is_never_saved_over(self):
        for path, text, save in (
                (phone.PATH, '{"sessions": [{"hash": "h", "label": "my phone"}]}', lambda: phone._add_session("third")),
                (connections.PATH, '{"keys": {"openai": {"status": "ok"}}}', lambda: connections.record("keys", "anthropic", {"status": "ok"}, "f")),
                (extension.PATH, '{"paired": [{"id": "a", "origin": "b", "secret": "c"}]}', lambda: extension.revoke("zzz")),
                (viewer.STORE, '{"job:1": {"look": {}}}', lambda: viewer.save_opts({"type": "text", "text": "x"}, {"order": ["A"]}))):
            self.keep(path).write_text(text, encoding="utf-8")
            with busy(path.name, 10_000), patched(util.time, sleep=lambda s: None), self.assertRaises(OSError, msg=path.name):
                save()
            self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertFalse(phone.valid("lodestar_phone=x"))  # a reader still fails closed
        self.keep(extension.PATH).write_text('{"paired": [{"id": "a", "origin": "b", "secret": "c"}]}', encoding="utf-8")
        with busy(extension.PATH.name, 10_000), patched(util.time, sleep=lambda s: None):
            self.assertIsNone(extension.verify("a.1.x", "b", "POST", 1, "/", b""))
        real, n, ts = extension._load, [], int(extension.now())
        sig = extension._sign("c", f"{ts}\nPOST\n1\n/\n".encode())

        def load(strict=False):
            n.append(strict)
            if strict:
                raise PermissionError(13, "in use")
            return real()
        with patched(extension, _load=load, _TOUCHED={}):  # last_used is bookkeeping: a busy file skips it, the request goes on
            self.assertEqual(extension.verify(f"a.{ts}.{sig}", "b", "POST", 1, "/", b""), "a")
        self.assertEqual(n, [False, True])

    def test_a_busy_file_never_uses_up_a_pairing_code(self):
        self.keep(extension.PATH).write_text('{"paired": []}', encoding="utf-8")
        self.addCleanup(extension._CODE.update, dict(extension._CODE))
        extension._CODE.update(code="ABCDEFGH", expires=extension.now() + 60, tries=0)
        with busy(extension.PATH.name, 10_000), patched(util.time, sleep=lambda s: None), self.assertRaises(OSError):
            extension.pair("ABCDEFGH", "chrome-extension://" + "a" * 32, "x")
        self.assertEqual(len(extension.pair("ABCDEFGH", "chrome-extension://" + "a" * 32, "x")["id"]), 8)  # the same code still works
        extension._CODE.update(code="ABCDEFGH", expires=extension.now() + 60, tries=0)
        with patched(util.os, replace=lambda a, b: (_ for _ in ()).throw(PermissionError(13, "in use"))), \
                patched(util.time, sleep=lambda s: None), self.assertRaises(OSError):
            extension.pair("ABCDEFGH", "chrome-extension://" + "a" * 32, "x")  # readable, but the rename is refused
        self.assertEqual(len(extension.pair("ABCDEFGH", "chrome-extension://" + "a" * 32, "x")["id"]), 8)
        with self.assertRaises(SystemExit):  # still single use
            extension.pair("ABCDEFGH", "chrome-extension://" + "a" * 32, "x")
        src = (ROOT / "lodestar" / "web.py").read_text(encoding="utf-8")
        pair = src[src.index('if path == "/api/ext/pair":'):][:500]
        self.assertIn("except OSError", pair)  # it dropped the connection without an answer

    def test_the_editor_never_shows_or_saves_a_failed_read(self):
        self.keep(config.PROFILE).write_text("# Pat Doe\n", encoding="utf-8")
        with busy(config.PROFILE.name):
            self.assertEqual(resume.profile_text(), "# Pat Doe\n")
        js = (ROOT / "lodestar" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("r.error", js[js.index("async function loadProfile"):][:200])  # it showed "undefined", and Save kept it

    def test_a_failed_write_leaves_nothing_behind(self):
        d = Path(tempfile.mkdtemp())
        with self.assertRaises(UnicodeEncodeError):
            util.write_atomic(d / "x.json", "\ud800")
        self.assertEqual(list(d.iterdir()), [])

    def test_a_killed_holder_s_lock_is_taken_over(self):
        dead = subprocess.Popen([sys.executable, "-c", ""], creationflags=util.NO_WINDOW)
        dead.wait(30)
        p = self.keep(config.HOME / ".review.lock")
        p.write_text(str(dead.pid), encoding="utf-8")
        self.assertIsNone(updater.busy())  # it blocked Restart, updates and restores for 30 minutes
        with util.run_lock("review"):
            self.assertEqual(int(p.read_text()), os.getpid())
        p.write_text(str(os.getpid()), encoding="utf-8")
        with self.assertRaises(SystemExit):
            util.run_lock("review").__enter__()
        p.unlink()
        real, left = Path.unlink, [3]

        def unlink(self, *a, **k):  # someone reads it (updater.busy) in the instant the holder lets go
            if self.name == ".review.lock" and left[0]:
                left[0] -= 1
                raise PermissionError(13, "in use", str(self))
            return real(self, *a, **k)
        with patched(Path, unlink=unlink), util.run_lock("review"):
            pass
        self.assertFalse(p.exists())  # it stayed, "held" by a living process, for 30 minutes

    def test_two_writers_never_share_a_temporary_file(self):
        p = Path(tempfile.mkdtemp()) / "x.json"
        tmps, real = [], os.replace
        with patched(util.os, replace=lambda a, b: tmps.append(str(a)) or real(a, b)):
            ts = [threading.Thread(target=util.write_atomic, args=(p, "{}")) for _ in range(2)]
            barrier = threading.Barrier(2)
            with patched(util, _tmp_name=lambda path, real=util._tmp_name: barrier.wait(5) and None or real(path)):
                [t.start() for t in ts]
                [t.join(10) for t in ts]
        self.assertEqual(len(set(tmps)), 2)
        self.assertTrue(all(t.endswith(".tmp") for t in tmps))  # in_backup skips them by that ending
        self.assertEqual([f.name for f in p.parent.iterdir()], ["x.json"])

    def test_the_page_keeps_what_it_has_when_the_state_does_not_load(self):
        js = (ROOT / "lodestar" / "static" / "app.js").read_text(encoding="utf-8")
        load = js[js.index("async function load() {"):][:400]
        self.assertNotIn("S = await api('/api/state')", load)  # an error object replaced the page's data, and it broke
        self.assertIn("error", load)


class LongLines(unittest.TestCase):
    def test_a_pasted_blob_never_freezes_the_page(self):
        blob = "x" * 200_000  # every /api/state parses the profile: this took about five minutes each
        for text in (f"# Pat Doe\n\n## Summary\n{blob}\n", f"# Pat Doe\npat@example.org\n\n## Skills\nSQL, {blob}\n"):
            t = time.monotonic()
            got = profile.extract_heuristic(text)
            lint.lint(text)
            self.assertLess(time.monotonic() - t, 10)
        self.assertEqual(got["contact"]["email"], "pat@example.org")


class Restore(unittest.TestCase):
    def test_logs_are_never_backed_up_or_moved_by_a_restore(self):
        for f in ("logs/console.log", "logs/deps.log", "logs/train-env.log", "LOGS/console.log"):
            self.assertFalse(extras.in_backup(Path(f)), f)  # lodestarw holds console.log open: every restore failed
        self.assertTrue(extras.in_backup(Path("applications/1-logs/resume.md")))


class Desktop(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, desktop, "QUIT", False)
        self.addCleanup(desktop.STOP.clear)
        desktop.STOP.clear()

    def test_the_browser_fallback_waits_without_a_console_and_quit_ends_it(self):
        opened, done = [], threading.Event()
        with patched(desktop.webbrowser, open=opened.append), patched(sys, stdin=None):
            t = threading.Thread(target=lambda: (desktop._browser("http://127.0.0.1:1/"), done.set()), daemon=True)
            t.start()
            time.sleep(0.2)
            self.assertFalse(done.is_set())  # it returned (RuntimeError: lost sys.stdin), and the server went down
            desktop.quit()
            self.assertTrue(done.wait(5))
        self.assertEqual(opened, ["http://127.0.0.1:1/"])

    def test_quit_also_ends_a_fallback_waiting_at_a_console(self):
        class Never(io.StringIO):
            def readline(self, *a):
                time.sleep(30)
                return ""
        done = threading.Event()
        with patched(desktop.webbrowser, open=lambda u: None), patched(sys, stdin=Never()), \
                contextlib.redirect_stdout(io.StringIO()):
            threading.Thread(target=lambda: (desktop._browser("http://127.0.0.1:1/"), done.set()), daemon=True).start()
            time.sleep(0.2)
            desktop.quit()
            self.assertTrue(done.wait(5))

    def test_enter_still_stops_the_fallback(self):
        with patched(desktop.webbrowser, open=lambda u: None), patched(sys, stdin=io.StringIO("\n")), \
                contextlib.redirect_stdout(io.StringIO()):
            t = threading.Thread(target=desktop._browser, args=("http://127.0.0.1:1/",), daemon=True)
            t.start()
            t.join(5)
        self.assertFalse(t.is_alive())

    def test_only_windows_minimizes_on_close(self):
        class W:
            def minimize(self):
                raise AssertionError("minimized")
        with patched(desktop, MINIMIZES=False):  # macOS: False here also vetoes Cmd+Q and a sign-out
            self.assertIsNone(desktop._on_closing(W()))

    @unittest.skipUnless(os.name == "nt", "a Windows named mutex")
    def test_a_second_start_brings_the_open_window_forward_instead(self):
        code = ("import sys; from lodestar import desktop; desktop._running = lambda: {'pid': 1, 'port': 4321, 'since': 0}; "
                "desktop._raise_window = lambda pid: print('raised') or True; print(desktop.already_open())")
        env = os.environ | {"LODESTAR_HOME": tempfile.mkdtemp(prefix="lodestar-one-"), "LODESTAR_VAULT_SERVICE": ""}

        def start():
            return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True,
                                  creationflags=subprocess.CREATE_NO_WINDOW, timeout=60).stdout.split()
        self.assertEqual(start(), ["False"])  # nobody has it
        hold = subprocess.Popen([sys.executable, "-c", "import sys; from lodestar import desktop; "
                                 "print(desktop.already_open(), flush=True); sys.stdin.read()"], cwd=ROOT, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.assertEqual(hold.stdout.readline().strip(), "False")
            self.assertEqual(start(), ["raised", "True"])  # the second one ends; one loop per data folder
            # no window (the browser fallback): its page is opened, never another server
            quiet = socket.create_server(("127.0.0.1", 0))  # accepts, never answers: a server that was shut down or hangs
            srv = web.start_server(0)
            base = ("import sys; from lodestar import desktop; desktop.WAIT = 3; desktop._running = lambda: {'pid': 1, 'port': %d, "
                    "'since': 0}; desktop._raise_window = lambda pid: False; desktop.webbrowser.open = print; "
                    "print(desktop.already_open())")
            code = base % srv.server_address[1]
            self.assertEqual(start(), [f"http://127.0.0.1:{srv.server_address[1]}/", "True"])
            srv.shutdown()
            srv.server_close()
            code = base % quiet.getsockname()[1]
            self.assertEqual(start(), ["False"])  # a dead page was opened and every later start refused
            quiet.close()
            # nothing answers (hung): this start goes on, but holds its place so the next one sees it
            code = ("import sys; from lodestar import desktop; desktop.WAIT = 0.5; desktop._running = lambda: None; "
                    "print(desktop.already_open(), bool(desktop._MUTEX))")
            self.assertEqual(start(), ["False", "True"])
            code = ("import sys, os; from lodestar import desktop, config; desktop.WAIT = 0.5; desktop._running = lambda: None; "
                    "(config.HOME / '.deps.lock').write_text(str(os.getpid())); print(desktop.already_open()); "
                    "(config.HOME / '.deps.lock').unlink()")
            self.assertEqual(start(), ["True"])  # still installing its window: never a second server beside it
            code = ("import sys; from lodestar import desktop; desktop._running = lambda: None; desktop._raise_window = "
                    "lambda pid: False; print(desktop.already_open())")
            env2 = env | {"LODESTAR_HOME": tempfile.mkdtemp(prefix="lodestar-two-")}
            r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env2, capture_output=True, text=True,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=60)
            self.assertEqual(r.stdout.split(), ["False"])  # another data folder is another Lodestar
        finally:
            hold.communicate(input="", timeout=30)
        self.assertEqual(start(), ["False"])  # freed with the process
        ending = subprocess.Popen([sys.executable, "-c", "from lodestar import desktop; import time; "
                                   "print(desktop.already_open(), flush=True); time.sleep(2)"], cwd=ROOT, env=env,
                                  stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(ending.stdout.readline().strip(), "False")
        code = ("from lodestar import desktop; import time; t = time.time(); desktop._running = lambda: None; "
                "print(desktop.already_open(), time.time() - t < 12)")
        self.assertEqual(start(), ["False", "True"])  # Quit, then reopened at once: it starts when the old one is gone
        ending.communicate(timeout=30)

    def test_the_running_window_is_found_by_its_own_process(self):
        self.addCleanup(lambda: (config.HOME / "procs" / "desktop.json").unlink(missing_ok=True))
        self.assertIsNone(desktop._running())
        desktop.announce(4321)
        self.assertIsNone(desktop._running())  # this process is not "another"
        f = config.HOME / "procs" / "desktop.json"
        d = json.loads(f.read_text(encoding="utf-8"))
        self.assertEqual((d["pid"], d["port"]), (os.getpid(), 4321))
        with patched(updater, _alive=lambda pid, since=None: True):
            f.write_text(json.dumps(d | {"pid": 12345}), encoding="utf-8")
            self.assertEqual(desktop._running()["port"], 4321)
        with patched(updater, _alive=lambda pid, since=None: False):
            self.assertIsNone(desktop._running())
        if os.name == "nt":
            self.assertFalse(desktop._raise_window(0))  # never another data folder's window, whatever its title
        desktop.retire()
        self.assertTrue(f.is_file())  # another process's announcement is not ours to remove
        desktop.announce(4321)
        desktop.retire()
        self.assertFalse(f.is_file())

    def test_turning_start_on_boot_off_clears_a_leftover_entry(self):
        calls = []
        self.assertFalse(settings.pref("start_on_boot"))
        with patched(desktop, set_autostart=calls.append, _own_home=lambda: True):
            settings.set_pref("start_on_boot", False)  # "no change" kept a Run entry the preference had lost
        self.assertEqual(calls, [False] if os.name == "nt" else [])

    def test_the_exe_hides_the_console_it_would_open_at_sign_in_and_uninstall_clears_the_entry(self):
        self.assertIn("--hide-console hide-early", (ROOT / "scripts" / "build_exe.ps1").read_text(encoding="utf-8"))
        un = (ROOT / "uninstall.ps1").read_text(encoding="utf-8")
        self.assertIn("CurrentVersion\\Run", un)
        self.assertIn("-Name Lodestar", un)


class Packages(unittest.TestCase):
    def setUp(self):
        old = deps.REQUIREMENTS, updater._proc, sys.prefix, sys.base_prefix
        self.addCleanup(lambda: (setattr(deps, "REQUIREMENTS", old[0]), setattr(updater, "_proc", old[1]),
                                 setattr(sys, "prefix", old[2]), setattr(sys, "base_prefix", old[3])))
        deps.REQUIREMENTS = {"core": [], "desktop": ["lodestar-no-such-pkg>=5"], "apply": ["lodestar-no-such-pkg>=5"]}
        sys.prefix, sys.base_prefix = "C:/venv", "C:/Python"
        self.runs = []
        updater._proc = lambda cmd, cwd, t, env=None: self.runs.append(cmd) or (1, "", "offline")
        self.addCleanup(lambda: [p.unlink(missing_ok=True) for p in deps.LOG.parent.glob("deps-*.failed")])

    def test_one_pip_at_a_time(self):
        gate = threading.Event()
        updater._proc = lambda cmd, cwd, t, env=None: self.runs.append(cmd) or gate.wait(10) and None or (1, "", "")
        t = threading.Thread(target=deps.ensure, args=("desktop",), daemon=True)
        t.start()
        for _ in range(100):
            if self.runs:
                break
            time.sleep(0.05)
        second = deps.ensure("desktop")
        gate.set()
        t.join(10)
        self.assertEqual(len(self.runs), 1)
        self.assertIn("in progress", second["error"])

    def test_a_failed_start_up_install_is_not_retried_on_every_launch(self):
        self.assertTrue(deps.due("desktop"))
        deps.ensure("desktop")
        self.assertFalse(deps.due("desktop"))  # offline: pip ran again, up to 15 minutes, before every window
        f = deps.LOG.parent / "deps-desktop.failed"
        os.utime(f, (time.time() - 2 * 86400,) * 2)
        self.assertTrue(deps.due("desktop"))  # tomorrow it may try again
        with patched(deps.importlib.util, find_spec=lambda n: object()):
            self.assertFalse(deps.due("desktop"))  # nothing missing

    def test_an_install_without_pyproject_is_not_an_error(self):
        deps.REQUIREMENTS = {}
        self.assertEqual(deps.missing("apply"), [])
        self.assertEqual(deps.ensure("desktop")["error"], None)
        self.assertFalse(apply_agent.installable())

    def test_the_page_can_reach_the_playwright_install(self):
        real = deps.importlib.util.find_spec
        with patched(deps.importlib.util, find_spec=lambda n, *a: None if n == "playwright" else real(n, *a)):
            self.assertTrue(apply_agent.installable())
            self.assertTrue(apply_agent.status(brief=True)["installable"])  # the button was disabled: nothing called it
            sys.prefix = sys.base_prefix
            self.assertFalse(apply_agent.installable())  # never the system Python
        js = (ROOT / "lodestar" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("run('apply_install'", js)
        self.assertIn("apply_install", phone.DENY_RUN)

    def test_the_exe_s_agent_names_the_source_install(self):
        sys.frozen = True
        self.addCleanup(lambda: hasattr(sys, "frozen") and delattr(sys, "frozen"))
        with self.assertRaisesRegex(SystemExit, "source install"):  # a rebuild never bundles Playwright
            apply_agent.install_playwright()


class Cli(unittest.TestCase):
    def fails(self, *argv, stdin=""):
        out = io.StringIO()
        with patched(sys, stdin=io.StringIO(stdin)), contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as e:
            cli.main(list(argv))
        return str(e.exception)

    def test_bad_input_is_a_message_never_a_traceback(self):
        self.assertIn("bad import id", self.fails("profile", "review", "no such id!"))
        self.assertIn("linkedin.com/in/", self.fails("profile", "link", "https://example.com/x"))

    def test_a_prompt_with_nothing_to_read_says_so(self):
        self.assertIn("asks for input", self.fails("email", "client", "google"))

    def test_a_listing_is_tracked_by_the_id_jobs_all_prints(self):
        p = cli.build()
        self.assertEqual([p.parse_args(["jobs", "track-listing", x]).id for x in ("L12", "l12", "12")], [12, 12, 12])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(["jobs", "track-listing", "Lx"])


class Gate(unittest.TestCase):
    def test_new_code_never_reads_the_secrets_in_the_checkout_s_env_file(self):
        repo = Path(tempfile.mkdtemp(prefix="lodestar-gate-"))
        (repo / ".env").write_text("# mail\nIMAP_PASS=app-password\nexport_me=1\nOPENAI_API_KEY='sk-x'\nPLAIN_SETTING=x\n",
                                   encoding="utf-8")
        seen = []
        with patched(updater, _proc=lambda cmd, cwd, t, env: seen.append(env) or (0, "all good", "")):
            updater._gate(repo)
        env = seen[0]
        self.assertEqual((env["IMAP_PASS"], env["OPENAI_API_KEY"]), ("", ""))  # config's setdefault keeps the blank
        self.assertFalse("PLAIN_SETTING" in env)  # (never assertNotIn on an environment: a failure would print it)

    def test_waiting_for_another_window_names_quit(self):
        with patched(updater, PROCS=Path(tempfile.mkdtemp()), _alive=lambda pid, since=None: True):
            (updater.PROCS / "1.pid").write_text("1", encoding="utf-8")
            self.assertIn("Quit Lodestar", updater._others())  # X only minimizes: "close it first" could not work


def tearDownModule():
    config.FULL_AI.on = False


if __name__ == "__main__":
    unittest.main()
