"""The plugin's manifest, hooks, MCP server and skill load and point at real files."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


def load(path: Path) -> dict:
    return json.loads(path.read_text())


class PluginFilesTest(unittest.TestCase):
    def test_manifest(self):
        manifest = load(PLUGIN / ".claude-plugin" / "plugin.json")
        self.assertEqual(manifest["name"], "timelog")
        # No version: installs then follow commits, so every push reaches `claude plugin update`.
        self.assertNotIn("version", manifest)

    def test_every_hook_runs_the_bundled_entry_script(self):
        hooks = load(PLUGIN / "hooks" / "hooks.json")["hooks"]
        self.assertEqual(sorted(hooks), ["PostToolUse", "PreToolUse", "SessionEnd", "SessionStart", "Stop", "UserPromptSubmit"])
        for event, groups in hooks.items():
            for group in groups:
                for hook in group["hooks"]:
                    m = re.fullmatch(r'python3 "\$\{CLAUDE_PLUGIN_ROOT\}/(scripts/timelog)" hook claude-code', hook["command"])
                    self.assertIsNotNone(m, hook["command"])
                    self.assertTrue((PLUGIN / m.group(1)).is_file())
                    # Stop waits: it may hand the agent a due Linear comment before the turn ends.
                    background = event in ("PostToolUse", "SessionStart")
                    self.assertEqual(hook.get("async", False), background, event)
                    # A blocking hook needs room for status + start on a slow app (5 s each) plus the state lock (8 s).
                    self.assertGreaterEqual(hook["timeout"], 10 if background or event in ("Stop", "PreToolUse") else 30, event)

    def test_only_set_logging_says_which_session_calls_it(self):
        groups = load(PLUGIN / "hooks" / "hooks.json")["hooks"]["PreToolUse"]
        self.assertEqual([g["matcher"] for g in groups], ["mcp__plugin_timelog_timelog__set_logging"])

    def test_mcp_server_entry(self):
        server = load(PLUGIN / ".mcp.json")["mcpServers"]["timelog"]
        self.assertEqual(server["args"], ["${CLAUDE_PLUGIN_ROOT}/scripts/timelog", "mcp"])

    def test_skill_has_frontmatter(self):
        head = (PLUGIN / "skills" / "setup" / "SKILL.md").read_text().split("---")[1]
        self.assertRegex(head, r"\nname: [a-z-]+\n")
        self.assertIn("description:", head)


if __name__ == "__main__":
    unittest.main()
