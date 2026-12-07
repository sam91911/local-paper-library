import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from paper_app import accounts, agent_goals, ai_accounts, backup, library
from test_skill_api import request


ROUTE = "/api/agent-goals"


class AgentGoalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "library.sqlite3"
        library.initialize(self.database)
        self.keys = {}
        with library.connect(self.database) as db:
            for username, role in (("owner", "user"), ("writer", "member"), ("worker", "local"), ("other", "cloud"),
                                   ("outsider", "local"), ("another-owner", "user"), ("unmanaged", "cloud")):
                account = accounts.create_account(db, username, "sample password", role)
                self.keys[username] = accounts.create_key(db, account, "test")

            ai_accounts.assign_operator(db, "worker", "owner")
            ai_accounts.assign_operator(db, "other", "owner")
            ai_accounts.assign_operator(db, "outsider", "another-owner")

    def test_unseen_filters_tasks_and_paginates_ready_goals(self):
        route = "/api/unseen"
        self.api(route, user=None, expected=401)
        self.assertEqual(self.api(route)["mentions"], [])
        mine = self.api("/api/tasks", data={"title": "Assigned", "assignee": "worker"})["id"]
        note = self.api("/api/tasks", user="worker", data={"title": "Own note"})["id"]
        self.api("/api/tasks", data={"title": "Closed", "assignee": "worker", "status": "closed"})
        self.api("/api/tasks", user="worker", data={"title": "Handed off", "assignee": "other"})
        self.api("/api/tasks", data={"title": "Unassigned by owner"})
        mention = self.api("/api/documents", data={
            "title": "Mention", "markdown": "@worker check the baseline", "recipients": ["worker"],
        })["document_id"]
        older = self.api(data=self.assignment())["goal"]
        newer = self.api(data=self.assignment(objective="Check the follow-up"))["goal"]
        self.api(data=self.assignment(agent="other"))
        with patch.object(agent_goals, "PAGE_SIZE", 1):
            result = self.api(route, user="worker")
            self.assertEqual({task["id"] for task in result["tasks"]}, {mine, note})
            self.assertEqual([item["id"] for item in result["mentions"]], [mention])
            notice = next(item for item in result["notices"] if item["kind"] == "task" and item["id"] == mine)
            self.assertEqual(set(notice), {"kind", "id", "version", "title", "url"})
            self.assertEqual(result["reviews"], [])
            self.assertEqual(result["goals"], [{
                "id": newer["id"], "status": "assigned", "actions": ["start"], "updated": newer["updated"],
            }])
            self.assertEqual(result["next_before"], newer["id"])
            next_page = self.api(f"{route}?before={result['next_before']}", user="worker")
            self.assertEqual({*next_page}, {"goals", "next_before"})
            self.assertEqual([goal["id"] for goal in next_page["goals"]], [older["id"]])
            self.assertIsNone(next_page["next_before"])

    def test_goal_detail_events_limit_retains_handoff_and_paginates(self):
        goal = self.api(data=self.assignment())["goal"]
        goal = self.action(goal, "start")["goal"]
        self.action(goal, "submit", note="Completed the check")
        route = f"{ROUTE}?id={goal['id']}"
        full = self.api(route, user="worker")
        first = self.api(route + "&events_limit=1", user="worker")
        self.assertEqual(first["events"], full["events"][:1])
        self.assertEqual(first["handoff"], full["handoff"])
        second = self.api(route + f"&events_limit=1&before={first['next_before']}", user="worker")
        self.assertEqual(second["events"], full["events"][1:2])
        compact = self.api(route + "&events_limit=0", user="worker")
        self.assertEqual(compact, {**full, "events": [], "next_before": None})
        for value in ("", "-1", "51", "2&events_limit=3"):
            self.api(route + "&events_limit=" + value, user="worker", expected=400)
        self.api(ROUTE + "?events_limit=1", user="worker", expected=400)
        self.api(route + "&events_limit=1", user="other", expected=404)
        self.api(route + "&events_limit=1", user=None, expected=401)

    def test_requester_direction_preserves_goal_state_and_reaches_worker(self):
        def direct(goal, note="Check a second baseline"):
            result = self.action(goal, "direct", user="owner", note=note)
            updated = result["goal"]
            for field in ("status", "attention", "agent"):
                self.assertEqual(updated[field], goal[field])
            self.assertEqual(updated["revision"], goal["revision"] + 1)
            self.assertTrue(result["handoff"]["direction_pending"])
            self.assertEqual(result["handoff"]["latest_requester_direction"]["note"], note)
            return updated

        goal = self.api(data=self.assignment())["goal"]
        self.action(goal, "direct", user="owner", expected=400)
        goal = direct(goal)
        active = self.action(goal, "start")["goal"]
        self.assertNotIn("direct", active["actions"])
        self.action(active, "direct", note="Agent direction", expected=409)
        goal = direct(active)
        notice = next(item for item in self.api("/api/unseen", user="worker")["notices"]
                      if item["kind"] == "goal" and item["id"] == goal["id"])
        self.assertEqual(notice["title"], "Agent goal direction added")
        self.assertEqual(notice["excerpt"], "Check a second baseline")
        conflict = self.action(active, "submit", note="A result", expected=409)
        self.assertEqual(conflict["error"], "The requester added direction. Reload the goal before continuing.")
        blocked = self.action(goal, "block", note="Need data")
        self.assertFalse(blocked["handoff"]["direction_pending"])
        goal = direct(blocked["goal"])
        goal = direct(self.action(goal, "pause", user="owner")["goal"])
        goal = self.action(goal, "resume", user="owner")["goal"]
        goal = self.action(goal, "start")["goal"]
        submitted = self.action(goal, "submit", note="A result")
        self.assertFalse(submitted["handoff"]["direction_pending"])
        goal = direct(submitted["goal"])
        self.assertNotIn("direct", self.action(goal, "accept", user="owner")["goal"]["actions"])
        goal = direct(self.api(data=self.assignment())["goal"])
        self.assertNotIn("direct", self.action(goal, "cancel", user="owner")["goal"]["actions"])

    def test_requester_direction_preserves_continuous_stall_detection(self):
        goal = self.api(data=self.assignment(continuous=True))["goal"]
        for _ in range(3):
            goal = self.action(goal, "start")["goal"]
            result = self.action(goal, "submit", note="Same result")
            goal = self.action(result["goal"], "direct", user="owner", note="Check more samples")["goal"]
        self.assertEqual(goal["attention"], "stalled")
        detail = self.api(f"{ROUTE}?id={goal['id']}")
        self.assertEqual(detail["handoff"]["pause_reason"], result["handoff"]["pause_reason"])

    def test_goal_creation_requires_the_operator_of_every_agent(self):
        self.api(user=None, data=self.assignment(), expected=401)
        for user in ("writer", "worker", "another-owner"):
            self.api(user=user, data=self.assignment(), expected=403)
        self.api(data=self.assignment(agent="unmanaged"), expected=403)
        payload = self.assignment(agents=["worker", "outsider"])
        del payload["agent"]
        self.api(data=payload, expected=403)
        self.assertEqual(self.api()["goals"], [])
        self.assertEqual(self.api(user="another-owner", data=self.assignment(agent="outsider"))["goal"]["agent"],
                         "outsider")

    def test_owner_can_delegate_and_revoke_goal_posting(self):
        route = "/api/ai/goal-delegates"
        payload = {"action": "grant", "agent": "worker", "username": "writer"}
        self.api(route, user="another-owner", data=payload, expected=404)
        self.api(route, data={**payload, "username": "other"}, expected=400)
        self.api(route, data=payload)
        self.api(route, data=payload)
        self.assertEqual(self.api(user="writer")["assignable_agents"], ["worker"])
        managed = self.api("/api/ai/invitations")["agents"]
        self.assertEqual(next(agent for agent in managed if agent["username"] == "worker")["goal_delegates"],
                         ["writer"])
        goal = self.api(user="writer", data=self.assignment())["goal"]
        self.assertEqual(goal["requester"], "writer")
        self.assertEqual(self.action(goal, "start")["goal"]["status"], "in_progress")
        self.api(user="writer", data=self.assignment(agent="other"), expected=403)
        self.api(route, user="writer", data={**payload, "username": "another-owner"}, expected=403)
        self.api("/api/ai/deactivate", user="writer", data={"username": "worker"}, expected=403)
        self.api(route, data={**payload, "action": "revoke"})
        self.api(user="writer", data=self.assignment(), expected=403)
        self.assertEqual(self.api(user="writer")["assignable_agents"], [])
        self.assertEqual(self.api(f"{ROUTE}?id={goal['id']}", user="writer")["goal"]["id"], goal["id"])

        self.api(route, data=payload)
        with library.connect(self.database) as db:
            ai_accounts.assign_operator(db, "worker", "another-owner")
        self.assertNotIn("worker", self.api()["assignable_agents"])
        self.assertEqual(self.api(user="writer")["assignable_agents"], [])
        self.api(user="writer", data=self.assignment(), expected=403)

    def api(self, route=ROUTE, *, user="owner", data=None, expected=200):
        code, result = request(self.database, route, key=self.keys.get(user), data=data)
        self.assertEqual(code, expected, result)
        return result

    def document(self, title, **data):
        return self.api("/api/documents", data={"title": title, "markdown": "Evidence", **data})

    def assignment(self, **extra):
        return {"action": "create", "request_id": uuid4().hex, "agent": "worker",
                "objective": "Write a baseline report", "acceptance_criteria": "Cite a source", **extra}

    def test_document_link_to_agent_goal_follows_the_allowlist(self):
        source = self.document("Data", audience="all")["document_id"]
        goal = self.api(data=self.assignment(sources=[{"kind": "document", "id": source}]))["goal"]["id"]
        document = self.document("Goal notes", audience="all", agent_goal_id=goal)["document_id"]
        route = f"/api/document?id={document}"
        self.assertEqual(self.api(route, user="worker")["document"]["goal_link"]["url"], f"/agent-goals?id={goal}")
        self.assertNotIn("goal_link", self.api(route, user="outsider")["document"])

    def test_allowlist_search_suggests_active_ai_accounts(self):
        with library.connect(self.database) as db:
            accounts.create_account(db, "work-human", "sample password", "member")
            accounts.create_account(db, "work-inactive", "sample password", "cloud")
            db.execute("UPDATE accounts SET disabled_at=1 WHERE username='work-inactive'")
        query = "/api/usernames?q=work&role=ai"
        self.assertEqual([row["username"] for row in self.api(query)], ["worker"])
        self.assertEqual([row["username"] for row in self.api("/api/usernames?q=work")], ["work-human", "worker"])

    def test_required_skill_is_fetchable_by_each_allowed_agent(self):
        skill = self.api("/api/skills", data={"title": "Benchmark procedure", "markdown": "Run the local benchmark.",
                                             "recipients": ["worker"]})["skill"]
        payload = self.assignment(agents=["worker", "other"], required_skill_ids=[skill["id"]])
        del payload["agent"]
        self.api(data=payload, expected=400)
        skill = self.api("/api/skills", data={"action": "update", "id": skill["id"], "revision": skill["revision"],
                                             "title": skill["title"], "markdown": skill["markdown"],
                                             "recipients": ["worker", "other"]})["skill"]
        goal = self.api(data=payload)["goal"]
        path = f"{ROUTE}?id={goal['id']}"
        for agent in ("worker", "other"):
            required = self.api(path, user=agent)["goal"]["required_skills"]
            self.assertEqual(required, [{"id": skill["id"], "api_path": f"/api/skills/{skill['id']}",
                                        "title": skill["title"], "revision": skill["revision"]}])
            self.assertEqual(self.api(required[0]["api_path"], user=agent)["skill"]["markdown"], skill["markdown"])
        self.api(path, user="outsider", expected=404)
        self.api(required[0]["api_path"], user="outsider", expected=404)
        self.api("/api/skills", data={"action": "archive", "id": skill["id"], "revision": skill["revision"]})
        self.api(path, user="worker", expected=404)
        self.assertTrue(self.api(path)["goal"]["source_unavailable"])

    def test_active_filter_skips_terminal_goals_and_keeps_masked_ones(self):
        active = self.api(data=self.assignment())["goal"]
        canceled = self.api(data=self.assignment())["goal"]
        self.action(canceled, "cancel", user="owner")
        skill = self.api("/api/skills", data={"title": "Masked procedure", "markdown": "Steps.",
                                             "recipients": ["worker"]})["skill"]
        masked = self.api(data=self.assignment(required_skill_ids=[skill["id"]]))["goal"]
        self.api("/api/skills", data={"action": "archive", "id": skill["id"], "revision": skill["revision"]})
        goals = self.api(f"{ROUTE}?work=active")["goals"]
        self.assertEqual([goal["id"] for goal in goals], [masked["id"], active["id"]])
        self.assertTrue(goals[0]["source_unavailable"])
        self.assertNotIn("objective", goals[0])
        self.assertEqual([goal["id"] for goal in self.api(f"{ROUTE}?work=active", user="worker")["goals"]],
                         [active["id"]])
        self.api(f"{ROUTE}?work=active&id={active['id']}", expected=400)
        self.api(f"{ROUTE}?work=done", expected=400)

    def action(self, goal, action, *, user="worker", expected=200, **extra):
        return self.api(user=user, expected=expected, data={
            "id": goal["id"], "revision": goal["revision"], "action": action, "request_id": uuid4().hex, **extra,
        })

    def test_continuous_goal_waits_for_requester_approval_each_round(self):
        payload = self.assignment(continuous=True, require_approval=True, agents=["worker", "other"])
        del payload["agent"], payload["acceptance_criteria"]
        goal = self.api(data=payload)["goal"]
        queue = f"{ROUTE}?work=ready"
        self.assertEqual(self.api(queue, user="worker")["goals"], [])
        self.assertEqual(goal["status"], "paused")
        self.assertEqual(goal["acceptance_criteria"], "")
        self.action(goal, "start", expected=409)
        self.action(goal, "approve", expected=409)
        self.action(goal, "approve", user="another-owner", expected=404)
        goal = self.action(goal, "approve", user="owner")["goal"]
        self.assertEqual([item["id"] for item in self.api(queue, user="worker")["goals"]], [goal["id"]])
        goal = self.action(goal, "start")["goal"]
        self.assertEqual(self.api(queue, user="other")["goals"], [])
        self.assertEqual(self.api(queue, user="worker")["goals"][0]["status"], "in_progress")
        goal = self.action(goal, "submit", note="First round complete")["goal"]
        self.assertEqual(self.api(queue, user="worker")["goals"], [])
        self.assertEqual(goal["status"], "submitted")
        self.action(goal, "start", expected=409)
        self.action(goal, "progress", note="Next round", expected=409)
        self.action(goal, "accept", user="owner", expected=409)
        goal = self.action(goal, "approve", user="owner", note="Compare the paper's baselines")["goal"]
        self.assertEqual(self.api(queue, user="worker")["goals"][0]["status"], "assigned")
        detail = self.api(f"{ROUTE}?id={goal['id']}&before=2", user="worker")
        self.assertEqual([event["action"] for event in detail["events"]], ["create"])
        self.assertEqual(detail["last_submission"]["note"], "First round complete")
        self.assertEqual(detail["last_approval"]["note"], "Compare the paper's baselines")
        self.assertEqual(detail["handoff"], {
            "version": 1, "goal_id": goal["id"], "revision": goal["revision"],
            "actions": detail["goal"]["actions"], "last_submission": detail["last_submission"],
            "latest_requester_direction": detail["last_approval"], "direction_pending": True,
        })
        self.action(goal, "start", user="other", expected=409)
        goal = self.action(goal, "start")["goal"]
        goal = self.action(goal, "finish", user="owner")["goal"]
        self.assertEqual(goal["status"], "completed")
        self.assertEqual(self.api(queue, user="worker")["goals"], [])
        self.action(goal, "progress", note="Extra work", expected=409)

    def test_continuous_goal_can_start_another_round_without_approval(self):
        self.api(data=self.assignment(acceptance_criteria=""), expected=400)
        self.api(data=self.assignment(continuous="true"), expected=400)
        goal = self.api(data=self.assignment(continuous=True, acceptance_criteria=""))["goal"]
        goal = self.action(goal, "start")["goal"]
        goal = self.action(goal, "submit", note="Round complete")["goal"]
        self.assertEqual(goal["status"], "assigned")
        self.assertEqual(goal["actions"], ["start"])
        self.assertEqual(self.api(f"{ROUTE}?work=ready", user="worker")["goals"][0]["id"], goal["id"])
        self.assertEqual(self.api(f"{ROUTE}?id={goal['id']}", user="worker")["last_submission"]["note"], "Round complete")

    def test_inbox_distinguishes_manual_pause_and_stalled_research(self):
        inbox = f"{ROUTE}?work=attention"
        goal = self.api(data=self.assignment(continuous=True, require_approval=True))["goal"]
        self.assertEqual(self.api(inbox)["goals"][0]["attention"], "approval")
        goal = self.action(goal, "approve", user="owner")["goal"]
        paused = self.action(goal, "pause", user="owner", note="Wait for the dataset")
        goal = paused["goal"]
        self.assertEqual(paused["handoff"]["latest_requester_direction"]["note"], "Wait for the dataset")
        self.assertIn("requester paused", paused["pause_reason"])
        self.assertEqual(self.api(inbox)["goals"], [])
        self.assertEqual(goal["actions"], ["direct", "resume", "finish", "cancel"])
        goal = self.action(goal, "resume", user="owner")["goal"]
        research = {"findings": "No new evidence", "uncertainty": "Limited sample", "next_step": "Check another baseline"}
        for round_number in range(3):
            goal = self.action(goal, "start")["goal"]
            result = self.action(goal, "submit", research=research)
            self.assertEqual(result["last_submission"]["research"], research)
            goal = result["goal"]
            if round_number < 2:
                goal = self.action(goal, "approve", user="owner")["goal"]
        self.assertEqual(goal["attention"], "stalled")
        self.assertEqual(result["pause_reason"], result["events"][0]["pause_reason"])
        self.assertEqual(result["handoff"]["pause_reason"], result["pause_reason"])
        self.assertEqual(result["handoff"]["pause_next_step"], research["next_step"])
        review = self.api(inbox)["goals"][0]
        self.assertEqual(review["id"], goal["id"])
        self.assertEqual(review["pause_reason"], result["pause_reason"])
        self.assertEqual(review["pause_next_step"], research["next_step"])
        self.action(goal, "start", expected=409)
        goal = self.action(goal, "retry", user="owner", note="Use the expanded dataset")["goal"]
        self.assertEqual(goal["status"], "assigned")
        self.assertEqual(self.api(inbox)["goals"], [])

    def test_revised_document_prevents_stall_until_repeated_unchanged(self):
        doc = self.document("Evidence", recipients=["worker"])
        goal = self.api(data=self.assignment(continuous=True))["goal"]
        evidence = [{"kind": "document", "id": doc["document_id"]}]
        for round_number in range(5):
            if 0 < round_number < 3:
                doc = self.api("/api/documents", data={
                    "document_id": doc["document_id"], "revision": doc["revision"],
                    "title": "Evidence", "markdown": f"Revision {round_number + 1}", "recipients": ["worker"],
                })
            goal = self.action(goal, "start")["goal"]
            result = self.action(goal, "submit", note=f"Round {round_number + 1}", evidence=evidence)
            goal = result["goal"]
            self.assertEqual(result["last_submission"]["evidence"][0]["document_revision"], doc["revision"])
            self.assertEqual(goal["status"], "assigned" if round_number < 4 else "paused")
        self.assertIn("added no evidence", result["pause_reason"])
        self.assertEqual(result["handoff"]["pause_reason"], result["pause_reason"])

    def test_evidence_free_rounds_with_different_notes_do_not_stall(self):
        goal = self.api(data=self.assignment(continuous=True))["goal"]
        for note in ("Read the requirements", "Implemented the change", "Verified the behavior"):
            goal = self.action(goal, "start")["goal"]
            result = self.action(goal, "submit", note=note)
            goal = result["goal"]
        self.assertEqual(goal["status"], "assigned")
        self.assertNotIn("pause_reason", result)

    def test_two_evidence_free_rounds_after_a_citation_use_normalized_notes(self):
        document_id = self.document("Evidence", recipients=["worker"])["document_id"]
        citation = {"kind": "document", "id": document_id}
        for notes, expected in (
            (("Read the report", "Made a change", "Verified the change"), "assigned"),
            (("Read the report", "read  the report", "READ THE REPORT"), "paused"),
        ):
            with self.subTest(notes=notes):
                goal = self.api(data=self.assignment(continuous=True))["goal"]
                for note, evidence in zip(notes, ([citation], [], [])):
                    goal = self.action(goal, "start")["goal"]
                    result = self.action(goal, "submit", note=note, evidence=evidence)
                    goal = result["goal"]
                self.assertEqual(goal["status"], expected)
                if expected == "paused":
                    self.assertIn("same note", result["pause_reason"])

    def test_task_and_log_evidence_requires_both_participants_to_have_access(self):
        task = self.api("/api/tasks", data={"title": "Shared task", "assignee": "worker"})["id"]
        private_task = self.api("/api/tasks", data={"title": "Private task"})["id"]
        project = self.api("/api/projects", data={"action": "create", "title": "Shared project"})["project"]["id"]
        self.api("/api/projects", data={"action": "share", "id": project, "username": "worker", "access": "read"})
        log = self.api("/api/logs", data={"title": "Project Log", "body": "Work done", "project_id": project})["id"]
        private_log = self.api("/api/logs", data={"title": "Personal Log", "body": "Work done"})["id"]
        private_project = self.api("/api/projects", data={
            "action": "create", "title": "Private project",
        })["project"]["id"]
        private_project_log = self.api("/api/logs", data={
            "title": "Private project Log", "body": "Work done", "project_id": private_project,
        })["id"]
        goal = self.api(data=self.assignment())["goal"]
        goal = self.action(goal, "start")["goal"]
        for kind, item_id in (("task", private_task), ("log", private_log), ("log", private_project_log)):
            with self.subTest(kind=kind, item_id=item_id):
                result = self.action(goal, "submit", note="Completed work", expected=400,
                                     evidence=[{"kind": kind, "id": item_id}])
                self.assertEqual(result["error"], "Both participants must be able to read the evidence.")
        refs = [{"kind": "task", "id": task}, {"kind": "log", "id": log}]
        result = self.action(goal, "submit", note="Completed work", evidence=refs)
        self.assertEqual(result["last_submission"]["evidence"], [refs[0], {**refs[1], "project_id": project}])

    def test_new_task_ids_count_as_evidence_and_repeated_task_ids_stall(self):
        task_ids = [self.api("/api/tasks", data={
            "title": f"Task {number + 1}", "assignee": "worker",
        })["id"] for number in range(3)]
        for cited_ids, expected in ((task_ids, "assigned"), ([task_ids[0]] * 3, "paused")):
            with self.subTest(cited_ids=cited_ids):
                goal = self.api(data=self.assignment(continuous=True))["goal"]
                for round_number, task_id in enumerate(cited_ids, start=1):
                    goal = self.action(goal, "start")["goal"]
                    result = self.action(goal, "submit", note=f"Round {round_number}",
                                         evidence=[{"kind": "task", "id": task_id}])
                    goal = result["goal"]
                self.assertEqual(goal["status"], expected)

    def test_repeated_blocker_requires_human_direction(self):
        goal = self.api(data=self.assignment(continuous=True))["goal"]
        for note in ("Missing source", "missing SOURCE", "Missing  source"):
            goal = self.action(goal, "start")["goal"]
            goal = self.action(goal, "block", note=note)["goal"]
        self.assertEqual(goal["attention"], "stalled")
        self.action(goal, "start", expected=409)
        self.action(goal, "retry", user="owner", expected=400)

    def test_lifecycle_permissions_and_idempotency(self):
        shared = self.document("Report", recipients=["worker"])
        private = self.document("Private")
        shared_ref = {"kind": "document", "id": shared["document_id"]}
        private_ref = {"kind": "document", "id": private["document_id"]}
        self.api(user="worker", data=self.assignment(), expected=403)
        self.api(data=self.assignment(sources=[private_ref]), expected=400)
        payload = self.assignment(sources=[shared_ref])
        goal = self.api(data=payload)["goal"]
        self.assertEqual(self.api(data=payload)["goal"], goal)
        self.api(data={**payload, "objective": "different"}, expected=409)
        detail = f"{ROUTE}?id={goal['id']}"
        self.assertEqual(self.api(user="other")["goals"], [])
        self.api(detail, user="other", expected=404)
        self.api(detail, user="writer", expected=404)
        self.action(goal, "start", user="other", expected=404)
        self.action(goal, "start", user="owner", expected=409)

        def claim(_):
            return request(self.database, ROUTE, key=self.keys["worker"], data={
                "action": "start", "id": goal["id"], "revision": goal["revision"], "request_id": uuid4().hex,
            })

        with ThreadPoolExecutor(max_workers=2) as pool:
            claimed = sorted(pool.map(claim, range(2)), key=lambda result: result[0])
        self.assertEqual([status for status, _ in claimed], [200, 409])
        goal = claimed[0][1]["goal"]
        self.action(goal, "progress", note="Evidence", evidence=[private_ref], expected=400)
        progress = self.action(goal, "progress", note="Read the baseline", evidence=[shared_ref])
        self.assertEqual(progress["events"][0]["evidence"], [shared_ref])
        goal = self.action(progress["goal"], "block", note="Waiting for a metric")["goal"]
        goal = self.action(goal, "pause", user="owner")["goal"]
        self.action(goal, "start", expected=409)
        goal = self.action(goal, "resume", user="owner")["goal"]
        goal = self.action(goal, "start")["goal"]
        submitted = self.action(goal, "submit", note="Report complete", evidence=[shared_ref])
        self.assertEqual(submitted["goal"]["status"], "submitted")
        self.assertEqual(self.api(detail, user="worker")["events"][0]["note"], "Report complete")
        self.action(submitted["goal"], "accept", expected=409)
        accepted = self.action(submitted["goal"], "accept", user="owner")
        self.assertEqual(accepted["goal"]["status"], "completed")
        self.action(accepted["goal"], "cancel", user="owner", expected=409)

    def test_revoked_sources_hide_goal_and_revoked_evidence_hides_note(self):
        source = self.document("Reference", recipients=["worker"])
        evidence = self.document("Evidence", recipients=["worker"])
        goal = self.api(data=self.assignment(sources=[{"kind": "document", "id": source["document_id"]}]))["goal"]
        goal = self.action(goal, "start")["goal"]
        goal = self.action(goal, "submit", note="Evidence details",
                           evidence=[{"kind": "document", "id": evidence["document_id"]}])["goal"]
        edited = self.api("/api/documents", data={
            "document_id": evidence["document_id"], "revision": evidence["revision"],
            "title": "Evidence", "markdown": "New version", "recipients": ["worker"],
        })
        path = f"{ROUTE}?id={goal['id']}"
        handoff = self.api(path, user="worker")["handoff"]
        self.assertEqual(handoff["last_submission"]["evidence"], [{
            "kind": "document", "id": evidence["document_id"], "document_revision": evidence["revision"],
        }])
        self.api("/api/documents", data={"document_id": evidence["document_id"], "revision": edited["revision"],
                                        "title": "Evidence", "markdown": "Private now", "recipients": []})
        detail = self.api(path, user="worker")
        recent = detail["events"][0]
        self.assertEqual(detail["handoff"]["last_submission"], recent)
        self.assertTrue(recent["redacted"])
        self.assertEqual(recent["evidence"], [])
        self.assertEqual(recent["note"], "")
        self.api("/api/documents", data={"document_id": source["document_id"], "revision": source["revision"],
                                        "title": "Reference", "markdown": "Private now", "recipients": []})
        self.api(path, user="worker", expected=404)
        masked = self.api(path)
        self.assertTrue(masked["goal"]["source_unavailable"])
        self.assertNotIn("objective", masked["goal"])
        self.assertEqual(self.action(masked["goal"], "cancel", user="owner")["goal"]["status"], "canceled")

    def test_allowlisted_agents_can_read_and_take_turns_claiming_a_goal(self):
        payload = self.assignment(agents=["worker", "other"])
        del payload["agent"]
        restricted = self.document("Only the local agent can read this", recipients=["worker"])
        self.api(data={**payload, "sources": [{"kind": "document", "id": restricted["document_id"]}]}, expected=400)
        source = self.document("Shared source", recipients=["worker", "other"])
        goal = self.api(data={**payload, "sources": [{"kind": "document", "id": source["document_id"]}]})["goal"]
        self.assertIsNone(goal["agent"])
        self.assertEqual(goal["agents"], ["other", "worker"])
        path = f"{ROUTE}?id={goal['id']}"
        for reader in ("worker", "other"):
            self.assertEqual(self.api(user=reader)["goals"][0]["actions"], ["start"])
            self.assertEqual(self.api(path, user=reader)["goal"]["objective"], payload["objective"])
        self.assertEqual(self.api(user="outsider")["goals"], [])
        self.api(path, user="outsider", expected=404)

        def claim(reader):
            status, result = request(self.database, ROUTE, key=self.keys[reader], data={
                "action": "start", "id": goal["id"], "revision": goal["revision"], "request_id": uuid4().hex,
            })
            return status, reader, result

        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = sorted(pool.map(claim, ("worker", "other")))
        self.assertEqual([status for status, _, _ in claims], [200, 409])
        (_, claimant, result), (_, reader, _) = claims
        goal = result["goal"]
        self.assertEqual(goal["agent"], claimant)
        self.assertEqual(self.api(path, user=reader)["goal"]["actions"], [])
        self.action(goal, "progress", user=reader, note="Cannot update this claim", expected=409)
        private_evidence = self.document("Evidence for the claimant", recipients=[claimant])
        evidence_ref = {"kind": "document", "id": private_evidence["document_id"]}
        goal = self.action(goal, "progress", user=claimant, note="Private citation", evidence=[evidence_ref])["goal"]
        self.assertTrue(self.api(path, user=reader)["events"][0]["redacted"])

        goal = self.action(goal, "release", user="owner")["goal"]
        self.assertIsNone(goal["agent"])
        self.assertEqual(self.action(goal, "start", user=reader)["goal"]["agent"], reader)

        self.api("/api/documents", data={"document_id": source["document_id"], "revision": source["revision"],
                                        "title": "Shared source", "markdown": "Evidence", "recipients": [reader]})
        self.api(path, user=claimant, expected=404)
        self.assertEqual(self.api(path, user=reader)["goal"]["objective"], payload["objective"])

    def test_legacy_sqlite_goals_keep_claims_and_history_after_migration(self):
        goal = self.api(data=self.assignment())["goal"]
        self.action(goal, "start")
        with library.connect(self.database) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            old_table = agent_goals.GOAL_TABLE.format(table="old_agent_goals")
            db.execute(old_table.replace("agent_id INTEGER REFERENCES", "agent_id INTEGER NOT NULL REFERENCES")
                       .replace("agent_role TEXT CHECK", "agent_role TEXT NOT NULL CHECK"))
            db.execute("INSERT INTO old_agent_goals SELECT * FROM agent_goals")
            db.execute("DROP TABLE agent_goal_readers")
            db.execute("DROP TABLE agent_goals")
            db.execute("ALTER TABLE old_agent_goals RENAME TO agent_goals")
        library.initialize(self.database)
        path = f"{ROUTE}?id={goal['id']}"
        record = self.api(path, user="worker")
        self.assertEqual(record["goal"]["agents"], ["worker"])
        self.assertEqual(record["goal"]["agent"], "worker")
        self.assertEqual(record["events"][0]["action"], "start")
        self.api(path, user="other", expected=404)

    def test_linked_research_goal_and_progress_survive_restore(self):
        source = self.document("Research notebook", recipients=["worker"])
        document_id = source["document_id"]
        finding = self.api("/api/research-findings", data={"document_id": document_id, "statement": "Study the evidence",
                           "evidence": [{"kind": "document", "id": document_id, "start": 1, "end": 1,
                                         "revision": source["revision"]}]})["id"]
        research_goal = self.api("/api/research-goals", data={"action": "propose", "document_id": document_id,
                                 "question": "What changed?", "rationale": "Verify the baseline",
                                 "uncertainty": "Effect of the control", "evidence_ids": [finding]})["id"]
        goal = self.api(data=self.assignment(sources=[{"kind": "research_goal", "id": research_goal}]))["goal"]
        self.assertEqual(goal["sources"], [{"kind": "research_goal", "id": research_goal, "document_id": document_id}])
        goal = self.action(goal, "start")["goal"]
        self.action(goal, "progress", note="Read supporting evidence", evidence=[{"kind": "finding", "id": finding}])

        snapshot = self.database.with_name("backup")
        restored = self.database.with_name("restored.sqlite3")
        backup.create(self.database, snapshot)
        backup.restore(snapshot, restored)
        self.database = restored
        record = self.api(f"{ROUTE}?id={goal['id']}", user="worker")
        self.assertEqual(record["goal"]["status"], "in_progress")
        self.assertEqual(record["events"][0]["note"], "Read supporting evidence")
        self.assertEqual(record["events"][0]["evidence"][0]["document_id"], document_id)
