"""Read repository trees and reachable commit history for project collaborators."""

import gzip
import io
from itertools import islice
import json
import re
import os
import selectors
import time
from contextlib import contextmanager
from datetime import datetime, timezone
import shutil
import subprocess
from tempfile import SpooledTemporaryFile, TemporaryDirectory

from . import git_repos, project_cache, projects

PAGE_SIZE = 25
PREVIEW_BYTES = 128 * 1024
RANGE_LINES = 2000
BLAME_LINES = 500
BLAME_BYTES = 512 * 1024
HISTORY_FIELD_BYTES = 512 * 1024
RAW_BYTES = 32 * 1024 * 1024
ARCHIVE_BYTES = 48 * 1024 * 1024
ARCHIVE_SECONDS = 15


class DownloadLimit(ValueError):
    pass


@contextmanager
def project_repository(db, project_id):
    executable = shutil.which("git")
    if not executable:
        raise RuntimeError("Git is unavailable on this server.")
    pack = bytes(db.execute("SELECT pack FROM projects WHERE id=?", (project_id,)).fetchone()[0])

    def build(directory):
        repo = git_repos.Repository(executable, directory, None)
        repo.run("index-pack", "--stdin", input=pack)
        return repo

    with project_cache.checkout(project_cache.for_connection(db), project_id, pack, build) as directory:
        if directory is not None:
            repo = git_repos.Repository(executable, directory, None, initialize=False)
            repo.env["GIT_OPTIONAL_LOCKS"] = "0"
            yield repo
        else:
            with TemporaryDirectory(prefix="paper-project-view-") as temporary:
                yield build(temporary)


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


@contextmanager
def git_chunks(repo, args, *, allowed=(0,), timeout=8):
    deadline = time.monotonic() + timeout
    with subprocess.Popen([*repo.command, *args], env=repo.env, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process, selectors.DefaultSelector() as selector:
        def read_chunks():
            selector.register(process.stdout, selectors.EVENT_READ)
            while (remaining := deadline - time.monotonic()) > 0 and selector.select(remaining):
                chunk = os.read(process.stdout.fileno(), 16384)
                if chunk:
                    yield chunk
                else:
                    code = process.wait(timeout=max(0, deadline - time.monotonic()))
                    if code not in allowed:
                        raise subprocess.CalledProcessError(code, args)
                    return
            raise subprocess.TimeoutExpired(args, timeout)

        try:
            yield read_chunks()
        finally:
            if process.poll() is None:
                process.kill()


def bounded_git(repo, args, limit, *, allowed=(0,), timeout=8):
    """Read bounded output, with a deadline even if Git stops writing."""
    data = bytearray()
    with git_chunks(repo, args, allowed=allowed, timeout=timeout) as chunks:
        for chunk in chunks:
            remaining = limit - len(data)
            if len(chunk) > remaining:
                return bytes(data + chunk[:remaining]), True
            data.extend(chunk)
    return bytes(data), False


def read_text_line(repo, object_name, line):
    result = bytearray()
    with git_chunks(repo, ["cat-file", "blob", object_name]) as chunks:
        for chunk in chunks:
            if line > 1:
                separators = chunk.count(b"\n")
                if separators < line - 1:
                    line -= separators
                    continue
                chunk = chunk.split(b"\n", line - 1)[-1]
                line = 1
            if line == 1:
                text, separator, _ = chunk.partition(b"\n")
                result.extend(text[:PREVIEW_BYTES - len(result)])
                if separator or len(result) == PREVIEW_BYTES:
                    break
    return result.decode("utf-8", "replace") if line == 1 else None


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


ISSUE_REFERENCE = re.compile(r"(?<![\w#])(?:#|issue[ \t]+)([1-9][0-9]{0,18})(?!\w)", re.IGNORECASE)
ISSUE_HISTORY_LIMIT = 200


def issue_references(message):
    return {issue_id for match in ISSUE_REFERENCE.finditer(message) if (issue_id := int(match[1])) < 2**63}


def visible_issue_references(db, project_id, messages):
    ids = sorted(set().union(*(issue_references(message) for message in messages)))
    visible = set()
    for start in range(0, len(ids), 200):
        batch = ids[start:start + 200]
        placeholders = ",".join("?" for _ in batch)
        visible.update(row[0] for row in db.execute(
            f"SELECT id FROM project_issues WHERE project_id=? AND deleted_at IS NULL AND id IN ({placeholders})",
            (project_id, *batch)))
    return visible


def referencing_commits(db, project, issue_id):
    refs = json.loads(project["refs"])
    branch = projects.default_branch(refs)
    commits = []
    if not branch:
        return commits, False
    with project_repository(db, project["id"]) as repo:
        raw, clipped = bounded_git(repo, ["log", "-z", "--format=%H%x00%s%x00%B",
                                          f"--max-count={ISSUE_HISTORY_LIMIT + 1}", refs[branch], "--"], 512 * 1024)
        fields = raw.decode("utf-8", "replace").split("\0")
        count = (len(fields) - 1) // 3
        for index in range(min(count, ISSUE_HISTORY_LIMIT)):
            oid, subject, message = fields[3 * index:3 * index + 3]
            if issue_id in issue_references(message):
                commits.append({"id": oid, "subject": subject, "branch": branch})
    return commits, clipped or count > ISSUE_HISTORY_LIMIT


def read_blame(repo, revision, path, contents):
    if contents["kind"] != "file":
        return {"groups": [], "truncated": False, "unavailable": "Blame is available for text files."}
    if contents["preview"] != "text":
        return {"groups": [], "truncated": False, "unavailable":
                "Blame is unavailable for binary files." if contents["preview"] == "binary"
                else "Blame is unavailable for files over the preview size limit."}
    line_count = contents["text"].count("\n") + int(bool(contents["text"]) and not contents["text"].endswith("\n"))
    if not line_count:
        return {"groups": [], "truncated": False}
    raw, exceeded = bounded_git(repo, ["--literal-pathspecs", "blame", "--line-porcelain",
                                     "-L", f"1,{min(line_count, BLAME_LINES)}", revision, "--", path],
                                BLAME_BYTES)
    if exceeded:
        return {"groups": [], "truncated": False, "unavailable": "Blame exceeds the output limit."}
    groups = []
    for record in raw.decode("utf-8", "replace").split("\n"):
        if record.startswith("\t"):
            if not groups or groups[-1]["id"] != oid:
                groups.append({"id": oid, "start": number, "author": metadata["author"],
                               "date": datetime.fromtimestamp(int(metadata["author-time"]), timezone.utc).isoformat(),
                               "subject": metadata["summary"], "lines": []})
            groups[-1]["lines"].append(record[1:])
        else:
            header = re.fullmatch(r"([0-9a-f]{40}) [0-9]+ ([0-9]+)(?: [0-9]+)?", record)
            if header:
                oid, number = header[1], int(header[2])
                metadata = {}
            else:
                key, _, value = record.partition(" ")
                if key in ("author", "author-time", "summary"):
                    metadata[key] = value
    return {"groups": groups, "truncated": line_count > BLAME_LINES}


def path_history(repo, revision, path, offset):
    # Git applies --skip before following renames. Page the emitted commits instead.
    command = ["--literal-pathspecs", "log", "--follow", "-z", "--format=%H%x00%an%x00%aI%x00%s",
               revision, "--", path]
    fields = []
    pending = b""
    skipped = 0
    page = []
    with git_chunks(repo, command) as chunks:
        for chunk in chunks:
            *records, pending = (pending + chunk).split(b"\x00")
            if len(pending) > HISTORY_FIELD_BYTES:
                raise RuntimeError("Git history field exceeds the output limit.")
            for record in records:
                fields.append(record)
                if len(fields) != 4:
                    continue
                if skipped < offset:
                    skipped += 1
                else:
                    page.extend(field.decode("utf-8", "replace") for field in fields)
                    if len(page) == 4 * (PAGE_SIZE + 1):
                        return page
                fields.clear()
    return page


def read(db, account, project_id, *, branch, path="", commit=None, offset=0, line=None, blame=False,
         history=True, start=None, end=None):
    project = projects.scope(db, account, project_id)
    refs = json.loads(project["refs"])
    if not refs and not path and commit is None:
        if start is not None or end is not None:
            raise ValueError("Choose a text file for a line range.")
        result = {"kind": "empty", "entries": [], "path": "", "branch": branch, "head": None, "commit": None}
        if history:
            result.update(history=[], previous_offset=None, next_offset=None)
        return result
    branch, head, revision = resolve_revision(refs, branch, commit)
    validate_path(path)
    with project_repository(db, project_id) as repo:
        require_reachable(repo, head, revision)
        contents = read_path(repo, revision, path, line=line, start=start, end=end)
        if contents["kind"] == "directory":
            priority = ("readme.md", "readme.markdown", "readme.txt", "readme")
            candidates = {entry["name"].lower(): entry["name"] for entry in reversed(contents["entries"])
                          if entry["kind"] == "file" and entry["name"].lower() in priority}
            name = next((candidates[key] for key in priority if key in candidates), None)
            if name is not None:
                readme = "/".join(filter(None, (path, name)))
                contents["readme"] = {"path": readme, **read_path(repo, revision, readme)}
        if blame:
            contents["blame"] = read_blame(repo, revision, path, contents)
        result = {"branch": branch, "head": head, "commit": revision, "path": path, **contents}
        if not history:
            return result
        if path and contents["kind"] == "file":
            fields = path_history(repo, revision, path, offset)
        else:
            history = repo.output("--literal-pathspecs", "log", "-z", "--format=%H%x00%an%x00%aI%x00%s",
                                  f"--skip={offset}", f"--max-count={PAGE_SIZE + 1}", revision if path else head,
                                  "--", *([path] if path else []))
            fields = history.decode("utf-8", "replace").split("\x00")[:-1]
        commits = []
        for index in range(0, len(fields), 4):
            oid, author, date, subject = fields[index:index + 4]
            commits.append({"id": oid, "author": author, "date": date, "subject": subject})
        visible = visible_issue_references(db, project_id, (entry["subject"] for entry in commits))
        for entry in commits:
            entry["issue_refs"] = [str(issue_id) for issue_id in sorted(visible & issue_references(entry["subject"]))]
        return {**result, "history": commits[:PAGE_SIZE], "previous_offset": max(0, offset - PAGE_SIZE) if offset else None,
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


def read_path(repo, revision, path, *, line=None, start=None, end=None):
    object_name = f"{revision}:{path}" if path else f"{revision}^{{tree}}"
    try:
        kind = repo.output("cat-file", "-t", object_name).strip()
    except subprocess.CalledProcessError:
        raise LookupError("Path unavailable at this commit.") from None
    ranged = start is not None or end is not None
    if kind == b"tree":
        if ranged:
            raise ValueError("Choose a text file for a line range.")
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
    if ranged:
        if size > RAW_BYTES:
            raise ValueError("Line ranges are available for files up to 32 MiB.")
        raw, clipped = bounded_git(repo, ["cat-file", "blob", object_name], RAW_BYTES)
        if clipped or b"\x00" in raw:
            raise ValueError("Choose a UTF-8 text file for a line range.")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Choose a UTF-8 text file for a line range.") from None
        first = start or 1
        total = raw.count(b"\n") + bool(raw and not raw.endswith(b"\n"))
        last = min(end if end is not None else total, first + RANGE_LINES - 1, total)
        selected = b"".join(islice(io.BytesIO(raw), first - 1, last)) if first <= last else b""
        return {**result, "preview": "text", "text": selected[:PREVIEW_BYTES].decode("utf-8", "ignore"),
                "total_lines": total, "truncated": (len(selected) > PREVIEW_BYTES
                                                     or (total > 0 and (first > 1 or last < total)))}
    if size > PREVIEW_BYTES:
        excerpt = read_text_line(repo, object_name, line) if line else None
        if excerpt is not None:
            result["excerpt"] = {"line": line, "text": excerpt}
        return {**result, "preview": "too_large"}
    raw = repo.output("cat-file", "blob", object_name)
    if b"\x00" not in raw:
        try:
            return {**result, "text": raw.decode("utf-8"), "preview": "text"}
        except UnicodeDecodeError:
            pass
    return {**result, "preview": "binary"}


SEARCH_MATCHES = 100
SEARCH_BYTES = 64 * 1024


def search(db, account, project_id, *, branch, commit, query, path, ignore_case):
    refs = json.loads(projects.scope(db, account, project_id)["refs"])
    if not query.strip() or len(query.encode("utf-8")) > 256 or any(c in query for c in "\x00\r\n"):
        raise ValueError("Enter a single-line search of at most 256 bytes.")
    validate_path(path)
    branch, head, revision = resolve_revision(refs, branch, commit)
    args = ["--literal-pathspecs", "grep", "-I", "--fixed-strings", "--line-number", "-z"]
    if ignore_case:
        args.append("--ignore-case")
    with project_repository(db, project_id) as repo:
        require_reachable(repo, head, revision)
        raw, clipped = bounded_git(repo, [*args, "-e", query, revision, "--", *([path] if path else [])],
                                   SEARCH_BYTES, allowed=(0, 1))
    matches = []
    offset = 0
    prefix = revision.encode() + b":"
    while offset < len(raw) and len(matches) < SEARCH_MATCHES:
        # Git separates filename and line number with NUL. A filename can contain LF.
        path_end = raw.find(b"\0", offset)
        number_end = raw.find(b"\0", path_end + 1)
        end = raw.find(b"\n", number_end + 1)
        if min(path_end, number_end, end) < 0:
            break
        filename = raw[offset:path_end]
        if filename.startswith(prefix):
            try:
                name = filename[len(prefix):].decode("utf-8")
            except UnicodeDecodeError:
                # The repository browser only accepts UTF-8 names.
                pass
            else:
                matches.append({"path": name, "line": int(raw[path_end + 1:number_end]),
                                "text": raw[number_end + 1:end].decode("utf-8", "replace")})
        offset = end + 1
    return {"branch": branch, "commit": revision, "matches": matches, "truncated": clipped or offset < len(raw)}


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


@contextmanager
def download_revision(db, account, project_id, branch, commit):
    project = projects.scope(db, account, project_id)
    if not commit:
        raise ValueError("Choose a specific commit to download.")
    _, head, revision = resolve_revision(json.loads(project["refs"]), branch, commit)
    with project_repository(db, project_id) as repo:
        require_reachable(repo, head, revision)
        yield repo, revision, project["title"]


def download_name(name, fallback):
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:150].strip(".") or fallback


def read_raw(db, account, project_id, *, branch, commit, path):
    with download_revision(db, account, project_id, branch, commit) as (repo, revision, _):
        validate_path(path)
        if not path:
            raise ValueError("Choose a file to download.")
        object_name = f"{revision}:{path}"
        try:
            if repo.output("cat-file", "-t", object_name).strip() != b"blob":
                raise LookupError("File unavailable.")
        except subprocess.CalledProcessError:
            raise LookupError("File unavailable.") from None
        raw, truncated = bounded_git(repo, ["cat-file", "blob", object_name], RAW_BYTES)
        if truncated:
            raise DownloadLimit("File exceeds the 32 MiB download limit.")
    media_type = "application/octet-stream"
    if b"\x00" not in raw:
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
        else:
            media_type = "text/plain; charset=utf-8"
    return raw, media_type, download_name(path.rsplit("/", 1)[-1], "file")


@contextmanager
def source_archive(db, account, project_id, *, branch, commit):
    with SpooledTemporaryFile(max_size=1024 * 1024) as output:
        with download_revision(db, account, project_id, branch, commit) as (repo, revision, title):
            total = 0
            try:
                with git_chunks(repo, ["archive", "--format=tar", revision], timeout=ARCHIVE_SECONDS) as chunks:
                    with gzip.GzipFile(fileobj=output, mode="wb", compresslevel=1, mtime=0) as compressed:
                        for chunk in chunks:
                            total += len(chunk)
                            if total > ARCHIVE_BYTES:
                                raise DownloadLimit("Source archive exceeds the 48 MiB uncompressed limit.")
                            compressed.write(chunk)
            except subprocess.TimeoutExpired:
                raise DownloadLimit("Source archive generation exceeded the 15-second limit.") from None
        size = output.tell()
        output.seek(0)
        yield output, size, f"{download_name(title, 'project')}-{revision[:12]}.tar.gz"
