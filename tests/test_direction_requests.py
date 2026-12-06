import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from paper_app import accounts, ai_accounts, library
from test_skill_api import request


ROUTE = "/api/direction-requests"


class DirectionRequestsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "library.sqlite3"
        library.initialize(self.database)
        self.ids = {}
        self.keys = {}
        with library.connect(self.database) as db:
            for username, role in (("owner", "user"), ("worker", "local"), ("other", "user")):
                self.ids[username] = accounts.create_account(db, username, "a sample password", role)
                self.keys[username] = accounts.create_key(db, self.ids[username], "test")
            ai_accounts.assign_operator(db, "worker", "owner")

    def api(self, route=ROUTE, data=None, *, user="owner", expected=200):
        code, body = request(self.database, route, key=self.keys.get(user), data=data)
        self.assertEqual(code, expected, body)
        return body

    def ask(self, kind, source_id, **extra):
        data = {"action": "create", "recipient": "@owner", "source_kind": kind, "source_id": source_id,
                "question": "Which run should I use?", "options": ["A", "B"]}
        return self.api(data={**data, **extra}, user="worker")["request"]

    def test_private_answer_and_revisioned_notice(self):
        task = self.api("/api/tasks", {"title": "Review results", "assignee": "worker"})["id"]
        ask = self.ask("task", task)
        self.assertEqual(self.api(ROUTE + "?status=open")["requests"], [ask | {"for_you": True}])
        self.assertEqual(self.api(ROUTE, user="other")["requests"], [])
        self.api(f"{ROUTE}?id={ask['id']}", user="other", expected=404)
        mention, = self.api("/api/inbox")["items"]
        self.assertEqual((mention["kind"], mention["type"], mention["excerpt"], mention["url"]),
                         ("direction", "mention", ask["question"], f"/?direction={ask['id']}#direction-{ask['id']}"))
        self.assertEqual(self.api("/api/unseen")["mentions"], [mention])
        self.assertEqual(self.api("/api/unseen", user="other")["mentions"], [])
        answer = {"action": "answer", "id": ask["id"], "revision": 1, "option": "B", "answer": "Use the pilot."}
        self.api(data=answer, user="other", expected=403)
        self.api(data=answer, user="worker", expected=403)
        self.api(data=answer | {"revision": 2}, expected=409)
        self.api(data=answer | {"option": "C"}, expected=400)
        saved = self.api(data=answer)["request"]
        self.assertEqual((saved["status"], saved["selected_option"], saved["answered_by"]),
                         ("answered", "B", self.ids["owner"]))
        self.api(data=answer, expected=409)
        self.api(data={"action": "withdraw", "id": ask["id"], "revision": 1}, user="worker", expected=409)
        self.assertEqual(self.api("/api/unseen")["mentions"], [])
        notice, = [item for item in self.api("/api/unseen", user="worker")["notices"]
                   if item["kind"] == "direction"]
        self.assertEqual(notice["excerpt"], "B\n\nUse the pilot.")
        marker = {key: notice[key] for key in ("kind", "id", "version")}
        self.api("/api/inbox", marker | {"seen": True}, user="worker")
        self.assertFalse(any(item["kind"] == "direction" for item in self.api("/api/unseen", user="worker")["notices"]))

    def test_withdraw_and_lost_source_access(self):
        task = self.api("/api/tasks", {"title": "Review results", "assignee": "worker"})["id"]
        ask = self.ask("task", task)
        data = {"action": "withdraw", "id": ask["id"], "revision": 1}
        self.api(data=data, expected=403)
        self.api(data=data | {"revision": 2}, user="worker", expected=409)
        self.assertEqual(self.api(data=data, user="worker")["request"]["status"], "withdrawn")
        self.api(data={"action": "answer", "id": ask["id"], "revision": 1, "answer": "Any"}, expected=409)
        ask = self.ask("task", task)
        self.api("/api/tasks", {"action": "delete", "id": task, "revision": 1})
        self.assertEqual(self.api(ROUTE, user="worker")["requests"], [])
        self.assertEqual(self.api("/api/inbox")["items"], [])
        self.api(data={"action": "answer", "id": ask["id"], "revision": 1, "answer": "Any"}, expected=403)

    def test_goal_handoff(self):
        goal_route = "/api/agent-goals"
        goal = self.api(goal_route, {"action": "create", "request_id": uuid4().hex, "agent": "worker",
                                    "objective": "Run the analysis", "acceptance_criteria": "Compare results"})["goal"]
        def transition(action, revision, *, user="worker", **fields):
            return self.api(goal_route, {"action": action, "id": goal["id"], "revision": revision,
                                         "request_id": uuid4().hex, **fields}, user=user)["goal"]

        goal = transition("start", goal["revision"])
        ask = self.ask("goal", goal["id"])
        target = f"{goal_route}?id={goal['id']}"
        self.assertEqual(self.api(target)["goal"]["attention"], "direction")
        self.api(data={"action": "answer", "id": ask["id"], "revision": 1, "answer": "Start with the small dataset."})
        detail = self.api(target, user="worker")
        answered = detail["goal"]
        self.assertEqual(answered["attention"], "")
        self.assertTrue(detail["handoff"]["direction_pending"])
        self.assertEqual(detail["handoff"]["latest_requester_direction"]["note"], "Start with the small dataset.")
        transition("submit", answered["revision"], note="Started the small run.")
        self.assertFalse(self.api(target, user="worker")["handoff"]["direction_pending"])

    def test_project_recipient_requires_write_access(self):
        project = self.api("/api/projects", {"action": "create", "title": "Demo", "description": "Example"})["project"]["id"]
        with library.connect(self.database) as db:
            db.executemany("INSERT INTO project_members(project_id,account_id,access) VALUES (?,?,?)",
                           [(project, self.ids["worker"], "write"), (project, self.ids["other"], "read")])
        issue = self.api("/api/project-issues", {"project_id": project, "title": "Question", "body": "Decide"})["id"]
        data = {"action": "create", "source_kind": "issue", "source_id": issue,
                "recipient": "other", "question": "Which phase?"}
        self.api(data=data, user="worker", expected=403)
        with library.connect(self.database) as db:
            db.execute("UPDATE project_members SET access='write' WHERE project_id=? AND account_id=?",
                       (project, self.ids["other"]))
        self.assertEqual(self.api(data=data, user="worker")["request"]["recipient"], "other")
