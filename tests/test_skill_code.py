import base64
import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch
from uuid import uuid4

from paper_app import accounts, database, library, skill_code, skill_worker
from paper_client import agent, mcp_server
from test_skill_api import request

IMAGE = "registry.example.org/fixtures/python@sha256:" + "0" * 64


class SkillCodeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "library.sqlite"
        library.initialize(self.db_path)
        self.cookies = {}
        with library.connect(self.db_path) as db:
            for i, name in enumerate(("owner", "approver", "caller", "stranger"), 1):
                accounts.create_account(db, name, "a long test password", "user")
                self.cookies[name] = accounts.start_session(db, i, None)
            db.executemany("INSERT INTO tool_approvers VALUES (?)", [(1,), (2,)])
        self.config = skill_code.Config(frozenset([IMAGE]), enabled=True, daily_cpu_seconds=60)
        status, skill = self.send("/api/skills", "owner", {
            "title": "Transform", "markdown": "Transform the input.",
            "recipients": ["approver", "caller"],
        })
        self.assertEqual(status, 200, skill)
        self.publish_params = {
            "action": "publish", "skill_id": skill["skill"]["id"], "revision": 1,
            "bundle": base64.b64encode(b"#!/bin/sh\ncat\n").decode(),
            "manifest": {"runtime": IMAGE, "format": "executable", "entrypoint": ["./bundle"],
                         "input_schema": {"type": "object", "properties": {"name": {"type": "string"}},
                                          "required": ["name"], "additionalProperties": False}},
        }
        self.skill_id = self.publish_params["skill_id"]

    def send(self, path, viewer, data=None, *, config=None, **options):
        return request(self.db_path, path, cookie=self.cookies[viewer], data=data,
                       skill_code_config=config or self.config, **options)

    def publish(self, **updates):
        status, response = self.send(skill_code.BUNDLES, "owner", {**self.publish_params, **updates})
        self.assertEqual(status, 200, response)
        self.assertEqual(response["sha256"], hashlib.sha256(base64.b64decode(
            updates.get("bundle", self.publish_params["bundle"]))).hexdigest())
        return response

    def approval(self, revision, who="approver", **updates):
        return self.send(skill_code.BUNDLES, who, {
            "action": "approve", "skill_id": self.skill_id, "revision": revision["revision"],
            "sha256": revision["sha256"], **updates,
        })

    def submit(self, revision, who="caller", value=None, **options):
        return self.send(skill_code.RUNS, who, {"skill_id": self.skill_id, "revision": revision["revision"],
                                                "input": {"name": "private"} if value is None else value}, **options)

    def test_exact_approval_immutable_revision_and_privacy(self):
        first = self.publish()
        self.assertEqual(first["revision"], 2)
        self.assertEqual(self.submit(first, "stranger")[0], 404)
        self.assertEqual(self.submit(first, skill_code_ready=False)[0], 503)
        self.assertEqual(self.submit(first, config=skill_code.Config())[0], 503)
        self.assertEqual(self.submit(first)[0], 409)
        self.assertEqual(self.approval(first, "owner")[0], 403)
        self.assertEqual(self.approval(first, sha256="f" * 64)[0], 409)
        self.assertEqual(self.approval(first)[1]["approver"], "approver")
        self.assertEqual(self.submit(first, value={"name": 7})[0], 400)
        status, run = self.submit(first)
        self.assertEqual(status, 200, run)
        uri = f"{skill_code.RUNS}?id={run['id']}"
        self.assertEqual(self.send(uri, "owner")[0], 404)
        self.assertEqual(self.send(uri, "approver")[0], 404)
        self.assertEqual(self.send(uri, "caller")[1]["input"], {"name": "private"})
        code_uri = f"{skill_code.BUNDLES}?skill_id={self.skill_id}&revision=2"
        self.assertEqual(self.send(code_uri, "owner")[1]["run_counts"], {"queued": 1})
        self.assertEqual(self.send(code_uri + "&download=1", "caller")[0], 403)
        self.assertEqual(self.send(code_uri + "&download=1", "approver")[1]["bundle"], self.publish_params["bundle"])
        second = self.publish(revision=2)
        self.assertEqual(second["revision"], 3)
        self.assertEqual(second["sha256"], first["sha256"])
        self.assertEqual(self.submit(second)[0], 409)
        self.assertEqual(self.send(code_uri, "caller")[1]["approval"], "approved")
        self.assertEqual(self.approval(first, action="revoke")[1]["approval"], "revoked")
        self.assertEqual(self.send(uri, "caller")[1]["status"], "killed")
        self.assertEqual(self.submit(first)[0], 409)

    def test_limits_scope_cancel_disabled_and_budget(self):
        revision = self.publish()
        self.assertEqual(self.approval(revision)[0], 200)
        queued = self.submit(revision)[1]
        self.assertEqual(self.submit(revision)[0], 409)
        self.assertEqual(self.send(skill_code.RUNS, "stranger", {"action": "cancel", "id": queued["id"]})[0], 404)
        with library.connect(self.db_path) as db:
            database.begin(db, write=True)
            claim = skill_worker.claim(db, self.config)
            self.assertEqual(claim[0], queued["id"])
        self.assertEqual(self.send(skill_code.RUNS, "approver", {"action": "cancel", "id": queued["id"]})[0], 200)
        with library.connect(self.db_path) as db:
            db.execute("UPDATE skill_runs SET status='killed' WHERE id=?", (queued["id"],))
        self.assertEqual(self.submit(revision)[0], 409)
        reader = self.send(f"{skill_code.RUNS}?skill_id={self.skill_id}", "caller")[1]
        self.assertEqual(reader["runs"][0]["status"], "killed")
        self.assertNotIn("input", reader["runs"][0])
        self.assertEqual(self.send(f"{skill_code.RUNS}?skill_id={self.skill_id}", "owner")[1]["runs"], [])

    def test_revoking_a_revision_cancels_only_its_running_runs(self):
        first = self.publish()
        second = self.publish(revision=first["revision"])
        run_ids = []
        for revision, caller in ((first, "caller"), (second, "approver")):
            self.assertEqual(self.approval(revision)[0], 200)
            status, run = self.submit(revision, caller)
            self.assertEqual(status, 200, run)
            with library.connect(self.db_path) as db:
                database.begin(db, write=True)
                self.assertEqual(skill_worker.claim(db, self.config)[0], run["id"])
            run_ids.append(run["id"])

        self.assertEqual(self.approval(first, action="revoke")[1]["approval"], "revoked")
        with library.connect(self.db_path) as db:
            rows = db.execute("SELECT id,status,cancel_requested FROM skill_runs ORDER BY id").fetchall()
        self.assertEqual([tuple(row) for row in rows], [
            (run_ids[0], "running", 1),
            (run_ids[1], "running", 0),
        ])

    def test_worker_runs_approved_queue_and_keeps_result_private(self):
        revision = self.publish()
        self.assertEqual(self.approval(revision)[0], 200)
        queued = self.submit(revision)[1]
        result_data = {"stdout": "private result", "exit_code": 0}
        stop = Event()
        with patch.object(skill_worker.shutil, "which", return_value="/usr/bin/podman"), patch.object(
                skill_worker, "supervise", return_value=("succeeded", result_data)) as sandbox:
            worker = Thread(target=skill_worker.worker, args=(self.db_path, stop, self.config), daemon=True)
            worker.start()
            try:
                path = f"{skill_code.RUNS}?id={queued['id']}"
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    run = self.send(path, "caller")[1]
                    if run["status"] == "succeeded":
                        break
                    time.sleep(0.05)
                self.assertEqual(run["status"], "succeeded")
                self.assertEqual(run["result"], result_data)
                self.assertEqual(self.send(path, "owner")[0], 404)
                sandbox.assert_called_once()
            finally:
                stop.set()
                worker.join(timeout=5)
            self.assertFalse(worker.is_alive())

    def test_reject_external_schema_and_host_configuration(self):
        for mutation in ({"input_schema": {"$ref": "https://example.org/schema"}},
                         {"limits": {"memory_mib": 513}}, {"limits": {"network": True}},
                         {"runtime": "python:latest"}, {"entrypoint": ["bad\0arg"]}):
            with self.subTest(mutation=mutation):
                payload = {**self.publish_params, "manifest": {**self.publish_params["manifest"], **mutation}}
                self.assertEqual(self.send(skill_code.BUNDLES, "owner", payload)[0], 400)
        self.assertEqual(self.send(f"/api/skills/{self.skill_id}", "caller")[1]["skill"]["revision"], 1)

    def test_cli_and_mcp_share_run_client(self):
        client = Mock()
        client.get_json.return_value = {"skill": {"revision": 3}}
        client.request.side_effect = [
            json.dumps({"id": 9}), json.dumps({"id": 9, "status": "queued"}),
            json.dumps({"id": 9, "status": "succeeded"}),
        ]
        with patch.object(agent.time, "sleep"):
            self.assertEqual(agent.run_skill(client, 4, [2])["status"], "succeeded")
        client.request.assert_any_call(skill_code.RUNS, {"skill_id": 4, "revision": 3, "input": [2]})
        with patch.object(mcp_server, "run_skill", return_value={"status": "succeeded"}) as run:
            self.assertEqual(mcp_server.call_tool(client, "run_skill", {"skill_id": 4, "input": None}, False),
                             {"status": "succeeded"})
            run.assert_called_once_with(client, 4, None, revision=None)

    def test_command_has_server_owned_restrictions(self):
        spec = skill_code.validate_manifest(self.publish_params["manifest"], self.config)
        argv = skill_worker.command("/usr/bin/podman", "test", Path("/tmp/private"), spec)
        for flag in ("--network=none", "--read-only", "--read-only-tmpfs=false", "--image-volume=ignore",
                     "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65532:65532",
                     "--pull=never", "--env-host=false", "--http-proxy=false", "--ipc=none"):
            self.assertIn(flag, argv)
        self.assertFalse(any(arg.startswith("--userns") for arg in argv))
        self.assertEqual(argv[argv.index("--memory") + 1], argv[argv.index("--memory-swap") + 1])
        self.assertEqual(argv[argv.index("--volume") + 1], "/tmp/private:/skill:ro,Z")
        self.assertEqual(argv[argv.index("--pids-limit") + 1], "64")
        self.assertIn("/outputs:rw,noexec,nosuid,nodev,mode=1777,size=16m", argv)

    def test_bundle_has_readable_files_behind_a_private_parent(self):
        spec = skill_code.validate_manifest(self.publish_params["manifest"], self.config)

        def check_launch(argv, **kwargs):
            volume = argv[argv.index("--volume") + 1]
            folder = Path(volume.removesuffix(":/skill:ro,Z"))
            self.assertEqual(stat.S_IMODE(folder.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o755)
            for filename in ("bundle", "manifest.json", "input.json", "runner.py"):
                self.assertEqual(stat.S_IMODE((folder / filename).stat().st_mode), 0o644)
            self.assertEqual((folder / "input.json").read_text(encoding="utf-8"), '{"name":"private"}')
            raise FileNotFoundError("Podman fixture")

        with patch.object(skill_worker.subprocess, "Popen", side_effect=check_launch) as launch:
            with self.assertRaisesRegex(FileNotFoundError, "Podman fixture"):
                skill_worker.supervise("podman", {}, "test", spec, b"bundle", '{"name":"private"}', lambda: False)
            self.assertEqual(skill_worker.supervise("podman", {}, "test", spec, b"bundle", "{}", lambda: True),
                             ("killed", {}))
            launch.assert_called_once()


@unittest.skipUnless(shutil.which("podman"), "Podman is missing")
class RootlessSkillSandboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.podman = shutil.which("podman")
        cls.env = skill_worker.podman_environment()
        skill_worker.check_rootless(cls.podman, cls.env)
        cls.image = os.environ.get("PAPER_SKILL_TEST_IMAGE", "")
        if not skill_code.IMAGE.fullmatch(cls.image):
            raise ValueError("Set PAPER_SKILL_TEST_IMAGE to a pre-loaded digest-pinned Python runtime.")

    def run_code(self, code, **limits):
        spec = {"runtime": self.image, "format": "executable", "entrypoint": ["python3", "./bundle"],
                "limits": {**skill_code.LIMITS, "seconds": 5, **limits}}
        return skill_worker.supervise(self.podman, self.env, f"paper-skill-test-{uuid4().hex}",
                                      spec, code.encode(), "{}", lambda: False)

    def test_network_is_unreachable(self):
        status, result = self.run_code(
            "import socket\nwith socket.create_connection(('192.0.2.1', 443), timeout=1): pass"
        )
        self.assertEqual(status, "failed", result)
        self.assertIn("Network is unreachable", result["stderr"])

    def test_process_limit_holds_bounded_fanout(self):
        status, result = self.run_code("""
import errno
import os
import time
blocked = False
for _ in range(16):
    try:
        pid = os.fork()
    except OSError as error:
        assert error.errno == errno.EAGAIN
        blocked = True
        break
    if pid == 0:
        time.sleep(1)
        os._exit(0)
assert blocked
""", pids=8)
        self.assertEqual(status, "succeeded", result)

    def test_memory_cgroup_kills_child(self):
        status, result = self.run_code("bytearray(160 * 1024 * 1024)", memory_mib=64)
        self.assertEqual(status, "killed", result)

    def test_wall_clock_deadline(self):
        start = time.monotonic()
        status, result = self.run_code("import time\ntime.sleep(999)", seconds=2)
        self.assertEqual(status, "timed_out", result)
        self.assertLess(time.monotonic() - start, 7)

    def test_writes_isolated_and_output_and_logs_are_truncated(self):
        status, result = self.run_code("""
import errno
import os
import sys
for path in ('/etc/paper-write-test', '/run/paper-write-test', '/skill/paper-write-test'):
    try:
        open(path, 'wb').close()
    except OSError as error:
        assert error.errno in (errno.EROFS, errno.EACCES)
    else:
        raise AssertionError(path)
try:
    with open(os.path.join(os.environ['SKILL_OUTPUT_DIR'], 'result.bin'), 'wb', buffering=0) as result:
        for _ in range(32):
            result.write(b'x' * 65536)
except OSError as error:
    assert error.errno == errno.ENOSPC
sys.stdout.write('a' * 80000)
sys.stderr.write('b' * 80000)
""", output_mib=1)
        self.assertEqual(status, "succeeded", result)
        self.assertTrue(result["output_truncated"])
        self.assertTrue(result["stdout_truncated"])
        self.assertTrue(result["stderr_truncated"])
        self.assertEqual(len(base64.b64decode(result["files"][0]["base64"])), 1024 * 1024)
