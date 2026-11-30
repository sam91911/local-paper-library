import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from paper_app import accounts, activity, library
from test_skill_api import request


class ActivityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "library.sqlite3"
        library.initialize(self.database)
        self.cookies = {}
        with library.connect(self.database) as db:
            for name in ("owner", "writer", "reader", "outsider"):
                user = accounts.create_account(db, name, "testing password", "user")
                self.cookies[name] = accounts.start_session(db, user, None)
        self.project = self.api("/api/projects", {"action": "create", "title": "Research"})["project"]["id"]
        for name, access in (("writer", "write"), ("reader", "read")):
            self.api("/api/projects", {"action": "share", "id": self.project, "username": name, "access": access})

    def api(self, path, data=None, *, user="owner", expected=200, **params):
        if params:
            path += "?" + urlencode(params)
        code, result = request(self.database, path, cookie=self.cookies[user], data=data)
        self.assertEqual(code, expected, result)
        return result

    def test_personal_and_project_logs_branch_and_paginate_without_leaking_text(self):
        create = {"title": "Bench session", "body": "  Preserve spacing\n"}
        personal = self.api("/api/logs", create)["id"]
        self.api("/api/logs", user="writer", id=personal, expected=404)
        shared = self.api("/api/logs", {**create, "project_id": self.project})["id"]
        self.api("/api/logs", {**create, "project_id": self.project, "parent_id": personal}, expected=403)
        self.api("/api/logs", {**create, "parent_id": shared}, expected=403)
        self.api("/api/logs", {**create, "project_id": self.project}, user="reader", expected=403)
        self.api("/api/logs", user="outsider", project_id=self.project, expected=404)
        children = [
            self.api("/api/logs", {**create, "project_id": self.project, "parent_id": shared}, user="writer")["id"]
            for _ in range(activity.PAGE_SIZE + 1)
        ]
        root = self.api("/api/logs", user="reader", project_id=self.project, id=shared)
        self.assertFalse(root["can_write"])
        self.assertEqual(root["log"]["body"], create["body"])
        self.assertIsNone(root["log"]["parent_id"])
        self.assertEqual([entry["id"] for entry in root["logs"]], list(reversed(children[1:])))
        self.assertTrue(all("body" not in entry and entry["root_id"] == shared for entry in root["logs"]))
        tail = self.api("/api/logs", project_id=self.project, id=shared, before=root["next_before"])
        self.assertEqual([entry["id"] for entry in tail["logs"]], children[:1])
        last = self.api("/api/logs", {**create, "project_id": self.project, "parent_id": children[0]})["id"]
        detail = self.api("/api/logs", project_id=self.project, id=last)["log"]
        self.assertEqual((detail["parent_id"], detail["root_id"]), (children[0], shared))
        self.assertEqual([item["id"] for item in self.api("/api/logs")["logs"]], [personal])
        self.assertEqual(self.api("/api/documents")["documents"], [])

    def test_issues_use_project_access_and_stay_out_of_tasks(self):
        create = {"project_id": self.project, "title": "Verify results", "body": "Check the reproduction.", "assignee": "writer"}
        self.api("/api/project-issues", create, user="reader", expected=403)
        self.api("/api/project-issues", {**create, "assignee": "outsider"}, expected=400)
        issue = self.api("/api/project-issues", create)["id"]
        other = self.api("/api/projects", {"action": "create", "title": "Other"})["project"]["id"]
        self.api("/api/project-issues", project_id=self.project, user="outsider", expected=404)
        self.api("/api/project-issues", project_id=other, id=issue, expected=404)
        detail = self.api("/api/project-issues", project_id=self.project, id=issue, user="reader")
        self.assertEqual(detail["issue"]["assignee"], "writer")
        self.assertFalse(detail["can_write"])
        comment = {"project_id": self.project, "id": issue, "action": "comment", "body": "Verified."}
        self.api("/api/project-issues", comment, user="writer")
        self.api("/api/project-issues", comment, user="reader", expected=403)
        edit = {"project_id": self.project, "id": issue, "action": "edit", "status": "closed", "revision": 1}
        self.api("/api/project-issues", edit, user="writer")
        self.api("/api/project-issues", edit, user="writer", expected=409)
        self.assertEqual(self.api("/api/project-issues", project_id=self.project, status="open")["issues"], [])
        self.assertEqual(self.api("/api/project-issues", project_id=self.project, status="closed")["issues"][0]["id"], issue)
        self.assertEqual(self.api("/api/project-issues", project_id=self.project, id=issue)["comments"][0]["body"], "Verified.")
        self.assertEqual(self.api("/api/tasks")["tasks"], [])
        self.assertEqual(self.api("/api/tasks", user="writer")["tasks"], [])

    def test_task_search_respects_scope_and_owner_controls_tags(self):
        task = self.api("/api/tasks", {"title": "Verify 100% of results", "assignee": "writer",
                                       "tags": [" Measurement ", "MEASUREMENT", "Next run"]})["id"]
        self.api("/api/tasks", {"title": "Verify 100x of results", "tags": ["Measurement"]})
        found = self.api("/api/tasks", q="100%", tag="measurement", user="writer")["tasks"]
        self.assertEqual([(entry["id"], entry["tags"]) for entry in found], [(task, ["Measurement", "Next run"])])
        self.assertEqual(self.api("/api/tasks", tag="measurement", user="outsider")["tasks"], [])
        self.api("/api/tasks", {"id": task, "revision": 1, "status": "in_progress", "tags": []}, user="writer")
        self.assertEqual(self.api("/api/tasks", q=f"#{task}")["tasks"][0]["tags"], ["Measurement", "Next run"])
        self.api("/api/tasks", {"id": task, "revision": 2, "tags": ["a,b"]}, expected=400)
        self.api("/api/tasks", {"id": task, "revision": 2, "tags": []})
        self.assertEqual(self.api("/api/tasks", q="100%", tag="measurement")["tasks"], [])
