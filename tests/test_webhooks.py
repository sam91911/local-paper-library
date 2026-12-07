import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from paper_app import accounts, ai_accounts, library, webhooks
from test_skill_api import request


ORIGIN = "https://library.example.org"
SECRET = "https://discord.com/api/webhooks/1/private-secret?token=also-private"
ROUTE = "/api/webhooks"


class NotificationWebhookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "library.sqlite3"
        library.initialize(self.database)
        self.keys = {}
        self.ids = {}
        with library.connect(self.database) as db:
            for username, role in (("owner", "user"), ("recipient", "user"), ("worker", "cloud")):
                self.ids[username] = accounts.create_account(db, username, "a sample password", role)
                self.keys[username] = accounts.create_key(db, self.ids[username], "test")
            ai_accounts.assign_operator(db, "worker", "owner")

    def api(self, route=ROUTE, data=None, *, user="owner", expected=200):
        code, body = request(self.database, route, key=self.keys.get(user), data=data)
        self.assertEqual(code, expected, body)
        self.assertNotIn("private-secret", json.dumps(body))
        self.assertNotIn("also-private", json.dumps(body))
        return body

    def create(self, user="owner", events=("mention", "task_assigned"), url=SECRET):
        rows = self.api(data={"action": "create", "url": url, "events": list(events)}, user=user)["webhooks"]
        return rows[-1]

    def drain(self, *, now=None, ok=True):
        received = []
        def transport(url, event, target):
            received.append((url, event, target))
            return ok
        while webhooks.deliver_one(self.database, ORIGIN, now=now, transport=transport):
            pass
        return received

    def test_account_ownership_limits_masking_and_retry(self):
        hook = self.create()
        fields = {key: hook[key] for key in ("id", "revision")}
        self.assertEqual(hook["provider"], "discord")
        self.assertIn("••", hook["destination"])
        self.assertEqual(self.api(user="recipient")["webhooks"], [])
        self.api(data=fields | {"action": "test"}, user="recipient", expected=403)
        self.api(data=fields | {"action": "test"})
        self.api(data=fields | {"action": "test"}, expected=409)
        now = int(time.time()) + 1
        for failure in range(1, 6):
            self.assertEqual(self.drain(now=now, ok=False), [(SECRET, "test", ORIGIN + "/")])
            self.assertEqual(self.drain(now=now + 1, ok=False), [])
            current, = self.api()["webhooks"]
            self.assertEqual((current["failures"], current["enabled"]), (failure, failure < 5))
            now += 30 * 2 ** (failure - 1)
        self.api(data=fields | {"action": "edit", "enabled": True}, expected=409)
        enabled, = self.api(data={"action": "edit", "id": hook["id"], "revision": current["revision"],
                                  "enabled": True})["webhooks"]
        self.assertEqual((enabled["failures"], enabled["enabled"]), (0, True))
        self.create()
        self.create()
        self.api(data={"action": "create", "url": SECRET, "events": ["mention"]}, expected=409)

    def test_mentions_and_tasks_preserve_inbox_and_current_access(self):
        self.create(user="recipient")
        task = self.api("/api/tasks", {"title": "Task", "assignee": "recipient"})["id"]
        mention = self.api("/api/documents", {"title": "Note", "markdown": "@recipient, please read.",
                                            "recipients": ["recipient"]})
        hidden = self.api("/api/documents", {"title": "Hidden", "markdown": "@recipient, private."})
        self.api("/api/documents", hidden | {"title": "Hidden", "markdown": "@recipient, private edit."})
        inbox = self.api("/api/inbox", user="recipient")
        self.assertEqual(self.drain(), [(SECRET, "task_assigned", f"{ORIGIN}/tasks?task={task}"),
                                       (SECRET, "mention", f"{ORIGIN}/documents?document={mention['document_id']}")])
        self.assertEqual(self.api("/api/inbox", user="recipient"), inbox)
        later = self.api("/api/tasks", {"title": "Task transferred", "assignee": "recipient"})["id"]
        self.api("/api/tasks", {"id": later, "revision": 1, "assignee": "owner"})
        self.assertEqual(self.drain(), [])

    def test_goal_review_and_issue_events(self):
        self.create(events=("goal_submitted",))
        self.create(user="worker", events=("goal_directed", "review_requested", "issue_assigned"))
        goal = self.api("/api/agent-goals", {"action": "create", "request_id": uuid4().hex,
                        "agent": "worker", "objective": "Run pilot", "acceptance_criteria": "Record timing"})["goal"]
        def transition(action, revision, user, **fields):
            return self.api("/api/agent-goals", {"action": action, "id": goal["id"], "revision": revision,
                            "request_id": uuid4().hex, **fields}, user=user)["goal"]
        current = transition("start", goal["revision"], "worker")
        current = transition("direct", current["revision"], "owner", note="Use the pilot.")
        transition("submit", current["revision"], "worker", note="Timing recorded.")
        doc = self.api("/api/documents", {"title": "Pilot", "markdown": "Timing", "recipients": ["worker"]})
        self.api("/api/reviews", {"action": "create", "kind": "document", "target_id": doc["document_id"],
                                 "agent": "worker", "agent_role": "cloud"})
        project = self.api("/api/projects", {"action": "create", "title": "Engineering"})["project"]["id"]
        with library.connect(self.database) as db:
            db.execute("INSERT INTO project_members(project_id,account_id,access) VALUES (?,?,'write')",
                       (project, self.ids["worker"]))
        issue = self.api("/api/project-issues", {"project_id": project, "title": "Check pilot", "body": "Verify",
                                                "assignee": "worker"})["id"]
        events = [(event, link) for _, event, link in self.drain()]
        self.assertEqual(events, [
            ("goal_directed", f"{ORIGIN}/agent-goals?id={goal['id']}"),
            ("goal_submitted", f"{ORIGIN}/agent-goals?id={goal['id']}"),
            ("review_requested", f"{ORIGIN}/documents?document={doc['document_id']}"),
            ("issue_assigned", f"{ORIGIN}/project-issues?project_id={project}&id={issue}"),
        ])

    def test_direction_request_events_follow_current_state(self):
        self.create(events=("direction_requested",))
        self.create(user="worker", events=("direction_answered", "goal_directed"))
        task = self.api("/api/tasks", {"title": "Pick run", "assignee": "worker"})["id"]
        def ask(**source):
            return self.api("/api/direction-requests", {"action": "create", "recipient": "owner",
                            "question": "Which run?", "options": ["A", "B"], **source}, user="worker")["request"]
        first, withdrawn = ask(source_kind="task", source_id=task), ask(source_kind="task", source_id=task)
        self.api("/api/direction-requests", {"action": "withdraw", "id": withdrawn["id"], "revision": 1}, user="worker")
        link = f"{ORIGIN}/?direction={first['id']}#direction-{first['id']}"
        self.assertEqual([(event, url) for _, event, url in self.drain()], [("direction_requested", link)])
        self.api("/api/direction-requests", {"action": "answer", "id": first["id"], "revision": 1, "option": "B"})
        self.assertEqual([(event, url) for _, event, url in self.drain()], [("direction_answered", link)])
        goal = self.api("/api/agent-goals", {"action": "create", "request_id": uuid4().hex,
                        "agent": "worker", "objective": "Run pilot",
                        "acceptance_criteria": "Record timing"})["goal"]
        goal = self.api("/api/agent-goals", {"action": "start", "id": goal["id"], "revision": goal["revision"],
                        "request_id": uuid4().hex}, user="worker")["goal"]
        on_goal = ask(source_kind="goal", source_id=goal["id"])
        self.assertEqual([event for _, event, _ in self.drain()], ["direction_requested"])
        self.api("/api/direction-requests", {"action": "answer", "id": on_goal["id"], "revision": 1, "option": "A"})
        self.assertEqual([event for _, event, _ in self.drain()], ["goal_directed"])

    def test_endpoint_validation_and_formatting(self):
        for url in ("http://example.org/path", "https://127.0.0.1/x", "https://[::1]/x",
                    "https://user@example.org/x", "https://example.org/x#fragment"):
            self.api(data={"action": "create", "url": url, "events": ["mention"]}, expected=400)
        discord = webhooks.payload("discord", "mention", ORIGIN)
        self.assertEqual(discord["allowed_mentions"], {"parse": []})
        self.assertEqual(discord["embeds"][0]["url"], ORIGIN)
        self.assertIn(ORIGIN, webhooks.payload("slack", "test", ORIGIN)["text"])
        self.assertEqual(webhooks.payload("https", "mention", ORIGIN)["event"], "mention")

    def test_transport_rejects_private_dns_and_does_not_follow_redirects(self):
        addresses = [(2, 1, 6, "", ("8.8.8.8", 443))]
        with patch.object(webhooks.socket, "getaddrinfo", return_value=addresses + [(2, 1, 6, "", ("10.0.0.1", 443))]), \
             patch.object(webhooks.socket, "socket") as raw:
            self.assertFalse(webhooks.send(SECRET, "test", ORIGIN))
            raw.assert_not_called()
        with patch.object(webhooks.socket, "getaddrinfo", return_value=addresses), \
             patch.object(webhooks.socket, "socket") as raw, \
             patch.object(webhooks.ssl, "create_default_context") as tls, \
             patch.object(webhooks.http.client, "HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value.__enter__.return_value
            response.status = 302
            self.assertFalse(webhooks.send(SECRET, "test", ORIGIN))
            raw.return_value.__enter__.return_value.connect.assert_called_once_with(("8.8.8.8", 443))
            tls.return_value.wrap_socket.assert_called_once()
            args, kwargs = connection.return_value.request.call_args
            self.assertEqual(args, ("POST", "/api/webhooks/1/private-secret?token=also-private"))
            self.assertEqual(json.loads(kwargs["body"])["embeds"][0]["url"], ORIGIN)
            connection.return_value.request.assert_called_once()
