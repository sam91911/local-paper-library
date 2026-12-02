"""Read repository trees and reachable commit history for project collaborators."""

import json
import re
import os
import selectors
import time
from contextlib import contextmanager
import shutil
import subprocess
from tempfile import TemporaryDirectory

from . import git_repos, projects

PAGE_SIZE = 25
PREVIEW_BYTES = 128 * 1024


@contextmanager
def project_repository(db, project_id):
    executable = shutil.which("git")
    if not executable:
        raise RuntimeError("Git is unavailable on this server.")
    pack = db.execute("SELECT pack FROM projects WHERE id=?", (project_id,)).fetchone()[0]
    with TemporaryDirectory(prefix="paper-project-view-") as directory:
        repo = git_repos.Repository(executable, directory, None)
        repo.run("index-pack", "--stdin", input=bytes(pack))
        yield repo


def resolve_revision(refs, branch, commit):
    branch = branch or projects.default_branch(refs)
    if branch not in refs:
        raise LookupError("Branch unavailable.")
    if commit is not None and not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Choose a commit from the branch history.")
    return branch, refs[branch], commit or refs[branch]


def require_reachable(repo, head, revision):
    if revision != head:
        try:
            repo.run("merge-base", "--is-ancestor", revision, head)
        except subprocess.CalledProcessError as error:
            if error.returncode not in (1, 128):
                raise
            raise LookupError("Commit unavailable on this branch.") from None


def validate_path(path):
    if len(path.encode("utf-8")) > 4096 or "\x00" in path or (path and any(
            segment in ("", ".", "..") for segment in path.split("/"))):
        raise ValueError("Choose a repository path.")


def bounded_git(repo, args, limit, *, allowed=(0,), timeout=8):
    """Read at most limit + 1 bytes, with a deadline even if Git stops writing."""
    deadline = time.monotonic() + timeout
    with subprocess.Popen([*repo.command, *args], env=repo.env, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process, selectors.DefaultSelector() as selector:
        data = bytearray()
        try:
            selector.register(process.stdout, selectors.EVENT_READ)
            while len(data) <= limit:
                if not selector.select(max(0, deadline - time.monotonic())):
                    raise subprocess.TimeoutExpired(args, timeout)
                chunk = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(data)))
                if not chunk:
                    code = process.wait(timeout=max(0, deadline - time.monotonic()))
                    if code not in allowed:
                        raise subprocess.CalledProcessError(code, args)
                    return bytes(data), False
                data.extend(chunk)
            return bytes(data[:limit]), True
        finally:
            if process.poll() is None:
                process.kill()


DIFF_FILES = 40
DIFF_FILE_BYTES = 24 * 1024
DIFF_TOTAL_BYTES = 160 * 1024
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def read_diff(db, account, project_id, *, branch, commit=None, base=None):
    refs = json.loads(projects.scope(db, account, project_id)["refs"])
    branch, head, revision = resolve_revision(refs, branch, commit)
    if (base is None) == (commit is None):
        raise ValueError("Choose a commit or a base branch to compare.")
    with project_repository(db, project_id) as repo:
        require_reachable(repo, head, revision)
        if base is None:
            parents = repo.output("rev-list", "--parents", "-n", "1", revision).split()
            before = parents[1].decode("ascii") if len(parents) > 1 else EMPTY_TREE
        else:
            if base not in refs:
                raise LookupError("Base branch unavailable.")
            try:
                before = repo.output("merge-base", refs[base], revision).decode("ascii").strip()
            except subprocess.CalledProcessError as error:
                if error.returncode != 1:
                    raise
                raise LookupError("Branches have no common ancestor.") from None

        args = ["--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                "--no-color", "--find-renames", "-l1000"]
        pair = [before, revision, "--"]
        raw, truncated = bounded_git(repo, [*args, "--name-status", "-z", *pair], 256 * 1024)
        fields = iter(raw.split(b"\0")[:-1])
        files = []
        remaining = DIFF_TOTAL_BYTES
        for status in fields:
            path = next(fields, None)
            old_path = path if status.startswith(b"R") else None
            if old_path is not None:
                path = next(fields, None)
            if path is None or len(files) == DIFF_FILES:
                truncated = True
                break
            paths = [old_path, path] if old_path is not None else [path]
            stats, _ = bounded_git(repo, [*args, "--numstat", "-z", *pair, *paths], 8192)
            added, deleted, _ = stats.split(b"\t", 2)
            binary = added == b"-"
            patch, clipped = (b"", False)
            if not binary:
                patch, clipped = bounded_git(repo, [*args, "--patch", *pair, *paths],
                                             min(remaining, DIFF_FILE_BYTES))
                remaining -= len(patch)
            truncated |= clipped
            files.append({"path": path.decode("utf-8", "replace"),
                          "old_path": old_path.decode("utf-8", "replace") if old_path else None,
                          "status": {b"A": "added", b"D": "deleted", b"R": "renamed"}.get(status[:1], "modified"),
                          "added": None if binary else int(added), "deleted": None if binary else int(deleted),
                          "binary": binary, "patch": patch.decode("utf-8", "replace"), "truncated": clipped})
    return {"branch": branch, "base": base, "before": before, "commit": revision,
            "files": files, "truncated": truncated}


def read(db, account, project_id, *, branch, path="", commit=None, offset=0):
    project = projects.scope(db, account, project_id)
    refs = json.loads(project["refs"])
    if not refs and not path and commit is None:
        return {"kind": "empty", "entries": [], "history": [], "path": "", "branch": branch,
                "head": None, "commit": None, "previous_offset": None, "next_offset": None}
    branch, head, revision = resolve_revision(refs, branch, commit)
    validate_path(path)
    with project_repository(db, project_id) as repo:
        require_reachable(repo, head, revision)
        contents = read_path(repo, revision, path)
        if contents["kind"] == "directory":
            priority = ("readme.md", "readme.markdown", "readme.txt", "readme")
            candidates = {entry["name"].lower(): entry["name"] for entry in reversed(contents["entries"])
                          if entry["kind"] == "file" and entry["name"].lower() in priority}
            name = next((candidates[key] for key in priority if key in candidates), None)
            if name is not None:
                readme = "/".join(filter(None, (path, name)))
                contents["readme"] = {"path": readme, **read_path(repo, revision, readme)}
        history = repo.output("log", "-z", "--format=%H%x00%an%x00%aI%x00%s",
                              f"--skip={offset}", f"--max-count={PAGE_SIZE + 1}", head, "--")
        fields = history.decode("utf-8", "replace").split("\x00")[:-1]
        commits = []
        for index in range(0, len(fields), 4):
            oid, author, date, subject = fields[index:index + 4]
            commits.append({"id": oid, "author": author, "date": date, "subject": subject})
        return {"branch": branch, "head": head, "commit": revision, "path": path, **contents,
                "history": commits[:PAGE_SIZE], "previous_offset": max(0, offset - PAGE_SIZE) if offset else None,
                "next_offset": offset + PAGE_SIZE if len(commits) > PAGE_SIZE else None}


def compare_branches(db, account, project_id, *, base):
    project = projects.scope(db, account, project_id)
    refs = json.loads(project["refs"])
    if not refs:
        return {"base": None, "branches": []}
    base = base or projects.default_branch(refs)
    if base not in refs:
        raise LookupError("Base branch unavailable.")
    executable = shutil.which("git")
    if not executable:
        raise RuntimeError("Git is unavailable on this server.")
    base_tip = refs[base]
    comparisons = {base_tip: (0, 0, [base_tip])}
    pack = db.execute("SELECT pack FROM projects WHERE id=?", (project_id,)).fetchone()[0]
    with TemporaryDirectory(prefix="paper-project-branches-") as directory:
        repo = git_repos.Repository(executable, directory, None)
        repo.run("index-pack", "--stdin", input=bytes(pack))
        for tip in set(refs.values()) - comparisons.keys():
            behind, ahead = map(int, repo.output("rev-list", "--left-right", "--count",
                                                f"{base_tip}...{tip}").split())
            if behind and ahead:
                try:
                    ancestors = repo.output("merge-base", "--all", base_tip, tip).decode("ascii").split()
                except subprocess.CalledProcessError as error:
                    if error.returncode != 1:
                        raise
                    ancestors = []
            else:
                ancestors = [base_tip if ahead else tip]
            comparisons[tip] = (ahead, behind, ancestors)
    branches = []
    for name in sorted(refs, key=lambda name: (name != base, name.casefold(), name)):
        tip = refs[name]
        ahead, behind, ancestors = comparisons[tip]
        branches.append({"name": name, "tip": tip, "ahead": ahead, "behind": behind,
                         "common_ancestors": ancestors})
    return {"base": base, "branches": branches}


def read_path(repo, revision, path):
    object_name = f"{revision}:{path}" if path else f"{revision}^{{tree}}"
    try:
        kind = repo.output("cat-file", "-t", object_name).strip()
    except subprocess.CalledProcessError:
        raise LookupError("Path unavailable at this commit.") from None
    if kind == b"tree":
        entries = []
        for record in repo.output("ls-tree", "-z", object_name).split(b"\x00")[:-1]:
            metadata, name = record.split(b"\t", 1)
            mode, entry_kind, _ = metadata.split()
            try:
                label = name.decode("utf-8")
            except UnicodeDecodeError:
                label = name.decode("utf-8", "replace")
                entry_kind = b"other"
            if mode == b"120000":
                entry_kind = b"other"
            entries.append({"name": label, "kind": {b"tree": "directory", b"blob": "file"}.get(entry_kind, "other")})
        entries.sort(key=lambda entry: (entry["kind"] != "directory", entry["name"].casefold(), entry["name"]))
        return {"kind": "directory", "entries": entries}
    if kind != b"blob":
        raise LookupError("Path unavailable at this commit.")
    size = int(repo.output("cat-file", "-s", object_name))
    result = {"kind": "file", "size": size, "text": None}
    if size > PREVIEW_BYTES:
        return {**result, "preview": "too_large"}
    raw = repo.output("cat-file", "blob", object_name)
    if b"\x00" not in raw:
        try:
            return {**result, "text": raw.decode("utf-8"), "preview": "text"}
        except UnicodeDecodeError:
            pass
    return {**result, "preview": "binary"}


def read_image(db, account, project_id, *, branch, commit, path):
    refs = json.loads(projects.scope(db, account, project_id)["refs"])
    if commit is None or not path:
        raise ValueError("Choose an image at a specific commit.")
    _, head, revision = resolve_revision(refs, branch, commit)
    validate_path(path)
    with project_repository(db, project_id) as repo:
        require_reachable(repo, head, revision)
        try:
            entry = repo.output("--literal-pathspecs", "ls-tree", "-z", revision, "--", path)
            metadata, name = entry.rstrip(b"\0").split(b"\t", 1)
            mode, kind, oid = metadata.split()
            if name != path.encode() or kind != b"blob" or mode not in (b"100644", b"100755"):
                raise LookupError("Image unavailable.")
            if int(repo.output("cat-file", "-s", oid)) > PREVIEW_BYTES:
                raise LookupError("Image exceeds the preview limit.")
            raw = repo.output("cat-file", "blob", oid)
        except (subprocess.CalledProcessError, ValueError):
            raise LookupError("Image unavailable.") from None
    signatures = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
                  (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"))
    for signature, media_type in signatures:
        if raw.startswith(signature):
            return media_type, raw
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp", raw
    raise LookupError("Unsupported repository image.")
