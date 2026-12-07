"""Claim code-skill runs and supervise the rootless Podman boundary."""

import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
from uuid import uuid4

from . import accounts, database as storage, library, skill_code
from .skill_sandbox_main import LOG_CAP

LOG = logging.getLogger(__name__)


def podman_environment():
    env = {key: os.environ[key] for key in ("HOME", "PATH", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
           if key in os.environ}
    env["CONTAINERS_CONF"] = os.devnull
    if "XDG_RUNTIME_DIR" in env:
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={env['XDG_RUNTIME_DIR']}/bus"
    return env


def check_rootless(podman, env):
    info = subprocess.run([podman, "--remote=false", "info", "--format", "json"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=5, check=True)
    host = json.loads(info.stdout)["host"]
    if not host["security"]["rootless"] or host["cgroupVersion"] != "v2":
        raise ValueError("Rootless Podman with cgroup v2 is required.")
    if not {"cpu", "memory", "pids"} <= set(host["cgroupControllers"]):
        raise ValueError("Podman requires delegated CPU, memory and PID controllers.")


def available():
    podman = shutil.which("podman")
    if not podman:
        return False
    try:
        check_rootless(podman, podman_environment())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return False
    return True


def command(podman, name, bundle, manifest):
    limit = manifest["limits"]
    return [
        podman, "--remote=false", f"--default-mounts-file={os.devnull}", f"--hooks-dir={bundle / 'hooks'}",
        "run", "--name", name, "--pull=never", "--network=none", "--read-only", "--pid=private",
        "--read-only-tmpfs=false", "--image-volume=ignore", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--user=65532:65532", "--ipc=none", "--no-hosts",
        "--pids-limit", str(limit["pids"]), "--cpus", str(limit["cpu_millis"] / 1000),
        "--memory", f"{limit['memory_mib']}m", "--memory-swap", f"{limit['memory_mib']}m",
        "--timeout", str(limit["seconds"] + 2), "--http-proxy=false", "--env-host=false",
        "--no-healthcheck", "--log-driver=none", "--sdnotify=ignore",
        "--tmpfs", f"/tmp:rw,exec,nosuid,nodev,mode=1777,size={limit['tmp_mib']}m",
        "--tmpfs", f"/outputs:rw,noexec,nosuid,nodev,mode=1777,size={limit['output_mib']}m",
        "--volume", f"{bundle}:/skill:ro,Z",
        "--entrypoint", "/usr/bin/env", "--", manifest["runtime"],
        "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "python3", "-I", "/skill/runner.py",
    ]


def remove(podman, env, name):
    subprocess.run([podman, "--remote=false", "rm", "--force", "--ignore", name], env=env, timeout=4,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


def supervise(podman, env, name, spec, payload, input_json, cancelled):
    limits = spec["limits"]
    response_limit = 4 * ((limits["output_mib"] * 1024 * 1024 + 2) // 3) + 16 * LOG_CAP
    with tempfile.TemporaryDirectory(prefix="paper-skill-") as folder:
        # Only the server can traverse the private parent. Mount the child so
        # the container's subordinate UID can read its files through /skill.
        bundle = Path(folder) / "mount"
        bundle.mkdir()
        (bundle / "hooks").mkdir()
        (bundle / "bundle").write_bytes(payload)
        (bundle / "manifest.json").write_text(skill_code.canonical(spec), encoding="utf-8")
        (bundle / "input.json").write_text(input_json, encoding="utf-8")
        shutil.copyfile(Path(__file__).with_name("skill_sandbox_main.py"), bundle / "runner.py")
        for filename in ("bundle", "manifest.json", "input.json", "runner.py"):
            (bundle / filename).chmod(0o644)
        bundle.chmod(0o755)
        if cancelled():
            return "killed", {}
        with subprocess.Popen(command(podman, name, bundle, spec), env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            captured = {}

            def drain(key, stream, cap):
                data, truncated = bytearray(), False
                while chunk := stream.read(8192):
                    room = cap - len(data)
                    truncated |= len(chunk) > room
                    data.extend(chunk[:room])
                captured[key] = bytes(data), truncated

            threads = [Thread(target=drain, args=("response", process.stdout, response_limit), daemon=True),
                       Thread(target=drain, args=("stderr", process.stderr, LOG_CAP), daemon=True)]
            for thread in threads:
                thread.start()
            deadline = time.monotonic() + limits["seconds"]
            forced = None
            try:
                while process.poll() is None:
                    if cancelled():
                        forced = "killed"
                        break
                    if time.monotonic() >= deadline:
                        forced = "timed_out"
                        break
                    time.sleep(0.2)
            finally:
                try:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=2)
                finally:
                    remove(podman, env, name)
            for thread in threads:
                thread.join(timeout=1)
            if forced:
                return forced, {}
            if process.returncode:
                if process.returncode in (137, -9):
                    return "killed", {"error": "The container was terminated."}
                return "failed", {"error": "The sandbox could not complete the run."}
            response, truncated = captured.get("response", (b"", True))
            if truncated:
                return "failed", {"error": "Sandbox response exceeded its transport limit.", "output_truncated": True}
            result = json.loads(response)
            if not isinstance(result, dict) or type(result.get("exit_code")) is not int:
                raise ValueError("Invalid response from code sandbox.")
            if result["exit_code"] == -9:
                return "killed", result
            return ("succeeded" if result["exit_code"] == 0 and "error" not in result else "failed"), result


def claim(db, config):
    active = db.execute("SELECT COUNT(*) FROM skill_runs WHERE status='running'").fetchone()[0]
    if active >= config.concurrency:
        return None
    row = db.execute("SELECT * FROM skill_runs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
    if not row:
        return None
    run_id = row["id"]
    revision = skill_code.revision_row(db, row["skill_id"], row["revision"])
    account = db.execute(f"SELECT a.id,a.username,{accounts.ROLE_SQL.format(alias='a')} AS role "
                         "FROM accounts a WHERE a.id=? AND a.disabled_at IS NULL", (row["caller_id"],)).fetchone()
    manifest = json.loads(revision["manifest"])
    limits = skill_code.effective_limits(manifest, config)
    try:
        if account is not None:
            skill_code.visible_skill(db, dict(account), row["skill_id"])
    except LookupError:
        account = None
    if (account is None or revision["revoked"] or not revision["authorized"]
            or manifest["runtime"] not in config.runtimes):
        db.execute("UPDATE skill_runs SET status='killed' WHERE id=?", (run_id,))
        return None
    now = int(time.time())
    if row["charged_at"] // 86400 != now // 86400:
        used = skill_code.cpu_reserved(db, row["caller_id"], now)
        if used + row["reserved_cpu_ms"] > config.daily_cpu_seconds * 1000:
            db.execute("UPDATE skill_runs SET status='failed',result_json=? WHERE id=?", (
                skill_code.canonical({"error": "The account's daily CPU budget has been reached."}), run_id,
            ))
            return None
    name = f"paper-skill-{uuid4().hex}"
    db.execute("UPDATE skill_runs SET status='running',container_name=?,lease_until=?,charged_at=? WHERE id=?",
               (name, now + limits["seconds"] + 45, now, run_id))
    blob = db.execute("SELECT content FROM skill_code_blobs WHERE sha256=?", (revision["sha256"],)).fetchone()
    return run_id, name, {**manifest, "limits": limits}, revision["sha256"], bytes(blob[0]), row["input_json"]


def worker(database, stop, config):
    env, podman = podman_environment(), shutil.which("podman")

    def execute(job):
        run_id, name, manifest, sha, payload, input_json = job

        def cancelled():
            if stop.is_set():
                return True
            with library.connect(database) as db:
                row = db.execute("SELECT cancel_requested FROM skill_runs WHERE id=? AND status='running'",
                                 (run_id,)).fetchone()
                return not row or bool(row[0])

        try:
            if hashlib.sha256(payload).hexdigest() != sha:
                raise ValueError("Bundle integrity check failed.")
            status, result = supervise(podman, env, name, manifest, payload, input_json, cancelled)
        except (OSError, ValueError, KeyError, RecursionError, subprocess.SubprocessError) as error:
            LOG.warning("Code skill run %s failed (%s)", run_id, type(error).__name__)
            # Keep its slot occupied until the reaper confirms any container is gone.
            try:
                remove(podman, env, name)
            except (OSError, subprocess.SubprocessError):
                return
            status, result = "failed", {"error": "The code sandbox could not finish this run."}
        with library.connect(database) as db:
            storage.begin(db, write=True)
            db.execute("UPDATE skill_runs SET status=CASE WHEN cancel_requested=1 THEN 'killed' ELSE ? END, "
                       "result_json=CASE WHEN cancel_requested=1 THEN '{}' ELSE ? END, lease_until=NULL "
                       "WHERE id=? AND container_name=? AND status='running'",
                       (status, skill_code.canonical(result), run_id, name))

    with ThreadPoolExecutor(max_workers=config.concurrency) as pool:
        pending = set()
        while not stop.is_set():
            try:
                for future in {item for item in pending if item.done()}:
                    pending.remove(future)
                    future.result()
                with library.connect(database) as db:
                    expired = db.execute("SELECT id,container_name FROM skill_runs "
                                         "WHERE status='running' AND lease_until<?",
                                         (int(time.time()),)).fetchall()
                for run_id, name in expired:
                    remove(podman, env, name)
                    with library.connect(database) as db:
                        storage.begin(db, write=True)
                        db.execute("UPDATE skill_runs SET status='killed',lease_until=NULL "
                                   "WHERE id=? AND container_name=? AND status='running'", (run_id, name))
                if len(pending) < config.concurrency:
                    with library.connect(database) as db:
                        storage.begin(db, write=True)
                        job = claim(db, config)
                    if job:
                        pending.add(pool.submit(execute, job))
                stop.wait(0.5)
            except (ValueError, KeyError, OSError, subprocess.SubprocessError, *storage.ERRORS) as error:
                LOG.warning("Code skill worker unavailable (%s)", type(error).__name__)
                stop.wait(5)
