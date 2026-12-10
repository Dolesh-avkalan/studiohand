# SPDX-License-Identifier: GPL-3.0-or-later
"""Gateway 9.9 `job`: approved scripts on the PC, outside Blender — offline.
Real (tiny) processes run with the test's own Python; nothing needs Blender or a GPU."""
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gw99", str(ROOT / "gateway" / "gateway.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
sys.path.insert(0, str(ROOT / "client"))
import client as cl  # noqa: E402


def sha(text):
    return hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()


ECHO = '''import json, os, sys
print(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "file": __file__,
                  "job_id": os.environ.get("JOB_ID"), "project": os.environ.get("JOB_PROJECT"),
                  "token_visible": "MY_API_TOKEN" in os.environ,
                  "extra": os.environ.get("JOB_EXTRA")}))
print("to stderr", file=sys.stderr)
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        (self.repo / "jobs").mkdir(parents=True)
        self.managed = self.tmp / "managed"
        self.cfg = {**gw.DEFAULTS, "project_root": str(self.tmp / "local"),
                    "jobs_dir": str(self.repo / "jobs"), "allow_tiers": ["A", "B", "C"],
                    "managed_root": str(self.managed), "job_python": sys.executable,
                    "job_approvals": str(self.tmp / "cfg" / "job_approvals.json"),
                    "job_foreground_max": 30, "job_env": {"JOB_EXTRA": "yes"}}
        self._open_blend_dir = gw._open_blend_dir
        gw._open_blend_dir = lambda cfg: None
        gw._JOBS.clear()
        os.environ["MY_API_TOKEN"] = "secret"

    def tearDown(self):
        gw._open_blend_dir = self._open_blend_dir
        os.environ.pop("MY_API_TOKEN", None)
        for j in list(gw._JOBS.values()):       # never leave a test process running
            if not j["done"]:
                gw._kill_tree(j["proc"].pid)

    def add_job(self, name, source, approve=True, listed=True, timeout=None):
        (self.repo / "jobs" / f"{name}.py").write_bytes(source.replace("\r\n", "\n").encode())
        man = self.repo / "jobs" / "manifest.json"
        m = json.loads(man.read_text()) if man.exists() else {}
        if listed:
            m[name] = {"sha256": sha(source), "desc": f"test job {name}"}
            if timeout:
                m[name]["timeout"] = timeout
        man.write_text(json.dumps(m))
        if approve:
            a = Path(self.cfg["job_approvals"])
            a.parent.mkdir(parents=True, exist_ok=True)
            cur = json.loads(a.read_text()) if a.exists() else {}
            cur[name] = {"sha256": sha(source)}
            a.write_text(json.dumps(cur))

    def run_cmd(self, ctype, payload, project="demo"):
        return gw.handle(self.cfg, {"type": ctype, "project": project, "payload": payload}, "c1")

    def job(self, name, **kw):
        return self.run_cmd("job", {"script": name, **kw})

    def wait_done(self, jid, seconds=15):
        end = time.time() + seconds
        while time.time() < end:
            out, _ = self.run_cmd("job_status", {"id": jid})
            if out["status"] == "ok" and out["result"]["state"] != "running":
                return out["result"]
            time.sleep(0.2)
        self.fail(f"job {jid} did not end")


class Gates(Base):
    def test_tiers(self):
        self.assertEqual((gw.TIERS["job"], gw.TIERS["job_status"]), ("C", "A"))

    def test_tier_c_must_be_allowed(self):
        self.add_job("echo", ECHO)
        self.cfg["allow_tiers"] = ["A", "B"]
        out, _ = self.job("echo")
        self.assertEqual(out["status"], "error")
        self.assertIn("not allowed", out["error"])

    def test_needs_job_python(self):
        self.add_job("echo", ECHO)
        for py in (None, str(self.tmp / "nope.exe")):
            self.cfg["job_python"] = py
            out, _ = self.job("echo")
            self.assertEqual(out["status"], "error")

    def test_runs_when_listed_matching_and_approved(self):
        self.add_job("echo", ECHO)
        out, _ = self.job("echo", args=["@/ai/x.json", "--win", "10"])
        self.assertEqual(out["status"], "ok", out)
        r = out["result"]
        self.assertEqual((r["state"], r["exit_code"]), ("done", 0))
        got = json.loads(r["stdout_tail"].strip().splitlines()[-1])
        mdir = os.path.realpath(self.managed / "demo")
        self.assertEqual(os.path.realpath(got["cwd"]), mdir)          # only the project folder
        self.assertEqual(os.path.realpath(got["argv"][0]), os.path.realpath(
            self.managed / "demo" / "ai" / "x.json"))                 # @/ expanded
        self.assertEqual(got["argv"][1:], ["--win", "10"])
        self.assertEqual((got["project"], got["extra"]), ("demo", "yes"))
        self.assertTrue(got["job_id"].startswith("echo-"))
        self.assertFalse(got["token_visible"])                        # secrets are not passed on
        self.assertIn("to stderr", r["stderr_tail"])
        self.assertFalse(os.path.realpath(got["file"]).startswith(str(self.repo.resolve())))
        self.assertTrue((self.managed / "demo" / "_jobs" / f"{r['id']}.json").is_file())

    def test_hash_mismatch_with_manifest_is_refused(self):
        self.add_job("echo", ECHO)
        (self.repo / "jobs" / "echo.py").write_text(ECHO + "\nprint('tampered')\n")
        out, _ = self.job("echo")
        self.assertEqual(out["status"], "error")
        self.assertIn("manifest", out["error"])

    def test_edited_after_approval_is_refused_until_approved_again(self):
        self.add_job("echo", ECHO)
        new = ECHO + "\n# changed\n"
        self.add_job("echo", new, approve=False)        # manifest follows, approval does not
        out, _ = self.job("echo")
        self.assertEqual(out["status"], "error")
        self.assertIn("changed since it was approved", out["error"])
        self.assertIn("Studiohand window", out["error"])

    def test_not_approved_is_refused(self):
        self.add_job("echo", ECHO, approve=False)
        out, _ = self.job("echo")
        self.assertEqual(out["status"], "error")
        self.assertIn("not approved on this PC", out["error"])

    def test_not_in_manifest_is_refused(self):
        self.add_job("echo", ECHO, approve=False, listed=False)
        out, _ = self.job("echo")
        self.assertEqual(out["status"], "error")
        self.assertIn("manifest", out["error"])

    def test_script_outside_jobs_is_refused(self):
        self.add_job("echo", ECHO)
        (self.tmp / "evil.py").write_text("print('x')")
        for name in ("../evil", "..", "sub/echo", "/etc/passwd", "ECHO", "echo.py", "", None):
            out, _ = self.job(name)
            self.assertEqual(out["status"], "error", name)
        self.assertFalse(gw._JOBS)

    def test_symlink_out_of_jobs_is_refused(self):
        if not hasattr(os, "symlink"):
            self.skipTest("no symlinks")
        outside = self.tmp / "outside.py"
        outside.write_text(ECHO)
        try:
            os.symlink(outside, self.repo / "jobs" / "linked.py")
        except OSError:
            self.skipTest("symlinks not permitted")
        m = {"linked": {"sha256": sha(ECHO)}}
        (self.repo / "jobs" / "manifest.json").write_text(json.dumps(m))
        Path(self.cfg["job_approvals"]).parent.mkdir(parents=True, exist_ok=True)
        Path(self.cfg["job_approvals"]).write_text(json.dumps({"linked": {"sha256": sha(ECHO)}}))
        out, _ = self.job("linked")
        self.assertEqual(out["status"], "error")
        self.assertIn("directly inside jobs/", out["error"])

    def test_crlf_checkout_hashes_the_same(self):
        self.add_job("echo", ECHO)
        (self.repo / "jobs" / "echo.py").write_bytes(ECHO.replace("\n", "\r\n").encode())
        out, _ = self.job("echo")
        self.assertEqual(out["status"], "ok", out)


class Arguments(Base):
    def setUp(self):
        super().setUp()
        self.add_job("echo", ECHO)

    def test_paths_outside_the_project_folder_are_refused(self):
        bad = ["/etc/passwd", "@/../other/x", "--out=/tmp/x.json", "..\\x", "../x",
               "C:\\Windows\\win.ini", "//x", "~/x", "\\\\server\\share\\x", "--k=@/../x",
               "a/../../x", str(self.tmp / "elsewhere" / "x")]
        for a in bad:
            out, _ = self.job("echo", args=[a])
            self.assertEqual(out["status"], "error", a)
        self.assertFalse(gw._JOBS)

    def test_paths_inside_and_plain_values_are_accepted(self):
        inside = str(self.managed / "demo" / "ai" / "x.json")
        for a in (["@/ai/x.json"], ["--out=@/ai/x.json"], ["--win", "10"], ["-5"], ["0.5"],
                  ["sub/x.txt"], [inside], ["@/"], ["--fp32"], [], None):
            out, _ = self.job("echo", args=a)
            self.assertEqual(out["status"], "ok", (a, out))

    def test_projects_are_separate_folders(self):
        out, _ = self.job("echo", args=["@/x"])
        other = str(self.managed / "other-project" / "x")
        bad, _ = self.job("echo", args=[other])
        self.assertEqual(bad["status"], "error")

    def test_bad_arg_shapes(self):
        for a in ("not a list", [["nested"]], ["a\nb"], ["a\x00b"], ["x" * 3000],
                  ["a"] * 65):
            out, _ = self.job("echo", args=a)
            self.assertEqual(out["status"], "error", repr(a)[:40])


class Running(Base):
    def test_timeout_kills_the_whole_process_tree(self):
        pidfile = self.tmp / "child.pid"
        self.add_job("tree", f'''import subprocess, sys, time
c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
open({str(pidfile)!r}, "w").write(str(c.pid))
print("started", flush=True)
time.sleep(60)
''')
        t0 = time.time()
        out, _ = self.job("tree", timeout=2)
        self.assertEqual(out["status"], "ok", out)
        r = out["result"]
        self.assertEqual(r["state"], "timeout")
        self.assertNotEqual(r["exit_code"], 0)
        self.assertLess(time.time() - t0, 20)
        self.assertIn("started", r["stdout_tail"])
        child = int(pidfile.read_text())
        for _ in range(30):
            if not gw._pid_alive(child):
                break
            time.sleep(0.2)
        self.assertFalse(gw._pid_alive(child), "the child of the job survived the timeout")

    def test_failed_exit_code(self):
        self.add_job("bad", "import sys; print('oops', file=sys.stderr); sys.exit(3)\n")
        out, _ = self.job("bad")
        self.assertEqual((out["result"]["state"], out["result"]["exit_code"]), ("failed", 3))
        self.assertIn("oops", out["result"]["stderr_tail"])

    def test_output_is_capped_but_the_tail_is_kept(self):
        self.cfg["job_log_cap_mb"] = 0.1
        self.add_job("loud", '''import sys
sys.stdout.write("A" * 600000 + "\\nTHE-END\\n")
''')
        out, _ = self.job("loud")
        r = out["result"]
        self.assertLessEqual(len(r["stdout_tail"]), gw.JOB_TAIL_BYTES)
        self.assertGreater(len(r["stdout_tail"]), 100000)
        self.assertTrue(r["stdout_tail"].rstrip().endswith("THE-END"))
        self.assertTrue(r["truncated"]["stdout"])
        log = self.managed / "demo" / "_jobs" / f"{r['id']}.out.log"
        self.assertLessEqual(log.stat().st_size, int(0.1 * (1 << 20)))

    def test_detach_then_status_round_trip(self):
        self.add_job("slow", '''import time
for i in range(3):
    print("step", i, flush=True)
    time.sleep(0.7)
print("finished")
''')
        t0 = time.time()
        out, _ = self.job("slow", detach=True)
        self.assertEqual(out["status"], "ok", out)
        self.assertLess(time.time() - t0, 3)             # returned at once
        r = out["result"]
        self.assertEqual((r["state"], r["detach"]), ("running", True))
        jid = r["id"]
        for _ in range(20):                    # output shows up while it still runs
            st, _ = self.run_cmd("job_status", {"id": jid})
            if "step 0" in st["result"]["stdout_tail"]:
                break
            time.sleep(0.1)
        self.assertEqual(st["result"]["state"], "running")
        self.assertIn("step 0", st["result"]["stdout_tail"])
        self.assertNotIn("finished", st["result"]["stdout_tail"])
        done = self.wait_done(jid)
        self.assertEqual((done["state"], done["exit_code"]), ("done", 0))
        self.assertIn("finished", done["stdout_tail"])
        saved = json.loads((self.managed / "demo" / "_jobs" / f"{jid}.json").read_text())
        self.assertEqual(saved["state"], "done")
        log, _ = self.run_cmd("job_status", {"id": jid, "tail": 200000})
        self.assertIn("step 2", log["result"]["stdout_tail"])

    def test_foreground_longer_than_the_relay_allows_is_refused(self):
        self.add_job("echo", ECHO)
        self.cfg["job_foreground_max"] = 10
        out, _ = self.job("echo", timeout=500)
        self.assertEqual(out["status"], "error")
        self.assertIn("detach", out["error"])
        out, _ = self.job("echo", timeout=500, detach=True)
        self.assertEqual(out["status"], "ok", out)

    def test_timeout_is_capped_by_the_gateway(self):
        self.add_job("echo", ECHO)
        self.cfg["job_max_timeout"] = 20
        out, _ = self.job("echo", timeout=99999, detach=True)
        self.assertEqual(out["result"]["timeout"], 20)

    def test_manifest_timeout_is_the_default(self):
        self.add_job("echo", ECHO, timeout=1234)
        out, _ = self.job("echo", detach=True)
        self.assertEqual(out["result"]["timeout"], 1234)

    def test_different_jobs_run_side_by_side(self):
        code = "import time; print('up', flush=True); time.sleep(60)\n"
        started = []
        for n in range(5):
            self.add_job(f"hang{n}", code)
            started.append(self.job(f"hang{n}", detach=True)[0])
        self.assertEqual([r["status"] for r in started], ["ok"] * 4 + ["error"])
        self.assertIn("4 jobs already running", started[4]["error"])
        for r in started[:4]:
            self.run_cmd("job", {"kill": r["result"]["id"]})
            self.wait_done(r["result"]["id"])

    def test_same_job_waits_its_turn_and_kill(self):
        self.add_job("hang", "import time; print('up', flush=True); time.sleep(60)\n")
        a, _ = self.job("hang", detach=True)
        self.assertEqual(a["status"], "ok", a)
        b, _ = self.job("hang", detach=True)
        self.assertEqual(b["status"], "error")
        self.assertIn("already running", b["error"])
        k, _ = self.run_cmd("job", {"kill": a["result"]["id"]})
        self.assertEqual(k["status"], "ok", k)
        done = self.wait_done(a["result"]["id"])
        self.assertEqual(done["state"], "killed")
        c, _ = self.job("hang", detach=True)            # the slot is free again
        self.assertEqual(c["status"], "ok", c)

    def test_tail_zero_returns_no_output(self):
        self.add_job("echo", ECHO)
        out, _ = self.job("echo")
        st, _ = self.run_cmd("job_status", {"id": out["result"]["id"], "tail": 1})
        self.assertLessEqual(len(st["result"]["stdout_tail"]), 1)
        rec = gw._job_record(self.cfg, "demo", out["result"]["id"], 0)
        self.assertEqual((rec["stdout_tail"], rec["stderr_tail"]), ("", ""))

    def test_status_of_unknown_or_bad_ids(self):
        for jid in ("nope", "../x", "echo-1", None, "echo-20261031T010101-zzzzzz"):
            out, _ = self.run_cmd("job_status", {"id": jid})
            self.assertEqual(out["status"], "error", jid)
        out, _ = self.run_cmd("job_status", {"id": "echo-20261031T010101-abcdef"})
        self.assertEqual(out["status"], "error")
        self.assertIn("no such job", out["error"])

    def test_a_job_nobody_watches_any_more_is_reported_lost(self):
        d = self.managed / "demo" / "_jobs"
        d.mkdir(parents=True)
        jid = "echo-20261031T010101-abcdef"
        (d / f"{jid}.json").write_text(json.dumps({"id": jid, "state": "running", "pid": 2 ** 22 + 7}))
        out, _ = self.run_cmd("job_status", {"id": jid})
        self.assertEqual(out["result"]["state"], "lost")

    def test_other_projects_cannot_read_or_kill(self):
        self.add_job("hang", "import time; time.sleep(60)\n")
        a, _ = self.job("hang", detach=True)
        jid = a["result"]["id"]
        out, _ = self.run_cmd("job_status", {"id": jid}, project="other-project")
        self.assertEqual(out["status"], "error")
        out, _ = self.run_cmd("job", {"kill": jid}, project="other-project")
        self.assertEqual(out["status"], "error")

    def test_list_shows_approval_state(self):
        self.add_job("good", ECHO)
        self.add_job("fresh", ECHO + "# 2\n", approve=False)
        self.add_job("moved", ECHO + "# 3\n")
        (self.repo / "jobs" / "moved.py").write_text(ECHO + "# edited\n")
        out, _ = self.run_cmd("job_status", {"list": True})
        j = out["result"]["jobs"]
        self.assertEqual(j["good"]["state"], "approved")
        self.assertEqual(j["fresh"]["state"], "not approved on this PC")
        self.assertIn("changed", j["moved"]["state"])
        self.assertEqual(j["good"]["desc"], "test job good")


class Protected(Base):
    def setUp(self):
        super().setUp()
        self.venv = self.managed / "_jobs_venv"
        (self.venv / "Scripts").mkdir(parents=True)
        py = self.venv / "Scripts" / "python.exe"
        py.write_bytes(b"")
        self.cfg["job_python"] = str(py)
        self.cfg["job_approvals"] = str(self.managed / "approvals.json")   # inside a write root
        self.cfg["writable_roots"] = [str(self.managed)]

    def test_files_in_the_job_environment_cannot_be_written(self):
        for raw in (self.venv / "Lib" / "evil.txt", Path(self.cfg["job_approvals"])):
            with self.assertRaises(ValueError, msg=str(raw)):
                gw.resolve_file(self.cfg, str(raw), write=True, exts={".txt", ".json"})
        gw.resolve_file(self.cfg, str(self.managed / "ok" / "fine.txt"), write=True, exts={".txt"})
        gw.resolve_file(self.cfg, str(self.venv / "Lib" / "readme.txt"), write=False, exts={".txt"})

    def test_render_output_and_rm_respect_it_too(self):
        with self.assertRaises(ValueError):
            gw.resolve_output_prefix(self.cfg, str(self.venv / "Lib") + "/f_")
        victim = self.venv / "Lib" / "x.txt"
        victim.parent.mkdir(parents=True)
        victim.write_text("x")
        out, _ = self.run_cmd("rm", {"paths": [str(victim)]})
        self.assertEqual(out["status"], "error")
        self.assertIn("protected", out["error"])
        self.assertTrue(victim.exists())

    def test_put_into_the_jobs_environment_is_refused(self):
        out, _ = self.run_cmd("put", {"path": str(self.venv / "Lib" / "x.txt"),
                                      "data_b64": "aGk=", "offset": 0, "total": 2,
                                      "upload": "abcdef12",
                                      "sha256": hashlib.sha256(b"hi").hexdigest()})
        self.assertEqual(out["status"], "error")
        self.assertFalse((self.venv / "Lib" / "x.txt").exists())


class RepoJobs(unittest.TestCase):
    """The jobs shipped in this repo: manifest and files agree."""

    def test_manifest_matches_the_files(self):
        jobs = ROOT / "jobs"
        man = json.loads((jobs / "manifest.json").read_text(encoding="utf-8"))
        for name, e in man.items():
            f = jobs / f"{name}.py"
            self.assertTrue(f.is_file(), name)
            data = f.read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(hashlib.sha256(data).hexdigest(), e["sha256"],
                             f"jobs/{name}.py changed: put {hashlib.sha256(data).hexdigest()} "
                             "in jobs/manifest.json (the user then approves it again)")
            self.assertTrue(e.get("desc"), name)
            self.assertTrue(gw.JOB_NAME.match(name), name)
        for f in jobs.glob("*.py"):
            self.assertIn(f.stem, man, f"{f.name} is not listed in jobs/manifest.json")

    def test_line_endings_are_pinned(self):
        attrs = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("jobs/*.py text eol=lf", attrs)
        for f in (ROOT / "jobs").glob("*.py"):
            self.assertNotIn(b"\r\n", f.read_bytes(), f.name)


class Client(unittest.TestCase):
    def parse(self, argv):
        return cl.build_parser().parse_args(["job"] + argv)

    def test_parser(self):
        a = self.parse(["music_rank", "--detach", "--wait", "--args", "--ref @/a.wav --dirs @/x @/y"])
        self.assertEqual((a.name, a.detach, a.wait), ("music_rank", True, 3600))
        self.assertEqual(cl._job_arg_list(a), ["--ref", "@/a.wav", "--dirs", "@/x", "@/y"])
        self.assertEqual(self.parse(["--status", "x"]).status, "x")
        self.assertTrue(self.parse(["--list"]).list)

    def test_arg_quoting(self):
        a = self.parse(["j", "--args", 'E:\\Music\\a.wav "my dir/x y.wav" --win 10',
                        "--args=--fp32", "--args-json", '["--top", 5]'])
        self.assertEqual(cl._job_arg_list(a), ["E:\\Music\\a.wav", "my dir/x y.wav", "--win",
                                               "10", "--fp32", "--top", "5"])
        with self.assertRaises(SystemExit):
            cl._job_arg_list(self.parse(["j", "--args-json", "{}"]))

    def run_client(self, argv, replies):
        calls = []

        def fake_execute(cfg, ctype, payload, project, timeout, args):
            calls.append((ctype, payload))
            r = replies[ctype]
            return r.pop(0) if isinstance(r, list) else r
        saved = cl.execute, cl.time.sleep
        cl.execute, cl.time.sleep = fake_execute, lambda s: None
        import contextlib
        import io
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ex:
                    cl.run_job({}, self.parse(argv), "p")
        finally:
            cl.execute, cl.time.sleep = saved
        return ex.exception.code, json.loads(out.getvalue() or "{}"), calls

    def test_wait_polls_until_the_job_ends(self):
        code, out, calls = self.run_client(
            ["j", "--wait", "--args", "--out @/s.json"],
            {"job": {"status": "ok", "result": {"id": "j-1"}},
             "job_status": [{"status": "ok", "result": {"state": "running", "elapsed_s": 5,
                                                         "stdout_tail": "1/9"}},
                            {"status": "ok", "result": {"state": "done", "exit_code": 0}}]})
        self.assertEqual(code, 0, out)
        self.assertEqual(out["result"]["state"], "done")
        self.assertEqual(calls[0][0], "job")
        self.assertTrue(calls[0][1]["detach"])
        self.assertEqual(calls[0][1]["args"], ["--out", "@/s.json"])

    def test_wait_reports_a_failed_job_as_error(self):
        code, out, _ = self.run_client(
            ["j", "--wait"],
            {"job": {"status": "ok", "result": {"id": "j-1"}},
             "job_status": [{"status": "ok", "result": {"state": "failed", "exit_code": 2}}]})
        self.assertEqual(code, 1)
        self.assertIn("failed", out["error"])

    def test_status_log_kill_list_route_to_the_right_commands(self):
        ok = {"status": "ok", "result": {}}
        _, _, calls = self.run_client(["--status", "j-1"], {"job_status": ok})
        self.assertEqual(calls, [("job_status", {"id": "j-1", "tail": 4000})])
        _, _, calls = self.run_client(["--log", "j-1"], {"job_status": ok})
        self.assertEqual(calls[0][1]["tail"], 200000)
        _, _, calls = self.run_client(["--kill", "j-1"], {"job": ok})
        self.assertEqual(calls[0][0], "job")
        self.assertEqual(calls[0][1]["kill"], "j-1")
        _, _, calls = self.run_client(["--list"], {"job_status": ok})
        self.assertEqual(calls, [("job_status", {"list": True})])

    def test_no_name_is_an_error(self):
        code, _, calls = self.run_client([], {})
        self.assertIn("job name", str(code))
        self.assertFalse(calls)

    def test_hints(self):
        for text, word in (("job echo (abc) is not approved on this PC.", "Studiohand window"),
                           ("unknown command type: 'job'", "older version"),
                           ("no Python for jobs on this PC", "Blender"),
                           ("no Python for jobs on this PC", "Blender")):
            hints = cl.caps.match(text, "error")
            self.assertTrue(any(word.lower() in h["hint"].lower() or "push" in h["hint"].lower()
                                for h in hints), (text, hints))


if __name__ == "__main__":
    unittest.main()
