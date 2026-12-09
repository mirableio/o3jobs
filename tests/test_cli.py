import concurrent.futures
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class JobCLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not (
                k.startswith("O3JOBS_")
                or k
                in ("CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID", "CODEX_THREAD_ID")
            )
        }
        self.env.update(
            O3JOBS_DB=str(root / "db"), O3JOBS_CONFIG=str(root / "config.toml")
        )
        self.cwd = root / "work" / "nested"
        self.cwd.mkdir(parents=True)
        (root / "config.toml").write_text(
            f'[[roots]]\npath="{root}/work"\nclient="Example"\n'
            f'project="Parent"\n[[roots]]\npath="{self.cwd}"\nclient="Example"\nproject="Catalog"\n'
        )

    def call(self, *args, ok=True, env=None):
        result = subprocess.run(
            [sys.executable, "-m", "o3jobs", *args],
            env=env or self.env,
            cwd=self.cwd,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def show(self, key):
        return json.loads(self.call("show", key, "--json").stdout)

    def test_manual_lifecycle_and_recovery(self):
        start = self.call(
            "start", "Audit", "--total", "1000", "--unit", "items", "--eta", "2h"
        )
        key = start.stdout.strip()
        self.assertIn("Session unknown", start.stderr)
        env = dict(self.env, O3JOBS_SESSION_ID="second", O3JOBS_AGENT="test")
        self.call(
            "update",
            key[:8],
            "--count",
            "400",
            "--eta",
            "70m",
            "--note",
            "First batch saved",
            env=env,
        )
        job = self.show(key)
        self.assertEqual(job["progress"]["count"], 400)
        self.assertEqual(job["events"][-1]["actor"]["session_id"], "second")
        self.assertIsNone(job["session_id"])
        self.assertTrue(job["eta_revised"])
        self.assertEqual(job["client"], "Example")
        self.assertEqual(job["project"], "Catalog")
        err = self.call("update", key, "--count", "1001", ok=False)
        self.assertIn("No change", err.stderr)
        self.assertEqual(len(self.show(key)["events"]), 2)
        self.call("finish", key, "--result", "Audited")
        self.assertIn(
            "Already closed", self.call("finish", key, "--result", "Audited").stdout
        )
        self.call("finish", key, "--result", "Something else", ok=False)
        self.assertEqual(self.call("list", "--all", "--json").stdout.strip(), "[]")
        self.assertEqual(len(self.show(key)["events"]), 3)

    def test_project_scope_and_ambiguity(self):
        first = self.call("start", "Inventory").stdout.strip()
        self.call("start", "Deploy", "--project", "Other")
        self.assertEqual(
            [j["id"] for j in json.loads(self.call("list", "--json").stdout)], [first]
        )
        self.assertEqual(
            len(json.loads(self.call("list", "--all", "--json").stdout)), 2
        )
        err = self.call("show", "j-", "--json", ok=False)
        self.assertEqual(err.stdout, "")
        self.assertIn("Ambiguous", err.stderr)

    def test_stages_and_concurrent_updates(self):
        key = self.call(
            "start", "Deploy", "--steps", "Submit,Allocate,Build,Verify"
        ).stdout.strip()
        self.call("update", key, "--step", "Wrong", ok=False)
        self.assertEqual(self.show(key)["progress"]["step"], "Submit")
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(
                pool.map(
                    lambda note: self.call("update", key, "--note", note),
                    map(str, range(8)),
                )
            )
        self.call("update", key, "--state", "waiting", "--step", "Allocate")
        job = self.show(key)
        self.assertEqual(len(job["events"]), 10)
        self.assertEqual(job["status"], "waiting")
        self.assertEqual(job["progress"]["step"], "Allocate")

    def test_wrapper_streams_exit_and_missing_command(self):
        run = self.call(
            "run",
            "Check",
            "--",
            sys.executable,
            "-c",
            "import sys;print('output');print('diagnostic',file=sys.stderr);sys.exit(7)",
            ok=False,
        )
        self.assertEqual(run.returncode, 7)
        self.assertEqual(run.stdout, "output\n")
        self.assertIn("diagnostic", run.stderr)
        key = next(
            l.split()[1] for l in run.stderr.splitlines() if l.startswith("o3jobs: j-")
        )
        self.assertEqual(self.show(key)["status"], "failed")
        self.assertEqual(
            self.call(
                "run", "Missing", "--", "/nonexistent/example", ok=False
            ).returncode,
            127,
        )

    def test_wrapper_disappears_and_old_eta(self):
        # A live external PID has the same identity checks as a wrapper PID.
        child = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
        try:
            key = self.call(
                "start", "Import", "--pid", str(child.pid), "--eta", "6h"
            ).stdout.strip()
            job = self.show(key)
            self.assertEqual(job["status"], "running")
            self.assertTrue(job["last_checked_at"])
        finally:
            child.kill()
            child.wait()
        self.assertEqual(self.show(key)["status"], "unverified")
        manual = self.call("start", "Collect").stdout.strip()
        with sqlite3.connect(self.env["O3JOBS_DB"]) as db:
            j = json.loads(
                db.execute("select data from jobs where id=?", (manual,)).fetchone()[0]
            )
            j["last_reported_at"] = "2020-01-01T00:00:00+00:00"
            db.execute("update jobs set data=? where id=?", (json.dumps(j), manual))
        self.assertEqual(self.show(manual)["status"], "running")
        with sqlite3.connect(self.env["O3JOBS_DB"]) as db:
            j["eta_at"] = j["last_reported_at"]
            db.execute("update jobs set data=? where id=?", (json.dumps(j), manual))
        self.assertEqual(self.show(manual)["status"], "unverified")
        self.assertIsNone(self.show(manual)["last_checked_at"])

    def test_storage_error(self):
        out = self.call(
            "start", "Broken", env=dict(self.env, O3JOBS_DB=str(self.cwd)), ok=False
        )
        self.assertEqual(out.stdout, "")
        self.assertIn("database", out.stderr.lower())

    def test_workspace_layout(self):
        workspace = self.cwd.parent
        Path(self.env["O3JOBS_CONFIG"]).write_text(f'workspace_root="{workspace}"\n')
        self.cwd = workspace / "Example" / "Catalog" / "src"
        self.cwd.mkdir(parents=True)
        key = self.call("start", "Read feed").stdout.strip()
        job = self.show(key)
        self.assertEqual((job["client"], job["project"]), ("Example", "Catalog"))
        for directory in (self.cwd.parent, self.cwd.parent.parent, workspace):
            self.cwd = directory
            self.assertEqual(
                json.loads(self.call("list", "--json").stdout)[0]["id"], key
            )
        self.assertIn("--project", self.call("start", "Ambiguous", ok=False).stderr)
        self.assertEqual(
            len(json.loads(self.call("list", "--all", "--json").stdout)), 1
        )
        self.call("start", "Explicit", "--client", "Example", "--project", "Catalog")

    def test_client_only_jobs(self):
        workspace = self.cwd.parent
        Path(self.env["O3JOBS_CONFIG"]).write_text(f'workspace_root="{workspace}"\n')
        self.cwd = workspace / "Example"
        self.cwd.mkdir()
        started = self.call("start", "Review client priorities")
        self.assertIn("under Example.", started.stderr)
        key = started.stdout.strip()
        self.assertIsNone(self.show(key)["project"])
        self.assertIn(
            "Example", self.call("update", key, "--note", "Review underway").stdout
        )
        self.assertEqual(self.show(key)["client"], "Example")
        self.assertEqual(json.loads(self.call("list", "--json").stdout)[0]["id"], key)
        self.assertEqual(
            json.loads(self.call("list", "--project", "Catalog", "--json").stdout), []
        )
        nested = self.cwd / "Catalog"
        nested.mkdir()
        self.cwd = nested
        self.assertIn("o3jobs list --client Example", self.call("list").stdout)
        self.assertEqual(self.call("list", "--json").stdout.strip(), "[]")
        self.cwd = nested.parent
        self.call("run", "Client check", "--", sys.executable, "-c", "pass")
        self.cwd = workspace
        self.call("start", "Explicit client", "--client", "Another")
        self.call("finish", key, "--result", "Reviewed")

    def test_unverified_recovers_on_progress(self):
        key = self.call("start", "Provision", "--total", "10").stdout.strip()
        self.call("update", key, "--state", "waiting")
        self.call("update", key, "--state", "unverified", "--note", "Lost contact")
        self.call("update", key, "--eta", "1h30m")
        self.assertEqual(self.show(key)["status"], "unverified")
        self.call("update", key, "--note", "Provider confirmed allocation is queued")
        self.assertEqual(self.show(key)["status"], "waiting")
        self.call("update", key, "--count", "3", "--state", "running")
        self.call("update", key, "--state", "unverified")
        self.call("update", key, "--count", "4")
        self.assertEqual(self.show(key)["status"], "running")

    def test_eta_and_run_usage(self):
        from datetime import datetime, timedelta

        j = self.show(self.call("start", "Audit", "--eta", "1h30m").stdout.strip())
        self.assertEqual(
            datetime.fromisoformat(j["eta_at"])
            - datetime.fromisoformat(j["started_at"]),
            timedelta(minutes=90),
        )
        for value in ("0h0m", "1hbad", "15:30", "-1m"):
            with self.subTest(value=value):
                self.assertIn(
                    "Invalid ETA",
                    self.call("start", "Audit", f"--eta={value}", ok=False).stderr,
                )
        self.assertIn(
            "after --", self.call("run", "Test", "echo", "hi", ok=False).stderr
        )

    def test_wrapper_termination(self):
        wrapper = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "o3jobs",
                "run",
                "Verify shutdown",
                "--",
                sys.executable,
                "-c",
                "import time;print('ready',flush=True);time.sleep(15)",
            ],
            cwd=self.cwd,
            env=dict(self.env, O3JOBS_SESSION_ID="test"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            key = wrapper.stderr.readline().strip().split()[-1]
            self.assertEqual(wrapper.stdout.readline().strip(), "ready")
            wrapper.terminate()
            wrapper.communicate(timeout=5)
            self.assertEqual(wrapper.returncode, 143)
            job = self.show(key)
            self.assertEqual((job["status"], job["exit_code"]), ("cancelled", 143))
        finally:
            if wrapper.poll() is None:
                wrapper.kill()
                wrapper.communicate()

    def test_count_and_planned_steps(self):
        job = self.call(
            "start",
            "Collect records",
            "--total",
            "100",
            "--steps",
            "Collect,Audit,Publish",
        ).stdout.strip()
        self.call("update", job, "--count", "90")
        progress = self.show(job)["progress"]
        self.assertEqual(progress["steps"], ["Collect", "Audit", "Publish"])
        self.assertEqual(progress["step"], "Collect")
        self.call("update", job, "--step", "Audit")
        self.assertEqual(self.show(job)["progress"]["count"], 90)

    def test_revise_plan_on_open_job(self):
        key = self.call("start", "Prepare report").stdout.strip()
        self.call("update", key, "--steps", "Claims,Draft,Review", "--step", "Draft")
        self.call("update", key, "--steps", "Draft,Check,Publish")
        self.call("update", key, "--steps", "Check,Publish", ok=False)
        self.call("update", key, "--steps", "Draft,Draft", ok=False)
        job = self.show(key)
        self.assertEqual(job["progress"]["step"], "Draft")
        self.assertEqual(job["progress"]["steps"], ["Draft", "Check", "Publish"])
        self.assertEqual(job["events"][-2]["steps"], ["Claims", "Draft", "Review"])
        self.assertEqual(len(job["events"]), 3)
        self.call("update", key, "--steps", "Check,Publish", "--step", "Check")
