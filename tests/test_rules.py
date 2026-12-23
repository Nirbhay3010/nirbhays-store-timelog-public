from __future__ import annotations

import os
import subprocess
import unittest
from unittest import mock

from timelog import rules
from timelog.model import Work

from .helpers import HomeCase

CFG = {"idle_minutes": 15, "unattended_minutes": 30, "done_minutes": 5}


class TicketTest(unittest.TestCase):
    def test_finds_allowed_tickets_in_order(self):
        self.assertEqual(
            rules.tickets_in("lets do ui-2669 then UI-2670, again UI-2669", ("UI",)),
            ["UI-2669", "UI-2670"],
        )

    def test_ignores_lookalikes_outside_prefixes(self):
        self.assertEqual(rules.tickets_in("UTF-8, GPT-5, ISO-8601 and QA-12", ("UI", "QA")), ["QA-12"])

    def test_no_prefixes_finds_nothing(self):
        self.assertEqual(rules.tickets_in("UI-1", ()), [])

    def test_too_many_digits_is_not_a_ticket(self):
        self.assertEqual(rules.tickets_in("UI-1234567", ("UI",)), [])

    def test_choose_keeps_current_when_mentioned(self):
        self.assertEqual(rules.choose_ticket("UI-2670", ["UI-2669", "UI-2670"]), "UI-2670")

    def test_choose_takes_first_new_one(self):
        self.assertEqual(rules.choose_ticket(None, ["QA-1", "UI-2"]), "QA-1")
        self.assertEqual(rules.choose_ticket("UI-9", ["QA-1"]), "QA-1")

    def test_choose_keeps_current_when_nothing_found(self):
        self.assertEqual(rules.choose_ticket("UI-9", []), "UI-9")


class BranchTest(HomeCase):
    def test_ticket_from_branch(self):
        subprocess.run(["git", "init", "-q", "-b", "alex/ui-2670-shared", str(self.initech)], check=True)
        self.assertEqual(rules.ticket_from_branch(str(self.initech), ("UI",)), "UI-2670")

    def test_not_a_repo(self):
        self.assertIsNone(rules.ticket_from_branch(str(self.other), ("UI",)))


class RemoteTest(HomeCase):
    URLS = [
        ("git@github.com:Initech-Software/api.git", ("Initech-Software", "api")),
        ("https://github.com/Initech-Software/api", ("Initech-Software", "api")),
        ("https://github.com/Initech-Software/api.git", ("Initech-Software", "api")),
        ("https://github.com/Initech-Software/api/", ("Initech-Software", "api")),
        ("https://x-access-token:t0k@github.com/Initech-Software/api.git", ("Initech-Software", "api")),
        ("ssh://git@github.com/Initech-Software/api.git", ("Initech-Software", "api")),
        ("ssh://git@git.example.com:2222/Acme/tools.git", ("Acme", "tools")),
        ("git@gitlab.com:group/sub/web.git", ("sub", "web")),
        ("https://gitlab.com/group/sub/web", ("sub", "web")),
        ("git@github.com:api.git", None),
        ("https://github.com/", None),
    ]

    def test_parses_every_url_form(self):
        repo = self.git_repo(self.other / "repo", "https://example.com/a/b")
        for url, expected in self.URLS:
            subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin", url], check=True)
            rules.clear_git_cache()
            self.assertEqual(rules.git_remote(str(repo)), expected, url)

    def test_no_repo_or_no_origin(self):
        self.assertIsNone(rules.git_remote(str(self.other)))
        self.assertIsNone(rules.git_toplevel(str(self.other)))
        self.assertIsNone(rules.git_remote(str(self.git_repo(self.other / "bare"))))
        self.assertIsNone(rules.git_remote(str(self.other / "missing")))

    def test_toplevel_from_a_subfolder(self):
        repo = self.git_repo(self.other / "repo", "git@github.com:Acme/tools.git")
        (repo / "a" / "b").mkdir(parents=True)
        self.assertEqual(rules.git_toplevel(str(repo / "a" / "b")), os.path.realpath(repo))
        self.assertEqual(rules.git_remote(str(repo / "a" / "b")), ("Acme", "tools"))

    def test_cached_per_normalized_folder_until_cleared(self):
        repo = self.git_repo(self.other / "repo", "git@github.com:Acme/tools.git")
        self.assertEqual(rules.git_remote(str(repo)), ("Acme", "tools"))
        subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin", "git@github.com:Other/tools.git"], check=True)
        with mock.patch("timelog.rules.subprocess.run") as run:
            self.assertEqual(rules.git_remote(str(repo) + "/"), ("Acme", "tools"))
            run.assert_not_called()
        rules.clear_git_cache()
        self.assertEqual(rules.git_remote(str(repo)), ("Other", "tools"))

    def test_never_raises(self):
        for error in (OSError("no git"), subprocess.TimeoutExpired("git", 2)):
            rules.clear_git_cache()
            with mock.patch("timelog.rules.subprocess.run", side_effect=error):
                self.assertIsNone(rules.git_remote(str(self.other)))
                self.assertIsNone(rules.git_toplevel(str(self.other)))


class GitWriteFoldersTest(unittest.TestCase):
    def folders(self, command):
        return rules.git_write_folders(command, "/w/home")

    def check(self, cases):
        for command, want in cases.items():
            with self.subTest(command=command):
                self.assertEqual(self.folders(command), want)

    def test_git_writes_name_their_folder(self):
        self.check({
            "git commit -qm x": ["/w/home"],
            "git -c user.name=N commit -qm x": ["/w/home"],
            "git -C /r commit -qm 'x'": ["/r"],
            "git -C /r -c user.name=N -c user.email=e@x commit -qam x": ["/r"],
            "git -c user.name=N -C '/r two' push -u origin b": ["/r two"],
            'git -C "/r" add a.py && git -C /s push': ["/r", "/s"],
            "git -C ~/code/r merge main": [os.path.expanduser("~/code/r")],
            "git -C sub commit -m x": ["/w/home/sub"],
            "git -C /r -C sub commit -m x": ["/r/sub"],
            "cd /r && git commit -m x": ["/r"],
            "FOO=1 git -C /r push": ["/r"],
            "(git -C /r push) | tail -2": ["/r"],
            "git -C /r commit -n -m x": ["/r"],
            "# don't\ngit -C /r push": ["/r"],
            'git -C /r commit -m "$(cat <<\'EOF\'\nfix\n\nDon\'t push\nEOF\n)"': ["/r"],
            "cat <<EOF > notes.md\ngit -C /y push\nEOF\ngit -C /z push": ["/z"],
            "cat <<EOF > empty.md\nEOF\ngit -C /z push": ["/z"],
        })

    def test_reads_and_dry_runs_change_nothing(self):
        self.check({command: [] for command in (
            "git -C /r log --oneline -3",
            "git -C /r diff --stat && git -C /r status",
            "git -C /r push --dry-run",
            "git -C /r push -n",
            "git -C /r add -n .",
            "git -C /r apply --check x.patch",
            "git -C /r commit --dry-run",
        )})

    def test_git_named_in_text_changes_nothing(self):
        self.check({command: [] for command in (
            'echo "git -C /x commit"',
            "echo git -C /x commit -m y",
            'gh pr create --title t --body "steps:\ngit -C /y push"',
            "cat <<'EOF' > notes.md\ngit -C /y push\nDon't\nEOF",
            "# don't git -C /y push\nls",
            "grep -rn 'git commit' .",
            "mygit commit -m x",
        )})

    def test_a_folder_set_earlier_in_the_command_is_followed(self):
        self.check({
            'W=/r/wt\ngit -C "$W" log -1; git -C "${W}" -c user.name=N commit -qm x': ["/r/wt"],
            "export W=/r/wt; git -C $W/sub push": ["/r/wt/sub"],
            'git -C "$UNSET" commit -m x': [],
            'W="$(pwd)"; git -C "$W" commit -m x': [],
            "cd $UNSET && git commit -m x": [],
            "git -C /r commit -m 'unbalanced": [],
        })


class StopDueTest(unittest.TestCase):
    def reason(self, now, last_activity=1000, last_person=1000, agents_done=False, cfg=CFG):
        return rules.stop_due(Work(last_activity, last_person, agents_done), cfg, now)[0]

    def test_recent_is_not_idle(self):
        self.assertIsNone(self.reason(1000 + 14 * 60))

    def test_idle_after_quiet_period(self):
        self.assertEqual(self.reason(1000 + 15 * 60, last_person=900), "idle")

    def test_unattended_despite_agent_activity(self):
        self.assertEqual(self.reason(1000 + 30 * 60, last_activity=1000 + 29 * 60), "unattended")

    def test_done_minutes_after_the_agents_finish(self):
        self.assertEqual(rules.stop_due(Work(1000, 1000, True), CFG, 1000 + 4 * 60), (None, 60))
        self.assertEqual(self.reason(1000 + 5 * 60, agents_done=True), "done")

    def test_never_done_while_an_agent_works(self):
        self.assertIsNone(self.reason(1000 + 14 * 60))
        self.assertEqual(self.reason(1000 + 15 * 60), "idle")

    def test_idle_is_named_before_done(self):
        self.assertEqual(self.reason(1000 + 15 * 60, agents_done=True), "idle")

    def test_zero_turns_the_done_stop_off(self):
        self.assertIsNone(self.reason(1000 + 14 * 60, agents_done=True, cfg=dict(CFG, done_minutes=0)))


if __name__ == "__main__":
    unittest.main()
