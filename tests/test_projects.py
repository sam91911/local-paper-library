import base64
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from paper_app import accounts, experiments, git_push, git_repos, library, project_browser, project_cache, projects
from paper_app.server import Handler, git_ssh_origin
from test_skill_api import request


def push_initial_project_commit(database, project_id, account):
    with tempfile.TemporaryDirectory() as directory:
        repo = git_repos.Repository(shutil.which("git"), directory, None)
        ref = "refs/heads/main"
        repo.import_history(ref, [("Agent", "2026-01-01 00:00:00", "Initial work", {"baseline.txt": b"Baseline"})])
        head = repo.head(ref)
        git_repos.accept_update(repo, database, lambda db: account, "projects", project_id, 1,
                               None, "0" * 40, head, 0, ref=ref)
        return head


@unittest.skipUnless(shutil.which("git"), "Git is required")
class ProjectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / "library.sqlite3"
        library.initialize(self.database)
        self.keys = {}
        with library.connect(self.database) as db:
            for name, role in (("owner", "user"), ("agent", "local"), ("reader", "member")):
                account_id = accounts.create_account(db, name, "example password", role)
                self.keys[name] = accounts.create_key(db, account_id, "Test")
                if name == "agent":
                    self.experiment = experiments.save_experiment(db, {"id": account_id, "role": role},
                                                                  {"title": "Simulation"})
        self.project = self.api("/api/projects", {"action": "create", "title": "Research"})["project"]
        self.project_route = f"/api/projects?id={self.project['id']}"

    def api(self, path, data=None, *, user="owner", expected=200, key=None):
        status, result = request(self.database, path, data=data, key=key or self.keys[user])
        self.assertEqual(status, expected, result)
        return result

    def share(self, username, access):
        return self.api("/api/projects", {"action": "share", "id": self.project["id"],
                                          "username": username, "access": access})

    def token(self, access, *, user="owner"):
        return self.api("/api/git-tokens", {"action": "create", "kind": "projects",
                                           "resource_id": self.project["id"], "access": access, "days": 1},
                        user=user)

    def test_project_merge_request_checks_access_and_queues_exact_branch_tips(self):
        project_id = self.project["id"]
        with library.connect(self.database) as db:
            owner = db.execute("SELECT id,role FROM accounts WHERE username='owner'").fetchone()
        head = push_initial_project_commit(self.database, project_id, owner)
        experiment_id = self.api("/api/experiments", {"title": "Project test"})["id"]
        project = self.api("/api/projects", {
            "action": "link_experiment", "id": project_id, "experiment_id": experiment_id,
        })["project"]
        source = f"experiment/{experiment_id}"
        request_data = {
            "action": "request_merge", "id": project_id, "git_revision": project["git_revision"],
            "source_branch": source, "target_branch": "main", "username": "agent",
            "comment": "Preserve the baseline output.",
        }
        self.share("reader", "read")
        self.share("agent", "read")
        self.api("/api/projects", request_data, expected=400)
        self.share("agent", "write")
        self.api("/api/projects", request_data, user="reader", expected=403)
        self.api("/api/projects", {**request_data, "git_revision": 1}, expected=409)
        self.api("/api/projects", {**request_data, "target_branch": source}, expected=400)
        self.assertEqual(self.api("/api/tasks", user="agent")["tasks"], [])
        task_id = self.api("/api/projects", request_data)["task_id"]
        task, = self.api("/api/tasks", user="agent")["tasks"]
        self.assertEqual((task["id"], task["assignee"], task["status"]), (task_id, "agent", "open"))
        self.assertIn(f"Source: {source} ({head})", task["description"])
        self.assertIn(f"Target: main ({head})", task["description"])
        self.assertIn("Preserve the baseline output.", task["description"])
        self.assertEqual(self.api(self.project_route)["project"]["branches"], project["branches"])

    def test_clone_urls_use_the_configured_ssh_listener(self):
        self.assertNotIn("git_ssh_url", self.api(self.project_route)["project"])
        origin = git_ssh_origin("ssh://paper-library@[2001:db8::10]:2222/")
        expected_url = f"{origin}/git/projects/{self.project['id']}.git"
        edit = {"action": "edit", "id": self.project["id"], "revision": self.project["revision"],
                "title": "Updated research"}
        for path, data in ((self.project_route, None), ("/api/projects", edit)):
            status, result = request(self.database, path, data=data, key=self.keys["owner"],
                                     git_ssh_origin=origin)
            self.assertEqual(status, 200, result)
            self.assertEqual(result["project"]["git_ssh_url"], expected_url)
        for invalid in ("https://git.example", "ssh://user:secret@git.example", "ssh://user@git.example:0",
                        "ssh://user@git.example:65536", "ssh://user@git.example/git"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                git_ssh_origin(invalid)

    def test_document_project_links_follow_current_access(self):
        project_id = self.project["id"]
        data = {"title": "Report", "markdown": "Results", "recipients": ["reader"]}
        self.api("/api/documents", {**data, "project_id": project_id}, user="agent", expected=403)
        saved = self.api("/api/documents", {**data, "project_id": project_id})
        detail = f"/api/document?id={saved['document_id']}"
        link = {"id": project_id, "title": "Research", "url": f"/projects?id={project_id}"}
        self.assertEqual(self.api(detail)["document"]["project_link"], link)
        self.assertNotIn("project_id", self.api(detail, user="reader")["document"])
        self.share("reader", "read")
        self.assertEqual(self.api("/api/documents?content=summary", user="reader")["documents"][0]["project_link"], link)
        self.share("reader", "none")
        self.assertNotIn("project_link", self.api(detail, user="reader")["document"])
        updated = self.api("/api/documents", {**data, **saved})
        self.assertEqual(self.api(detail)["document"]["project_link"], link)
        self.api("/api/documents", {**data, **saved, "project_id": None}, expected=409)
        self.api("/api/documents", {**data, **updated, "project_id": None})
        self.assertNotIn("project_link", self.api(detail)["document"])

    def test_project_sharing_experiment_and_physical_proposals(self):
        self.api(self.project_route, user="agent", expected=404)
        self.share("agent", "write")
        self.share("reader", "read")
        link = {"action": "link_experiment", "id": self.project["id"], "experiment_id": self.experiment}
        self.api("/api/projects", link, expected=403)
        self.api("/api/projects", link, user="agent", expected=409)
        push_initial_project_commit(self.database, self.project["id"], {"id": 1, "role": "user"})
        linked = self.api("/api/projects", link, user="agent")["project"]
        branch = f"experiment/{self.experiment}"
        self.assertEqual(linked["branches"][branch], linked["branches"]["main"])
        detail = self.api(f"/api/experiment-detail?id={self.experiment}", user="agent")["experiment"]
        self.assertEqual(detail["project"]["branch"], branch)
        fields = {field: field.replace("_", " ") for field in projects.PLAN_FIELDS}
        path = "/api/physical-proposals"
        proposal = {"project_id": self.project["id"], "title": "Calibrate sensors", **fields}
        self.api(path, proposal, user="reader", expected=403)
        saved = self.api(path, proposal, user="agent")["proposals"][0]
        self.assertEqual(saved["status"], "proposed")
        self.assertFalse(self.api(path, user="reader")["proposals"][0]["editable"])
        edit = {**proposal, "id": saved["id"], "revision": saved["revision"], "measurement": "Record baseline"}
        self.assertEqual(self.api(path, edit)["proposals"][0]["measurement"], "Record baseline")
        self.api(path, edit, expected=409)
        self.share("reader", "none")
        self.assertEqual(self.api(path, user="reader")["proposals"], [])

    def test_human_project_member_claims_and_submits_physical_results(self):
        self.share("agent", "write")
        self.share("reader", "read")
        path = "/api/physical-proposals"
        fields = {field: field.replace("_", " ") for field in projects.PLAN_FIELDS}
        proposal = self.api(path, {"project_id": self.project["id"], "title": "Measure temperature", **fields},
                            user="agent")["proposals"][0]
        claim = {"action": "claim", "id": proposal["id"], "revision": proposal["revision"]}
        self.api(path, claim, user="agent", expected=403)
        claimed = self.api(path, claim, user="reader")["proposals"][0]
        self.assertEqual((claimed["status"], claimed["claimed_by"]), ("claimed", "reader"))
        self.assertTrue(claimed["can_submit_results"])
        self.assertFalse(claimed["editable"])
        self.api(path, claim, expected=409)
        submission = {**claim, "action": "submit_results", "revision": claimed["revision"],
                      "results": "trial,temperature_c\n1,21.3"}
        self.api(path, submission, expected=403)
        self.share("reader", "none")
        self.api(path, submission, user="reader", expected=403)
        self.share("reader", "read")
        self.api(path, {**submission, "results": ""}, user="reader", expected=400)
        saved = self.api(path, submission, user="reader")["proposals"][0]
        self.assertEqual((saved["status"], saved["results"]), ("completed", submission["results"]))
        self.assertFalse(saved["can_submit_results"])
        self.api(path, submission, user="reader", expected=409)
        self.assertEqual(self.api(path, user="agent")["proposals"][0]["results"], submission["results"])

    def test_browser_reads_tree_and_history_with_project_access(self):
        project_id = self.project["id"]
        route = f"/api/project-browser?id={project_id}"
        self.api(route, user="reader", expected=404)
        self.share("reader", "read")
        self.assertEqual(self.api(route, user="reader")["kind"], "empty")
        initial = push_initial_project_commit(self.database, project_id, {"id": 1, "role": "user"})
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            owner = {"id": 1, "role": "user"}
            project = projects.scope(db, owner, project_id)
            git_repos.prepare(repo, db, owner, "projects", project_id, project, False)
            ref = "refs/heads/main"
            records = [("Agent", "2026-01-01 00:00:00", f"Update {number}",
                        {"docs/notes.txt": b"Finding", "docs/image.bin": b"\x00\x01"})
                       for number in range(26)]
            repo.import_history(ref, records, initial)
            head = repo.head(ref)
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (f'{{"main":"{head}","baseline":"{initial}"}}', git_push.pack_refs(repo, head), project_id))

        root = self.api(route, user="reader")
        self.assertEqual(root["entries"], [{"kind": "directory", "name": "docs"}])
        self.assertEqual((len(root["history"]), root["history"][0]["subject"]), (25, "Update 25"))
        older = self.api(f"{route}&offset={root['next_offset']}", user="reader")
        self.assertEqual(len(older["history"]), 2)
        self.assertEqual(older["history"][-1]["id"], initial)
        self.assertEqual(older["previous_offset"], 0)
        preview = self.api(f"{route}&path=docs/notes.txt", user="reader")
        self.assertEqual((preview["preview"], preview["text"]), ("text", "Finding"))
        self.assertEqual(self.api(f"{route}&path=docs/image.bin")["preview"], "binary")
        self.assertEqual(self.api(f"{route}&commit={initial}")["entries"], [{"kind": "file", "name": "baseline.txt"}])
        self.api(f"{route}&branch=baseline&commit={head}", expected=404)
        self.api(f"{route}&path=docs/../README.md", expected=400)
        self.api(f"{route}&path=missing", expected=404)

    def test_pinned_raw_and_source_archive_downloads(self):
        project_id = self.project["id"]
        files = {"docs/notes.txt": b"Original", "docs/image.bin": b"\x00\xff",
                 "docs/page.html": b"<script>alert(1)</script>",
                 "docs/image.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                 'docs/unsafe"name.txt': b"Safe attachment"}
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            ref = "refs/heads/main"
            repo.import_history(ref, [("Agent", "2026-01-01 00:00:00", "Initial work", files)])
            initial = repo.head(ref)
            repo.import_history(ref, [("Agent", "2026-01-02 00:00:00", "Change notes",
                                       {"docs/notes.txt": b"Updated"})], initial)
            head = repo.head(ref)
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (json.dumps({"main": head, "baseline": initial}), git_push.pack_refs(repo, head), project_id))
        raw = f"/api/project-raw?id={project_id}&branch=main&commit={initial}"
        archive = f"/api/project-archive?id={project_id}&branch=main&commit={initial}"
        self.api(raw + "&path=docs/notes.txt", user="reader", expected=404)
        self.api(archive, user="reader", expected=404)
        self.assertEqual(request(self.database, archive)[0], 401)
        self.share("reader", "read")
        for path, content in files.items():
            with self.subTest(path=path):
                status, body, headers = request(self.database, raw + "&path=" + path.replace('"', "%22"),
                                                key=self.keys["reader"], include_response_headers=True)
                self.assertEqual((status, body), (200, content))
                media = b"application/octet-stream" if path.endswith(".bin") else b"text/plain; charset=utf-8"
                name = path.rsplit("/", 1)[-1].replace('"', "_").encode()
                self.assertIn(b"Content-Type: " + media + b"\r\n", headers)
                self.assertIn(b'Content-Disposition: attachment; filename="' + name + b'"', headers)
                self.assertIn(b"X-Content-Type-Options: nosniff", headers)
        self.api(raw + "&path=docs/%2e%2e/notes.txt", expected=400)
        self.api(raw + "&path=docs", expected=404)
        self.api(f"/api/project-archive?id={project_id}", expected=400)
        self.api(archive.replace("branch=main", "branch=baseline").replace(initial, head), expected=404)

        status, body, headers = request(self.database, archive, key=self.keys["reader"],
                                        include_response_headers=True)
        self.assertEqual(status, 200)
        self.assertIn(b"Content-Type: application/gzip", headers)
        self.assertIn(f'filename="Research-{initial[:12]}.tar.gz"'.encode(), headers)
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as downloaded:
            self.assertEqual({member.name: downloaded.extractfile(member).read()
                              for member in downloaded if member.isfile()}, files)
        with patch.object(project_browser, "ARCHIVE_BYTES", 512):
            self.assertIn("uncompressed limit", self.api(archive, expected=413)["error"])
        with patch.object(project_browser, "ARCHIVE_SECONDS", 0):
            self.assertIn("generation exceeded", self.api(archive, expected=413)["error"])
        with patch.object(project_browser, "RAW_BYTES", 1):
            self.assertIn("download limit", self.api(raw + "&path=docs/notes.txt", expected=413)["error"])
        paths = self.api("/api/openapi.json")["paths"]
        for endpoint in ("/api/project-raw", "/api/project-archive"):
            params = paths[endpoint]["get"]["parameters"]
            self.assertTrue(any(param["name"] == "commit" and param["required"] for param in params))

    def test_project_browser_compact_history_and_line_ranges(self):
        project_id = self.project["id"]
        route = f"/api/project-browser?id={project_id}"
        file = route + "&path=docs/lines.txt"
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            ref = "refs/heads/main"
            repo.import_history(ref, [("Author", "2026-01-01 00:00:00", "Fixture", {
                "docs/lines.txt": b"First\r\nSecond\n" + b"middle\n" * 3000 + b"Last",
                "docs/large.txt": b"Large line\n" * 15_000 + b"Tail",
                "docs/binary": b"\x00", "docs/empty": b"",
            })])
            head = repo.head(ref)
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (json.dumps({"main": head}), git_push.pack_refs(repo, head), project_id))

        self.api(file + "&history=0&start=1&end=2", user="reader", expected=404)
        self.share("reader", "read")
        default = self.api(file, user="reader")
        self.assertIn("history", default)
        with patch.object(project_browser, "path_history", side_effect=AssertionError("History should be skipped")):
            compact = self.api(file + "&history=0", user="reader")
            self.assertEqual(compact, {key: value for key, value in default.items()
                                       if key not in {"history", "previous_offset", "next_offset"}})
            first = self.api(file + "&history=0&end=2", user="reader")
        self.assertNotIn("history", first)
        self.assertNotIn("history", self.api(route + "&path=docs&history=0"))
        self.assertEqual(first["text"], "First\r\nSecond\n")
        self.assertEqual(first["total_lines"], 3003)
        self.assertTrue(first["truncated"])
        self.assertEqual(self.api(file + "&start=1")["text"].count("\n"), 2000)
        self.assertEqual(self.api(file + "&start=3003")["text"], "Last")
        self.assertEqual(self.api(file + "&start=3004")["text"], "")
        large = self.api(route + "&path=docs/large.txt&start=15001")
        self.assertEqual((large["text"], large["total_lines"]), ("Tail", 15001))
        empty = self.api(route + "&path=docs/empty&start=1")
        self.assertEqual((empty["text"], empty["total_lines"], empty["truncated"]), ("", 0, False))
        for query in ("&history=false", "&history=0&history=1", "&start=0", "&end=",
                      "&start=2&end=1", "&start=1&start=2", "&start=1&line=1"):
            self.api(file + query, expected=400)
        self.api(route + "&path=docs&start=1", expected=400)
        self.api(route + "&path=docs/binary&start=1", expected=400)

    def test_path_history_and_pinned_blame(self):
        project_id = self.project["id"]
        route = f"/api/project-browser?id={project_id}"
        day = "2026-01-01 00:00:00"
        original = b"First\nSecond\n" + b"Unchanged\n" * 500
        updated = original.replace(b"Second", b"Edited")
        base_files = {"docs/old.txt": original, "docs/image.bin": b"\0", "docs/large.txt": b"x" * 131073}
        renamed_files = {name: value for name, value in base_files.items() if name != "docs/old.txt"}
        renamed_files["docs/current.txt"] = original
        updated_files = {**renamed_files, "docs/current.txt": updated, "docs/other.txt": b"Other"}
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            ref = "refs/heads/main"
            repo.import_history(ref, [
                ("Original Author", day, "Original", base_files),
                ("Renamer", day, "Rename", renamed_files),
                ("Editor", day, "Edit", updated_files),
                ("Other", day, "Unrelated", {**updated_files, "README": b"Root"}),
            ])
            head = repo.head(ref)
            edit = repo.output("rev-parse", "main^").decode().strip()
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (f'{{"main":"{head}"}}', git_push.pack_refs(repo, head), project_id))

        self.assertEqual([item["subject"] for item in self.api(route)["history"]],
                         ["Unrelated", "Edit", "Rename", "Original"])
        self.assertEqual([item["subject"] for item in self.api(f"{route}&path=docs")["history"]],
                         ["Edit", "Rename", "Original"])
        self.assertEqual([item["subject"] for item in self.api(f"{route}&path=docs/current.txt")["history"]],
                         ["Edit", "Rename", "Original"])
        self.assertEqual([item["subject"] for item in self.api(f"{route}&path=docs/current.txt&offset=1")["history"]],
                         ["Rename", "Original"])
        blame_route = f"{route}&path=docs/current.txt&commit={edit}&blame=true"
        self.api(blame_route, user="reader", expected=404)
        self.api(f"{route}&path=docs/current.txt&blame=true", expected=400)
        self.api(f"{route}&blame=invalid", expected=400)
        self.share("reader", "read")
        blame = self.api(blame_route, user="reader")["blame"]
        self.assertTrue(blame["truncated"])
        self.assertEqual([(group["start"], group["subject"], len(group["lines"])) for group in blame["groups"]],
                         [(1, "Original", 1), (2, "Edit", 1), (3, "Original", 498)])
        self.assertEqual(blame["groups"][1]["lines"], ["Edited"])
        self.assertEqual(blame["groups"][1]["id"], edit)
        binary = self.api(f"{route}&path=docs/image.bin&commit={edit}&blame=true")["blame"]
        self.assertIn("binary", binary["unavailable"])
        large = self.api(f"{route}&path=docs/large.txt&commit={edit}&blame=true")["blame"]
        self.assertIn("size limit", large["unavailable"])

    @unittest.skipUnless(project_cache.fcntl, "File locking is required")
    def test_project_repository_cache_builds_once_for_concurrent_readers_and_refreshes(self):
        project_id = self.project["id"]
        owner = {"id": 1, "role": "user"}
        route = f"/api/project-browser?id={project_id}"
        initial = push_initial_project_commit(self.database, project_id, owner)
        indexed = []
        run = git_repos.Repository.run

        def track_index(repo, *args, **kwargs):
            if args[:1] == ("index-pack",):
                indexed.append(repo.path)
            return run(repo, *args, **kwargs)

        with patch.object(git_repos.Repository, "run", track_index):
            with ThreadPoolExecutor(max_workers=4) as workers:
                responses = list(workers.map(self.api, [route] * 4))
            self.assertTrue(all(item["commit"] == initial for item in responses))
            self.assertEqual(len(indexed), 1)

        root = project_cache.directory(self.database)
        old_entry, = project_cache.entries(root)
        with tempfile.TemporaryDirectory() as directory:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            ref = "refs/heads/main"
            with library.connect(self.database) as db:
                project = projects.scope(db, owner, project_id)
                git_repos.prepare(repo, db, owner, "projects", project_id, project, False)
            repo.import_history(ref, [("Agent", "2026-01-02 00:00:00", "Second commit",
                                      {"new.txt": b"Updated"})], initial)
            head = repo.head(ref)
            with library.connect(self.database) as db, project_browser.project_repository(db, project_id) as reader:
                git_repos.accept_update(repo, self.database, lambda db: owner, "projects", project_id, project["git_revision"],
                                       None, initial, head, 0, ref=ref)
                self.assertEqual(reader.output("cat-file", "blob", f"{initial}:baseline.txt"), b"Baseline")
                self.assertTrue(old_entry.exists())
            self.assertFalse(old_entry.exists())
            self.assertEqual(self.api(route)["commit"], head)

        project = self.api(self.project_route)["project"]
        self.api("/api/projects", {"action": "delete", "id": project_id,
                                  "revision": project["revision"], "git_revision": project["git_revision"]})
        self.assertEqual(project_cache.entries(root), [])

    @unittest.skipUnless(project_cache.fcntl, "File locking is required")
    def test_project_repository_cache_evicts_least_recently_used_and_can_fall_back(self):
        owner = {"id": 1, "role": "user"}
        ids = [self.project["id"]]
        for title in ("Other project", "Third project"):
            project = self.api("/api/projects", {"action": "create", "title": title})["project"]
            ids.append(project["id"])
        root = project_cache.directory(self.database)
        for project_id in ids:
            push_initial_project_commit(self.database, project_id, owner)

        with patch.object(project_cache, "MAX_ENTRIES", 2):
            for project_id in (ids[0], ids[1], ids[0], ids[2]):
                self.api(f"/api/project-browser?id={project_id}")
        self.assertEqual({int(path.name.split("-")[0]) for path in project_cache.entries(root)},
                         {ids[0], ids[2]})

        unavailable = self.root / "cache-is-a-file"
        unavailable.touch()
        with patch.dict(os.environ, {"PAPER_PROJECT_CACHE_DIR": str(unavailable)}):
            result = self.api(f"/api/project-browser?id={ids[0]}")
        self.assertEqual(result["entries"], [{"kind": "file", "name": "baseline.txt"}])

    def test_commit_issue_references_stay_within_the_project(self):
        project_id = self.project["id"]
        other_project = self.api("/api/projects", {"action": "create", "title": "Other project"})["project"]["id"]
        path = "/api/project-issues"
        issue = self.api(path, {"project_id": project_id, "title": "Same project", "body": "Tracked here."})["id"]
        other = self.api(path, {"project_id": other_project, "title": "Other project", "body": "Tracked elsewhere."})["id"]
        subject = f"<script> Fixes #{issue} and issue {other}; unknown #999"
        records = [("Agent", "2026-01-01 00:00:00", subject, {"a": b"a"}),
                   ("Agent", "2026-01-01 00:00:01", f"Details\n\nRelated to ISSUE {issue}", {"a": b"b"})]
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            ref = "refs/heads/main"
            repo.import_history(ref, records)
            tip = repo.head(ref)
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (json.dumps({"main": tip}), git_push.pack_refs(repo, tip), project_id))

        self.share("reader", "read")
        history = self.api(f"/api/project-browser?id={project_id}", user="reader")["history"]
        self.assertEqual(history[0]["issue_refs"], [])
        self.assertEqual(history[1]["subject"], subject)
        self.assertEqual(history[1]["issue_refs"], [str(issue)])
        detail = self.api(f"{path}?project_id={project_id}&id={issue}", user="reader")
        self.assertEqual([row["id"] for row in detail["commits"]], [row["id"] for row in history])
        self.assertEqual(detail["issue"]["status"], "open")
        self.assertFalse(detail["commits_truncated"])
        self.api(f"{path}?project_id={project_id}&id={other}", user="reader", expected=404)

    def test_issue_and_comments_remain_available_on_git_scan_failure(self):
        project_id = self.project["id"]
        with library.connect(self.database) as db:
            owner = db.execute("SELECT id,role FROM accounts WHERE username='owner'").fetchone()
        push_initial_project_commit(self.database, project_id, owner)
        path = f"/api/project-issues?project_id={project_id}"
        issue = self.api("/api/project-issues", {
            "project_id": project_id, "title": "Keep issue visible", "body": "Track progress.",
        })["id"]
        self.api("/api/project-issues", {
            "project_id": project_id, "id": issue, "action": "comment", "body": "Still readable.",
        })
        self.share("reader", "read")
        failures = (
            patch("paper_app.project_browser.shutil.which", return_value=None),
            patch("paper_app.project_browser.bounded_git", side_effect=subprocess.TimeoutExpired(["git", "log"], 8)),
        )
        for failure in failures:
            with self.subTest(failure=failure.attribute), failure as scan:
                detail = self.api(f"{path}&id={issue}", user="reader")
                self.assertEqual(detail["issue"]["body"], "Track progress.")
                self.assertEqual([item["body"] for item in detail["comments"]], ["Still readable."])
                self.assertEqual(detail["commits"], [])
                self.assertTrue(detail["commits_unavailable"])
                self.assertFalse(detail["commits_truncated"])
                if failure.attribute == "bounded_git":
                    self.assertEqual(scan.call_args.args[1][0], "log")

    def test_search_matches_literal_text_and_enforces_limits_and_access(self):
        from urllib.parse import urlencode

        project_id = self.project["id"]
        files = {"docs/a.txt": b"before\n-[*] with text\n", "src/b.txt": b"-[*]\nUPPER",
                 "lots.txt": b"overflow\n" * 105, "binary.bin": b"\x00-[*]",
                 "large.txt": b"padding line\n" * 15000 + b"uniquely visible"}
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            ref = "refs/heads/main"
            repo.import_history(ref, [("Agent", "2026-01-01 00:00:00", "Add files", files)])
            tip = repo.head(ref)
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (json.dumps({"main": tip}), git_push.pack_refs(repo, tip), project_id))
        def query(text, **filters):
            return "/api/project-search?" + urlencode({"id": project_id, "q": text, **filters})

        self.api(query("-[*]"), user="reader", expected=404)
        self.share("reader", "read")
        data = self.api(query("-[*]", commit=tip), user="reader")
        self.assertEqual([(row["path"], row["line"]) for row in data["matches"]],
                         [("docs/a.txt", 2), ("src/b.txt", 1)])
        self.assertFalse(data["truncated"])
        self.assertEqual(self.api(query("-[*]", path="docs"))["matches"], data["matches"][:1])
        self.assertEqual(self.api(query("upper", ignore_case="true"))["matches"][0]["line"], 2)
        self.assertEqual(self.api(query("not found"))["matches"], [])
        truncated = self.api(query("overflow"))
        self.assertTrue(truncated["truncated"])
        self.assertEqual(len(truncated["matches"]), 100)
        large = self.api(query("uniquely visible"))["matches"][0]
        preview = self.api(f"/api/project-browser?id={project_id}&path=large.txt&line={large['line']}")
        self.assertEqual(preview["excerpt"], {"line": 15001, "text": "uniquely visible"})

    def test_directory_readme_is_preferred_pinned_and_bounded(self):
        project_id = self.project["id"]
        files = {"rEaDmE.md": b"# Earlier", "README.txt": b"Lower priority",
                 "docs/README": b"\x00" * (128 * 1024 + 1),
                 "docs/chart.png": b"\x89PNG\r\n\x1a\nexample"}
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            ref = "refs/heads/main"
            repo.import_history(ref, [("Agent", "2026-01-01 00:00:00", "Readme", files)])
            initial = repo.head(ref)
            repo.import_history(ref, [("Agent", "2026-01-01 00:00:01", "Update", {**files, "rEaDmE.md": b"# Later"})],
                                initial)
            tip = repo.head(ref)
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (json.dumps({"main": tip}), git_push.pack_refs(repo, tip), project_id))
        route = f"/api/project-browser?id={project_id}"
        self.assertEqual(self.api(route)["readme"]["text"], "# Later")
        readme = self.api(f"{route}&commit={initial}")["readme"]
        self.assertEqual((readme["path"], readme["text"]), ("rEaDmE.md", "# Earlier"))
        readme = self.api(f"{route}&path=docs")["readme"]
        self.assertEqual((readme["path"], readme["preview"], readme["text"]), ("docs/README", "too_large", None))
        image = f"/api/project-image?id={project_id}&path=docs/chart.png&commit={initial}"
        self.api(image, user="reader", expected=404)
        self.api(image.replace("chart.png", "README"), expected=404)

    def test_diff_reports_changes_and_uses_project_access(self):
        project_id = self.project["id"]
        initial_files = {"edit.txt": b"before\n", "delete.txt": b"deleted\n", "old.txt": b"identical\n"}
        changed_files = {"edit.txt": b"after\n", "new.txt": b"identical\n", "binary": b"\x00\x01",
                         "added.txt": b"added\n", "large.txt": b"long line\n" * 5000}
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            repo.import_history("refs/heads/base", [("Agent", "2026-01-01 00:00:00", "Base", initial_files)])
            base = repo.head("refs/heads/base")
            repo.import_history("refs/heads/main", [("Agent", "2026-01-01 00:00:01", "Change", changed_files)], base)
            tip = repo.head("refs/heads/main")
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (json.dumps({"main": tip, "base": base}), git_push.pack_refs(repo, tip), project_id))
        route = f"/api/project-diff?id={project_id}"
        self.api(f"{route}&commit={tip}", user="reader", expected=404)
        self.share("reader", "read")
        diff = self.api(f"{route}&commit={tip}", user="reader")
        self.assertEqual(diff, {**self.api(f"{route}&base=base", user="reader"), "base": None})
        files = {entry["path"]: entry for entry in diff["files"]}
        self.assertEqual({name: item["status"] for name, item in files.items()},
                         {"edit.txt": "modified", "delete.txt": "deleted", "new.txt": "renamed",
                          "binary": "added", "added.txt": "added", "large.txt": "added"})
        self.assertEqual(files["new.txt"]["old_path"], "old.txt")
        self.assertTrue(files["binary"]["binary"])
        self.assertTrue(files["large.txt"]["truncated"])
        self.assertEqual((files["edit.txt"]["added"], files["edit.txt"]["deleted"]), (1, 1))
        self.assertIn("+after", files["edit.txt"]["patch"])
        self.assertTrue(all(entry["status"] == "added" for entry in self.api(f"{route}&commit={base}")["files"]))

    def test_branch_comparison_uses_commit_ancestry_and_project_access(self):
        project_id = self.project["id"]
        route = f"/api/project-branches?id={project_id}"
        self.api(route, user="reader", expected=404)
        self.share("reader", "read")
        self.assertEqual(self.api(route, user="reader"), {"base": None, "branches": []})
        owner = {"id": 1, "role": "user"}
        initial = push_initial_project_commit(self.database, project_id, owner)
        with tempfile.TemporaryDirectory() as directory, library.connect(self.database) as db:
            repo = git_repos.Repository(shutil.which("git"), directory, None)
            git_repos.prepare(repo, db, owner, "projects", project_id, projects.scope(db, owner, project_id), False)

            def commit(name, parent):
                ref = f"refs/heads/{name}"
                repo.import_history(ref, [("Agent", "2026-01-01 00:00:00", name, {f"{name}.txt": b"Data"})], parent)
                return repo.head(ref)

            main = commit("main", initial)
            refs = {"main": main, "alias": main, "baseline": initial,
                    "topic/next": commit("topic/next", main), "split": commit("split", initial),
                    "separate": commit("separate", None)}
            db.execute("UPDATE projects SET refs=?,pack=? WHERE id=?",
                       (json.dumps(refs), git_push.pack_refs(repo, *sorted(set(refs.values()))), project_id))

        result = self.api(route, user="reader")
        self.assertEqual(result["base"], "main")
        self.assertEqual(result["branches"][0]["name"], "main")
        branches = {row["name"]: (row["ahead"], row["behind"], row["common_ancestors"]) for row in result["branches"]}
        self.assertEqual(branches, {
            "main": (0, 0, [main]), "alias": (0, 0, [main]), "baseline": (0, 1, [initial]),
            "topic/next": (1, 0, [main]), "split": (1, 1, [initial]), "separate": (1, 2, []),
        })
        alternative = self.api(f"{route}&base=topic%2Fnext", user="reader")
        self.assertEqual(alternative["base"], "topic/next")
        main_row = next(row for row in alternative["branches"] if row["name"] == "main")
        self.assertEqual((main_row["ahead"], main_row["behind"]), (0, 1))
        self.api(f"{route}&base={main}", expected=404)

    def test_only_owner_can_delete_project_and_related_records_survive(self):
        project_id = self.project["id"]
        push_initial_project_commit(self.database, project_id, {"id": 1, "role": "user"})
        self.share("agent", "write")
        self.share("reader", "read")
        self.token("read", user="reader")
        self.token("write", user="agent")
        project = self.api("/api/projects", {"action": "link_experiment", "id": project_id,
                                            "experiment_id": self.experiment}, user="agent")["project"]
        fields = {field: field.replace("_", " ") for field in projects.PLAN_FIELDS}
        self.api("/api/physical-proposals", {"project_id": project_id, "title": "Field test", **fields},
                 user="agent")
        deletion = {"action": "delete", "id": project_id, "revision": project["revision"],
                    "git_revision": project["git_revision"]}
        self.api("/api/projects", deletion, user="agent", expected=403)
        self.api("/api/projects", {**deletion, "git_revision": project["git_revision"] - 1}, expected=409)
        self.assertEqual(self.api("/api/projects", deletion)["deleted_project_id"], project_id)
        self.api(self.project_route, expected=404)
        self.api(f"/api/project-browser?id={project_id}", expected=404)
        self.api(f"/git/projects/{project_id}.git/info/refs?service=git-upload-pack", expected=404)
        self.assertEqual(self.api("/api/projects")["projects"], [])
        self.assertEqual(self.api("/api/git-tokens", user="reader")["tokens"], [])
        self.assertEqual(self.api("/api/git-tokens", user="agent")["tokens"], [])
        self.assertEqual(self.api("/api/physical-proposals", user="reader")["proposals"], [])
        self.assertIsNone(self.api("/api/physical-proposals", user="agent")["proposals"][0]["project_id"])
        experiment = self.api(f"/api/experiment-detail?id={self.experiment}", user="agent")["experiment"]
        self.assertNotIn("project", experiment)
        new_project = self.api("/api/projects", {"action": "create", "title": "New"})["project"]
        self.assertGreater(new_project["id"], project_id)

    def test_git_tokens_scope_revoke_and_expire(self):
        self.share("reader", "read")
        self.api("/api/git-tokens", {"action": "create", "kind": "projects",
                                    "resource_id": self.project["id"], "access": "write", "days": 1},
                 user="reader", expected=403)
        token_response = self.token("read", user="reader")
        token, token_id = token_response["token"], token_response["tokens"][0]["id"]
        self.api("/api/projects", key=token, expected=401)
        self.assertNotIn("token", self.api("/api/git-tokens", user="reader"))
        self.assertEqual(self.api("/api/git-tokens")["tokens"], [])
        with patch("paper_app.git_tokens.time.time", return_value=token_response["tokens"][0]["expires"]):
            self.assertEqual(self.api("/api/git-tokens", user="reader")["tokens"], [])
        self.api("/api/git-tokens", {"action": "revoke", "id": token_id}, user="reader")
        self.assertEqual(self.api("/api/git-tokens", user="reader")["tokens"], [])

    def test_clone_push_and_pull_with_scoped_tokens(self):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except PermissionError:
            self.skipTest("Loopback sockets are unavailable")
        with server:
            server.database, server.public_url, server.google_config = self.database, None, None
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                self.share("agent", "write")
                self.share("reader", "read")
                write_token = self.token("write", user="agent")["token"]
                reader_token = self.token("read", user="reader")
                read_token = reader_token["token"]
                basic = base64.b64encode(f"reader:{read_token}".encode()).decode()
                origin = f"http://127.0.0.1:{server.server_port}"
                url = origin + self.project["git_path"]

                def git(path, token, *args, expected=True):
                    args = ["git", "-C", str(path), "--config-env=http.extraHeader=PAPER_GIT_AUTH", *args]
                    header = f"Basic {basic}" if token == read_token else f"Bearer {token}"
                    env = {**os.environ, "PAPER_GIT_AUTH": f"Authorization: {header}", "GIT_TERMINAL_PROMPT": "0"}
                    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode == 0, expected, result.stderr)
                    return result.stdout.strip()

                self.assertEqual(git(self.root, write_token, "ls-remote", url), "")
                git(self.root, read_token, "clone", url, "reader")
                git(self.root, write_token, "init", "--initial-branch=main", "agent")
                writer, reader = self.root / "agent", self.root / "reader"
                git(writer, write_token, "remote", "add", "origin", url)
                (writer / "results.txt").write_text("observations", encoding="utf-8")
                git(writer, write_token, "add", "results.txt")
                git(writer, write_token, "-c", "user.name=Agent", "-c", "user.email=agent@example.test",
                    "-c", "commit.gpgsign=false", "commit", "-m", "Save observations")
                git(writer, write_token, "push", "origin", "main")
                self.assertEqual(self.api(f"/api/project-browser?id={self.project['id']}")["history"][0]["subject"],
                                 "Save observations")
                git(writer, write_token, "switch", "-c", "analysis/results")
                git(writer, write_token, "push", "origin", "analysis/results")
                git(writer, read_token, "push", "origin", "analysis/results:main", expected=False)
                git(reader, read_token, "fetch", "origin")
                git(reader, read_token, "switch", "--track", "origin/analysis/results")
                git(reader, read_token, "pull", "--ff-only")
                self.assertEqual((reader / "results.txt").read_text(), "observations")
                git(reader, read_token, "ls-remote", f"{origin}/git/experiments/{self.experiment}.git", expected=False)
                self.api("/api/git-tokens", {"action": "revoke", "id": reader_token["tokens"][0]["id"]}, user="reader")
                git(reader, read_token, "fetch", "origin", expected=False)
            finally:
                server.shutdown()
                thread.join(timeout=5)
