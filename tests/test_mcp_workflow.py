import io
import json
import unittest
from unittest.mock import Mock

from paper_client.mcp_server import serve


class McpWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.request.return_value = b'{"ok":true}'
        self.client.get_json.return_value = {"goals": [], "tasks": [], "next_inbox_offset": None}

    def rpc(self, *requests, **flags):
        input_stream = io.StringIO("\n".join(json.dumps({"jsonrpc": "2.0", "id": index, **request})
                                              for index, request in enumerate(requests)))
        output = io.StringIO()
        serve(self.client, input_stream, output, **flags)
        return [json.loads(line)["result"] for line in output.getvalue().splitlines()]

    def tool(self, name, **arguments):
        return {"method": "tools/call", "params": {"name": name, "arguments": arguments}}

    def test_check_in_registers_presence_once_and_passes_pagination(self):
        replies = self.rpc(self.tool("get_skill", id="default"), self.tool("check_in"),
                           self.tool("check_in", inbox_offset=20), self.tool("check_in", presence_registered=True))
        self.client.request.assert_called_once_with("/api/ai/heartbeat", {})
        self.assertEqual([c.args[0] for c in self.client.get_json.call_args_list],
                         ["/api/skills/default", "/api/unseen", "/api/unseen?inbox_offset=20", "/api/unseen"])
        self.assertEqual(json.loads(replies[1]["content"][0]["text"]), self.client.get_json.return_value)

    def test_writes_are_hidden_and_rejected_without_opt_in(self):
        listed, rejected = self.rpc({"method": "tools/list"}, self.tool("mark_seen", kind="task", id=8, version="1"))
        names = {tool["name"] for tool in listed["tools"]}
        self.assertIn("task_read", names)
        self.assertNotIn("mark_seen", names)
        self.assertTrue(rejected["isError"])
        self.client.request.assert_not_called()

    def test_write_tools_send_typed_arguments_and_fresh_request_ids(self):
        goal = self.tool("goal_action", id=9, revision=4, action="submit", note="Ready",
                         evidence=[{"kind": "log", "id": 3}])
        listed, *results = self.rpc({"method": "tools/list"}, self.tool("mark_seen", kind="task", id=8, version="1"),
                                    goal, goal, self.tool("project_issue_upsert", project_id=2, title="New issue"),
                                    self.tool("project_issue_upsert", project_id=2, id=5, revision=3, status="closed"),
                                    allow_writes=True)
        self.assertTrue(all(not result.get("isError") for result in results))
        self.assertIn("physical_proposal_upsert", {tool["name"] for tool in listed["tools"]})
        self.assertNotIn("post_comment", {tool["name"] for tool in listed["tools"]})
        calls = [call.args for call in self.client.request.call_args_list]
        self.assertEqual(calls[0], ("/api/inbox", {"kind": "task", "id": 8, "version": "1", "seen": True}))
        first, second = (args["request_id"] for _, args in calls[1:3])
        self.assertRegex(first, r"^[a-f0-9]{32}$")
        self.assertNotEqual(first, second)
        self.assertEqual(calls[1][1]["evidence"], [{"kind": "log", "id": 3}])
        self.assertEqual(calls[3][1]["action"], "create")
        self.assertEqual(calls[4][1]["action"], "edit")

    def test_invalid_reference_and_route_arguments_do_not_reach_the_library(self):
        replies = self.rpc(self.tool("goal_action", id=9, revision=4, action="submit",
                                     evidence=[{"kind": "log", "id": True}]),
                           self.tool("get_skill", id="../tasks"),
                           self.tool("task_read", id=1, extra="no"), allow_writes=True)
        self.assertTrue(all(result["isError"] for result in replies))
        self.client.request.assert_not_called()
        self.client.get_json.assert_not_called()
