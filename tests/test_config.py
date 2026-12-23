from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from timelog import config

from .helpers import HomeCase


class ConfigTest(HomeCase):
    def test_home_honours_env(self):
        with mock.patch.dict(os.environ, {"TIMELOG_HOME": str(self.home)}):
            self.assertEqual(config.home(), self.home)

    def test_missing_config_gives_defaults(self):
        (self.home / "config.json").unlink()
        cfg = config.load(self.home)
        self.assertEqual(cfg["tracker"], "hubstaff")
        self.assertEqual((cfg["idle_minutes"], cfg["unattended_minutes"], cfg["done_minutes"]), (15, 30, 5))
        self.assertEqual(cfg["mappings"], [])
        self.assertEqual(cfg["remotes"], [])

    def test_find_mapping_deepest_folder_wins(self):
        api = self.initech / "api"
        (api / "src").mkdir(parents=True)
        cfg = config.load(self.home)
        config.upsert_mapping(cfg, {"folder": str(api), "project": "Initech API"})
        self.assertEqual(config.find_mapping(cfg, str(api / "src")).project, "Initech API")
        self.assertEqual(config.find_mapping(cfg, str(self.initech)).project, "Initech")

    def test_find_mapping_needs_whole_path_components(self):
        sibling = self.work / "Initech2"
        sibling.mkdir()
        cfg = config.load(self.home)
        self.assertIsNone(config.find_mapping(cfg, str(sibling)))
        self.assertIsNone(config.find_mapping(cfg, str(self.other)))

    def test_tilde_expanded_and_prefixes_uppercased(self):
        cfg = {"mappings": [{"folder": "~/somewhere", "project": "P", "ticket_prefixes": ["ui"]}]}
        m = config.mappings(cfg)[0]
        self.assertEqual(m.folder, os.path.realpath(str(Path.home() / "somewhere")))
        self.assertEqual(m.ticket_prefixes, ("UI",))

    def test_upsert_replaces_same_folder_and_saves(self):
        cfg = config.load(self.home)
        config.upsert_mapping(cfg, {"folder": str(self.initech) + "/", "project": "Renamed"})
        config.save(self.home, cfg)
        again = config.load(self.home)
        self.assertEqual([m["project"] for m in again["mappings"]], ["Globex", "Renamed"])


class RemoteRulesTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.api = self.git_repo(self.other / "api", "git@github.com:Initech-Software/api.git")
        self.web = self.git_repo(self.other / "web", "https://github.com/initech-software/web")

    def cfg(self, *remotes) -> dict:
        return dict(config.load(self.home), remotes=list(remotes))

    def test_owner_rule_maps_every_repo_of_the_owner_at_its_top_level(self):
        cfg = self.cfg({"remote": "INITECH-software", "project": "Initech", "ticket_prefixes": ["ui"]})
        (self.api / "src" / "deep").mkdir(parents=True)
        for folder, repo in ((self.api / "src" / "deep", self.api), (self.api, self.api), (self.web, self.web)):
            m = config.find_mapping(cfg, str(folder))
            self.assertEqual((m.folder, m.project, m.ticket_prefixes), (config.normalize(str(repo)), "Initech", ("UI",)))

    def test_owner_repo_beats_owner_in_any_order(self):
        owner = {"remote": "Initech-Software", "project": "Initech"}
        repo = {"remote": "initech-software/API", "project": "Globex", "default_task": "General"}
        for cfg in (self.cfg(owner, repo), self.cfg(repo, owner)):
            self.assertEqual(config.find_mapping(cfg, str(self.api)).project, "Globex")
            self.assertEqual(config.find_mapping(cfg, str(self.api)).default_task, "General")
            self.assertEqual(config.find_mapping(cfg, str(self.web)).project, "Initech")

    def test_folder_mapping_beats_a_remote_rule(self):
        inside = self.git_repo(self.initech / "deep" / "app", "git@github.com:Initech-Software/app.git")
        cfg = self.cfg({"remote": "Initech-Software/app", "project": "Globex"})
        m = config.find_mapping(cfg, str(inside))
        self.assertEqual((m.folder, m.project), (config.normalize(str(self.initech)), "Initech"))

    def test_other_owners_and_repos_without_origin_stay_unmapped(self):
        cfg = self.cfg({"remote": "Someone-Else", "project": "Initech"}, {"remote": "Initech-Software/web2", "project": "Initech"})
        self.assertIsNone(config.find_mapping(cfg, str(self.api)))
        cfg = self.cfg({"remote": "Initech-Software", "project": "Initech"})
        self.assertIsNone(config.find_mapping(cfg, str(self.git_repo(self.other / "local"))))
        self.assertIsNone(config.find_mapping(cfg, str(self.other)))

    def test_no_git_call_without_remote_rules(self):
        with mock.patch("timelog.rules.subprocess.run") as run:
            self.assertIsNone(config.find_mapping(config.load(self.home), str(self.api)))
            self.assertIsNone(config.find_mapping({"mappings": []}, str(self.api)))
            self.assertEqual(config.find_mapping(self.cfg({"remote": "Initech-Software", "project": "x"}),
                                                 str(self.initech)).project, "Initech")
        run.assert_not_called()

    def test_upsert_remote_keeps_one_entry_per_remote(self):
        cfg = config.load(self.home)
        config.upsert_remote(cfg, {"remote": "Initech-Software", "project": "Initech"})
        config.upsert_remote(cfg, {"remote": "Initech-Software/api", "project": "Initech"})
        config.upsert_remote(cfg, {"remote": "initech-software", "project": "Globex"})
        config.save(self.home, cfg)
        self.assertEqual([(r["remote"], r["project"]) for r in config.load(self.home)["remotes"]],
                         [("Initech-Software/api", "Initech"), ("initech-software", "Globex")])


if __name__ == "__main__":
    unittest.main()
