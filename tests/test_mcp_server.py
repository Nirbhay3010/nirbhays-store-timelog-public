"""Drives `timelog mcp` over stdio the way an MCP client does."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from timelog.trackers.fake import FakeTracker

from .helpers import BIN, PROJECTS, T0, TASKS, HomeCase


class McpTest(HomeCase):
    def setUp(self):
        super().setUp()
        env = dict(os.environ, TIMELOG_HOME=str(self.home), TIMELOG_NO_WATCHDOG="1", TIMELOG_NOW=str(T0))
        self.proc = subprocess.Popen([sys.executable, str(BIN), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, env=env, cwd=str(self.initech))
        self.addCleanup(self._close)
        self.next_id = 0

    def _close(self):
        self.proc.stdin.close()
        self.proc.wait(10)
        self.proc.stdout.close()

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self.next_id += 1
            msg["id"] = self.next_id
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        return None if notify else json.loads(self.proc.stdout.readline())

    def call(self, name, **arguments):
        return self.send("tools/call", {"name": name, "arguments": arguments})["result"]

    def test_initialize_and_list_tools(self):
        init = self.send("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", init["result"]["capabilities"])
        self.assertIn("timelog", init["result"]["instructions"])
        self.assertIsNone(self.send("notifications/initialized", notify=True))
        names = [t["name"] for t in self.send("tools/list")["result"]["tools"]]
        self.assertEqual(names, ["status", "switch", "describe", "stop", "set_logging", "projects", "tasks", "create_task", "map_folder", "today"])
        self.assertEqual(self.send("ping")["result"], {})

    def test_status_and_lists(self):
        status = json.loads(self.call("status")["content"][0]["text"])
        self.assertEqual(status["timer"], "not tracking")
        self.assertIn("Globex (id 2, needs a task)", self.call("projects")["content"][0]["text"])
        self.assertEqual(self.call("tasks", project="Initech", query="ui-2670")["content"][0]["text"], "UI-2670 Filters (id 11)")

    def test_map_folder_defaults_to_agent_folder_and_switch_is_guarded(self):
        result = self.call("map_folder", project="Globex", folder=str(self.other), ticket_prefixes=["MOB"])
        self.assertIn("Mapped", result["content"][0]["text"])
        result = self.call("switch", ticket="UI-2670")
        self.assertFalse(result["isError"])
        self.assertIn("Not switching", result["content"][0]["text"])

    def test_switch_takes_several_tickets_after_the_persons_prompt(self):
        FakeTracker(self.home / "fake_tracker.json", PROJECTS, TASKS, can_create=True)
        self.run_cli("event", "prompt", "--cwd", str(self.initech), "--text", "carry on", now=T0)
        result = self.call("switch", tickets=["UI-2670", "UI-2671"])
        self.assertFalse(result["isError"])
        self.assertIn("tracking Initech / UI-2670 + UI-2671", result["content"][0]["text"])

    def test_switch_tickets_must_be_a_list(self):
        result = self.call("switch", tickets="UI-2670")
        self.assertTrue(result["isError"])
        self.assertIn("'tickets' must be a list", result["content"][0]["text"])

    def test_switch_starts_a_timer_the_person_stopped_only_with_resume(self):
        self.run_cli("event", "prompt", "--cwd", str(self.initech), "--text", "UI-2670", now=T0)
        self.run_cli("stop", now=T0)
        self.run_cli("event", "prompt", "--cwd", str(self.initech), "--text", "start the timer again", now=T0)
        self.assertIn("the person stopped the timer", self.call("switch", ticket="UI-2670")["content"][0]["text"])
        result = self.call("switch", ticket="UI-2670", resume=True)
        self.assertIn("tracking Initech / UI-2670 Filters", result["content"][0]["text"])

    def test_tool_errors_are_results_not_crashes(self):
        result = self.call("tasks", project="Nope")
        self.assertTrue(result["isError"])
        self.assertIn("No project named 'Nope'", result["content"][0]["text"])
        result = self.call("frobnicate")
        self.assertTrue(result["isError"])
        self.assertEqual(self.call("today")["isError"], False)

    def test_unknown_protocol_version_gets_the_servers(self):
        init = self.send("initialize", {"protocolVersion": "1999-01-01"})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")

    def test_missing_and_malformed_arguments(self):
        result = self.call("create_task", ticket="UI-1")
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "timelog: missing argument 'title'")
        reply = self.send("tools/call", {"name": "status", "arguments": ["not", "an", "object"]})
        self.assertFalse(reply["result"]["isError"])
        reply = self.send("tools/call", ["junk"])
        self.assertTrue(reply["result"]["isError"])
        self.assertEqual(reply["result"]["content"][0]["text"], "timelog: Unknown tool ''")

    def test_stop_needs_the_person_present(self):
        result = self.call("stop")
        self.assertIn("Not stopping", result["content"][0]["text"])

    def test_map_folder_takes_prefixes_as_text(self):
        result = self.call("map_folder", project="Globex", folder=str(self.other), ticket_prefixes="mob")
        self.assertIn("tickets MOB", result["content"][0]["text"])

    def test_map_folder_remote_maps_the_owner_of_the_agents_repo(self):
        tool = next(t for t in self.send("tools/list")["result"]["tools"] if t["name"] == "map_folder")
        self.assertEqual(tool["inputSchema"]["properties"]["remote"]["type"], "boolean")
        result = self.call("map_folder", project="Initech", remote=True)
        self.assertTrue(result["isError"])
        self.assertIn("isn't in a git repo with an `origin` remote", result["content"][0]["text"])
        self.git_repo(self.initech, "git@github.com:Initech-Software/app.git")
        result = self.call("map_folder", project="Initech", remote=True, ticket_prefixes=["ui"])
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["content"][0]["text"],
                         "Mapped every clone and worktree of Initech-Software's repos to Initech, tickets UI.")
        status = json.loads(self.call("status")["content"][0]["text"])
        self.assertEqual(status["remotes"], [{"remote": "Initech-Software", "project": "Initech", "ticket_prefixes": ["UI"]}])
        self.assertEqual(len(status["mappings"]), 2)

    def test_map_folder_remote_must_be_a_boolean(self):
        result = self.call("map_folder", project="Initech", remote="Initech-Software")
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "timelog: 'remote' must be true or false")
        result = self.call("map_folder", project="Globex", folder=str(self.other), remote=False)
        self.assertIn(f"Mapped {self.other} to Globex", result["content"][0]["text"])

    def test_unknown_method_and_bad_json(self):
        self.assertEqual(self.send("resources/list")["error"]["code"], -32601)
        self.proc.stdin.write("{oops\n")
        self.proc.stdin.flush()
        self.assertEqual(json.loads(self.proc.stdout.readline())["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
