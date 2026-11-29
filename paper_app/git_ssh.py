"""Authorize OpenSSH keys and serve only Paper Library Git commands."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import accounts, database, git_push, git_repos, library, projects, sharing

REPOSITORY = re.compile(r"/?git/(documents|experiments|projects)/([1-9][0-9]{0,18})\.git")
CONTEXT = "PAPER_GIT_SSH_CONTEXT"
SCHEMA = """CREATE TABLE IF NOT EXISTS project_ssh_keys (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    public_key BLOB NOT NULL UNIQUE
);"""


def write_runtime_settings(path, target, storage_limit):
    options = {"storage_quota_mib": storage_limit // 1024**2}
    if isinstance(target, database.PostgreSQL):
        options.update(postgres_url=target.url, pdf_dir=str(target.pdf_dir))
    else:
        options["database"] = str(target)
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary_path = Path(stream.name)
            for key, value in options.items():
                stream.write(f"{key} = {json.dumps(value, ensure_ascii=False)}\n")
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def settings(config):
    if not config.is_absolute():
        raise ValueError("Use an absolute SSH workspace configuration path.")
    with config.open("rb") as stream:
        options = tomllib.load(stream)
    if options.keys() - {"database", "postgres_url", "pdf_dir", "storage_quota_mib"}:
        raise ValueError("Unknown SSH workspace configuration field.")
    if set(options) & {"postgres_url", "pdf_dir"}:
        url, pdf_dir = options.get("postgres_url"), options.get("pdf_dir")
        if ("database" in options or not isinstance(url, str) or not url.startswith(("postgresql://", "postgres://"))
                or not isinstance(pdf_dir, str) or not Path(pdf_dir).is_absolute()):
            raise ValueError("Set postgres_url and an absolute pdf_dir for PostgreSQL.")
        target = database.PostgreSQL(url, Path(pdf_dir))
    else:
        path = options.get("database")
        if not isinstance(path, str) or not Path(path).is_absolute() or not Path(path).is_file():
            raise ValueError("Set database to the workspace's existing absolute SQLite path.")
        target = Path(path)
    limit = options.get("storage_quota_mib", 0)
    if type(limit) is not int or limit < 0:
        raise ValueError("Set storage_quota_mib to a nonnegative integer.")
    return target, limit * 1024**2


def sign_in_accounts(db, key, *, active_only=True):
    active = "a.disabled_at IS NULL AND" if active_only else ""
    return db.execute(f"""
        SELECT a.id,a.username,{accounts.ROLE_SQL.format(alias='a')} AS role
        FROM accounts a WHERE {active} (
            (a.role='user' AND EXISTS (
                SELECT 1 FROM human_public_keys k WHERE k.account_id=a.id AND k.public_key=?))
            OR (a.role='ai' AND EXISTS (
                SELECT 1 FROM ai_public_keys k WHERE k.account_id=a.id AND k.public_key=?)))
        LIMIT 2
    """, (key, key)).fetchall()


def account_for(db, key, *, allow_project_key=False):
    rows = sign_in_accounts(db, key)
    if not rows and allow_project_key:
        rows = db.execute(f"""
            SELECT a.id,a.username,{accounts.ROLE_SQL.format(alias='a')} AS role
            FROM project_ssh_keys k JOIN accounts a ON a.id=k.account_id
            WHERE k.public_key=? AND a.disabled_at IS NULL AND a.role='user'
        """, (key,)).fetchall()
    if len(rows) != 1:
        raise accounts.SignInRequired
    return dict(rows[0])


def parse_public_key(key_type, key_blob):
    if key_type != "ssh-ed25519" or not re.fullmatch(r"[A-Za-z0-9+/]{68}", key_blob):
        raise ValueError("Enter an OpenSSH Ed25519 public key.")
    try:
        candidate = serialization.load_ssh_public_key(f"{key_type} {key_blob}".encode())
    except (ValueError, TypeError):
        raise ValueError("Enter an OpenSSH Ed25519 public key.") from None
    return candidate.public_bytes_raw()


def project_public_key(db, account_id):
    row = db.execute("SELECT public_key FROM project_ssh_keys WHERE account_id=?", (account_id,)).fetchone()
    if row is None:
        return None
    key = Ed25519PublicKey.from_public_bytes(bytes(row["public_key"]))
    return key.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode("ascii")


def update_project_key(db, account, data):
    if account["role"] not in ("user", "member"):
        raise accounts.SignInRequired
    account_id = account["id"]
    if data.get("action") == "remove":
        db.execute("DELETE FROM project_ssh_keys WHERE account_id=?", (account_id,))
    elif data.get("action") == "save":
        line = data.get("public_key")
        parts = line.split(maxsplit=2) if isinstance(line, str) and len(line) <= 512 else []
        if len(parts) < 2 or "\n" in line.strip() or "\r" in line.strip():
            raise ValueError("Enter one OpenSSH Ed25519 public key.")
        key = parse_public_key(*parts[:2])
        if sign_in_accounts(db, key, active_only=False) or db.execute(
            "SELECT 1 FROM project_ssh_keys WHERE public_key=? AND account_id<>?", (key, account_id)
        ).fetchone():
            raise ValueError("This key is already registered. Use a dedicated project Git key.")
        db.execute(
            "INSERT INTO project_ssh_keys(account_id,public_key) VALUES (?,?) "
            "ON CONFLICT(account_id) DO UPDATE SET public_key=excluded.public_key", (account_id, key)
        )
    else:
        raise ValueError("Choose save or remove.")
    return {"project_ssh_key": project_public_key(db, account_id)}


def authorized_key(config, key_type, key_blob):
    try:
        key = parse_public_key(key_type, key_blob)
    except ValueError:
        return None
    target, _ = settings(config)
    try:
        with library.connect(target) as db:
            account_for(db, key, allow_project_key=True)
    except accounts.SignInRequired:
        return None
    forced = shlex.join([
        sys.executable, "-I", "-m", "paper_app.git_ssh", "--config", str(config), "serve", key.hex(),
    ]).replace("\\", "\\\\").replace('"', '\\"')
    return f'restrict,command="{forced}" {key_type} {key_blob}'


def parse_command(original):
    fields = shlex.split(original)
    if len(fields) != 2 or fields[0] not in ("git-upload-pack", "git-receive-pack"):
        raise ValueError("Use Git clone, fetch, or push with a Paper Library repository URL.")
    match = REPOSITORY.fullmatch(fields[1])
    if not match or int(match[2]) >= 2**63:
        raise ValueError("Repository unavailable.")
    return fields[0].removeprefix("git-"), match[1], int(match[2])


def git_executable():
    executable = shutil.which("git", path=os.defpath)
    if not executable:
        raise ValueError("Git is unavailable on this server.")
    return executable


def install_hook(repo, directory, config, key, kind, resource, prepared, account_id):
    hook_dir = Path(directory) / "hooks"
    hook_dir.mkdir(mode=0o700)
    for name, action in (("pre-receive", "check"), ("reference-transaction", "accept")):
        hook = hook_dir / name
        command = shlex.join([sys.executable, "-m", "paper_app.git_ssh", "--config", str(config), action])
        hook.write_text('#!/bin/sh\nexec ' + command + ' "$@"\n', encoding="utf-8")
        hook.chmod(0o700)
    repo.run("config", "core.hooksPath", str(hook_dir))
    repo.env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    repo.env[CONTEXT] = json.dumps([directory, key.hex(), kind, resource, *prepared, account_id])


def serve(config, key):
    operation, kind, resource = parse_command(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    writing = operation == "receive-pack"
    target, _ = settings(config)
    with TemporaryDirectory(prefix="paper-ssh-") as directory:
        with library.connect(target) as db:
            database.begin(db)
            account = account_for(db, key, allow_project_key=kind == "projects")
            row = git_repos.resource_scope(db, account, kind, resource, writing=writing)
            repo = git_repos.Repository(git_executable(), directory, os.environ.get("GIT_PROTOCOL"))
            prepared = git_repos.prepare(repo, db, account, kind, resource, row, writing)
        if writing:
            install_hook(repo, directory, config, key, kind, resource, prepared, account["id"])
        repo.run(operation, ".", stdin=sys.stdin.buffer, stdout=sys.stdout.buffer, stderr=sys.stderr.buffer)


def push_context():
    if not os.environ.get(CONTEXT):
        raise ValueError("Git push context is unavailable.")
    return json.loads(os.environ[CONTEXT])


def check_update(ref, *, allow_head=False):
    project = ref is None
    body = sys.stdin.buffer.read(512)
    command = rb"([0-9a-f]{40}) ([0-9a-f]{40}) "
    matches = [re.fullmatch(command + rb"(refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,119}|HEAD)", line)
               for line in body.splitlines()]
    updates = {match[3].decode(): (match[1].decode(), match[2].decode()) for match in matches if match}
    branches = updates.keys() - {"HEAD"}
    if ref is None and len(branches) == 1:
        ref = next(iter(branches))
    permitted = {ref, "HEAD"} if allow_head and (project or ref == "refs/heads/main") else {ref}
    if (len(body) >= 512 or not body.endswith(b"\n") or len(updates) != len(matches)
            or ref not in updates or updates.keys() - permitted or not projects.valid_branch(ref[11:])
            or any(pair != updates[ref] for pair in updates.values())):
        raise git_push.PushRejected("Push one permitted branch at a time.")
    old, new = updates[ref]
    if new == "0" * 40:
        raise git_push.PushRejected("Deleting the branch is disabled.")
    return old, new, ref


def accept(config):
    directory, key_hex, kind, resource, ref, revision, state, account_id = push_context()
    old, new, ref = check_update(ref, allow_head=True)
    target, limit = settings(config)
    repo = git_repos.Repository(git_executable(), directory, None, initialize=False)
    if old != git_repos.current_head(repo, ref):
        raise git_push.PushRejected("The branch changed. Fetch and rebase first.")
    key = bytes.fromhex(key_hex)
    def resolve_account(db):
        account = account_for(db, key, allow_project_key=kind == "projects")
        if account["id"] != account_id:
            raise accounts.SignInRequired
        return account

    git_repos.accept_update(repo, target, resolve_account, kind, resource, revision, state, old, new, limit, ref=ref)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    lookup = commands.add_parser("authorized-key")
    lookup.add_argument("key_type")
    lookup.add_argument("key_blob")
    connection = commands.add_parser("serve")
    connection.add_argument("key_hex")
    commands.add_parser("check")
    transaction = commands.add_parser("accept")
    transaction.add_argument("phase", choices=("preparing", "prepared", "committed", "aborted"))
    args = parser.parse_args()
    try:
        if args.action == "authorized-key":
            line = authorized_key(args.config, args.key_type, args.key_blob)
            if line:
                print(line)
        elif args.action == "serve":
            if not re.fullmatch(r"[0-9a-f]{64}", args.key_hex):
                raise accounts.SignInRequired
            serve(args.config, bytes.fromhex(args.key_hex))
        elif args.action == "check":
            check_update(push_context()[4])
        elif args.phase == "prepared":
            accept(args.config)
    except (accounts.SignInRequired, sharing.AccessDenied):
        parser.exit(1, "Paper Library Git access is unavailable.\n")
    except (ValueError, sharing.EditConflict) as error:
        parser.exit(1, f"Paper Library Git: {error}\n")
    except database.ERRORS + (OSError, subprocess.SubprocessError):
        parser.exit(1, "Paper Library could not process this Git request.\n")


if __name__ == "__main__":
    main()
