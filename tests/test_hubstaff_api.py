from __future__ import annotations

import io
import json
import os
import stat
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from timelog import vault
from timelog.trackers import TrackerError
from timelog.trackers.hubstaff_api import HubstaffApi

from .helpers import HomeCase

SECRET_PAT = "pat-refresh-SECRET-1"


def _reply(req, status, body):
    if status >= 400:
        raise urllib.error.HTTPError(req.full_url, status, "err", {}, io.BytesIO(json.dumps(body).encode()))
    return io.BytesIO(json.dumps(body).encode())


class FakeHttp:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        return _reply(req, *self.responses.pop(0))


class RouteHttp:
    """Answers by method and URL; a route with several answers gives them in turn and repeats the last."""

    def __init__(self, routes):
        self.routes = {k: list(v) if isinstance(v, list) else [v] for k, v in routes.items()}
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        answers = self.routes[(req.get_method(), req.full_url)]
        return _reply(req, *(answers.pop(0) if len(answers) > 1 else answers[0]))

    def calls(self, method, url):
        return [r for r in self.requests if (r.get_method(), r.full_url) == (method, url)]


V2 = "https://api.hubstaff.com/v2"
TASKS = "https://tasks.hubstaff.com/api/v1"
LINKED = (400, {"code": "invalid_params", "error_code": 12004,
                "error": "Can not create a task for a project with a task integration",
                "error_description": "Project is linked to Hubstaff Tasks (linked), create the task in Hubstaff Tasks "
                                     "via the Hubstaff Tasks API: POST /v1/lists/{list_id}/tasks"})


LINKED_PAGE = (200, {"tasks": [{"id": 9, "remote_id": 900, "integration_id": 1, "summary": "Old task"}],
                     "pagination": {}})


def linked_project(polls):
    """Routes for project 42, linked to Hubstaff Tasks; its task list answers the link lookup, then `polls`."""
    return {
        ("GET", f"{V2}/users/me"): (200, {"user": {"id": 77, "email": "Me@Example.com"}}),
        ("POST", f"{V2}/projects/42/tasks"): LINKED,
        ("GET", f"{TASKS}/tasks/900"): (200, {"task": {"id": 900, "subject": "Old task", "list": {"id": 30, "project_id": 300}}}),
        ("GET", f"{TASKS}/projects/300"): (200, {"project": {"id": 300, "organization_id": 70}}),
        ("GET", f"{TASKS}/projects/300/lists"): (200, {"lists": [
            {"id": 30, "name": "To Do", "type": "normal"},
            {"id": 31, "name": "In progress", "type": "normal"},
            {"id": 32, "name": "Completed", "type": "done"},
        ]}),
        ("GET", f"{TASKS}/organizations/70/members?page_limit=100"): (200, {
            "members": [{"id": 5, "email": "other@example.com"}, {"id": 6, "email": "me@example.com"}], "pagination": {}}),
        ("POST", f"{TASKS}/lists/31/tasks"): (201, {"task": {"id": 901, "subject": "UI-1 + UI-2"}}),
        ("GET", f"{V2}/projects/42/tasks?page_limit=100"): [LINKED_PAGE] + polls,
    }


def token_resp(access="acc-1", refresh="pat-refresh-2"):
    return 200, {"access_token": access, "refresh_token": refresh, "expires_in": 86400, "token_type": "bearer"}


class HubstaffApiTest(HomeCase):
    def api(self, http, now=1000.0):
        return HubstaffApi(self.home, now=lambda: now, opener=http, sleep=lambda seconds: None)

    def test_refresh_token_exchanged_and_rotated(self):
        http = FakeHttp(token_resp())
        api = self.api(http)
        api.set_token(SECRET_PAT)
        self.assertEqual(api.access_token(), "acc-1")
        req = http.requests[0]
        self.assertEqual(req.full_url, "https://account.hubstaff.com/access_tokens")
        form = urllib.parse.parse_qs(req.data.decode())
        self.assertEqual(form, {"grant_type": ["refresh_token"], "refresh_token": [SECRET_PAT]})
        self.assertEqual(vault.load(self.home, "hubstaff")["refresh_token"], "pat-refresh-2")

    def test_every_request_names_timelog_because_cloudflare_refuses_pythons_default_agent(self):
        http = FakeHttp(token_resp(), (200, {"user": {"id": 7}}))
        api = self.api(http)
        api.set_token(SECRET_PAT)
        api.me()
        self.assertEqual([r.get_header("User-agent") for r in http.requests], ["timelog/1.0", "timelog/1.0"])

    def test_secret_file_is_private(self):
        self.api(FakeHttp()).set_token(SECRET_PAT)
        path = self.home / "secrets" / "hubstaff.json"
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(path.parent).st_mode), 0o700)

    def test_cached_access_token_reused_until_near_expiry(self):
        http = FakeHttp(token_resp("acc-1"), token_resp("acc-2", "pat-3"))
        self.api(http, now=1000).set_token(SECRET_PAT)
        self.assertEqual(self.api(http, now=1000).access_token(), "acc-1")
        self.assertEqual(self.api(http, now=1000 + 3600).access_token(), "acc-1")
        self.assertEqual(self.api(http, now=1000 + 86400 - 200).access_token(), "acc-2")
        self.assertEqual(len(http.requests), 2)

    def test_a_token_another_process_just_refreshed_is_used_without_a_second_exchange(self):
        http = FakeHttp(token_resp("acc-1", "pat-2"))
        self.api(http, now=1000).set_token(SECRET_PAT)
        self.api(http, now=1000).access_token()
        later = 1000 + 86400 - 200
        real_load = vault.load
        loads = []

        def load(home, name):
            s = real_load(home, name)
            if not loads:  # another process exchanges the rotating token right after this one read it
                vault.save(home, name, dict(s, access_token="acc-2", refresh_token="pat-3", expires_at=later + 86400))
            loads.append(name)
            return s

        with mock.patch.object(vault, "load", load):
            self.assertEqual(self.api(http, now=later).access_token(), "acc-2")
        self.assertEqual(len(http.requests), 1)

    def test_org_token_used_directly(self):
        http = FakeHttp((200, {"user": {"id": 77}}))
        api = self.api(http)
        api.set_token("hsoat_abc")
        self.assertEqual(api.me(), "77")
        self.assertEqual(http.requests[0].get_header("Authorization"), "Bearer hsoat_abc")

    def test_create_task_posts_summary_and_assignee(self):
        http = FakeHttp(token_resp(), (200, {"user": {"id": 77}}), (200, {"task": {"id": 5, "summary": "UI-1 Thing"}}))
        api = self.api(http)
        api.set_token(SECRET_PAT)
        task = api.create_task("42", "UI-1 Thing")
        self.assertEqual(task["id"], 5)
        req = http.requests[-1]
        self.assertEqual((req.get_method(), req.full_url), ("POST", "https://api.hubstaff.com/v2/projects/42/tasks"))
        self.assertEqual(json.loads(req.data), {"summary": "UI-1 Thing", "assignee_id": 77})

    def test_rename_task_puts_the_summary_with_the_lock_version_it_read(self):
        renamed = {"id": 5, "summary": "UI-1 + UI-2: thing", "project_id": 42, "lock_version": 4}
        http = FakeHttp(token_resp(), (200, {"task": dict(renamed, summary="UI-1 + UI-2", lock_version=3)}),
                        (200, {"task": renamed}))
        api = self.api(http)
        api.set_token(SECRET_PAT)
        self.assertEqual(api.rename_task("5", "UI-1 + UI-2: thing"), renamed)
        read, put = http.requests[1:]
        self.assertEqual((read.get_method(), read.full_url), ("GET", "https://api.hubstaff.com/v2/tasks/5"))
        self.assertEqual((put.get_method(), put.full_url), ("PUT", "https://api.hubstaff.com/v2/tasks/5"))
        self.assertEqual(json.loads(put.data), {"summary": "UI-1 + UI-2: thing", "lock_version": 3})
        self.assertEqual(put.get_header("Content-type"), "application/json")
        self.assertEqual({r.get_header("User-agent") for r in http.requests}, {"timelog/1.0"})

    def test_rename_task_rereads_the_lock_version_once_after_a_409(self):
        task = {"id": 5, "summary": "UI-1", "project_id": 42}
        http = FakeHttp((200, {"task": dict(task, lock_version=3)}), (409, {}),
                        (200, {"task": dict(task, lock_version=4)}), (200, {"task": dict(task, summary="UI-1: x")}))
        api = self.api(http)
        api.set_token("hsoat_abc")
        self.assertEqual(api.rename_task("5", "UI-1: x")["summary"], "UI-1: x")
        self.assertEqual([r.get_method() for r in http.requests], ["GET", "PUT", "GET", "PUT"])
        self.assertEqual(json.loads(http.requests[-1].data), {"summary": "UI-1: x", "lock_version": 4})

    def test_rename_task_gives_up_after_a_second_409(self):
        task = {"task": {"id": 5, "summary": "UI-1", "project_id": 42, "lock_version": 3}}
        http = FakeHttp((200, task), (409, {}), (200, task), (409, {}))
        api = self.api(http)
        api.set_token("hsoat_abc")
        with self.assertRaisesRegex(TrackerError, r"PUT /tasks/5 failed with HTTP 409"):
            api.rename_task("5", "UI-1: x")
        self.assertEqual(len(http.requests), 4)

    def test_rename_unknown_task_is_an_error_without_a_put(self):
        http = FakeHttp((404, {}))
        api = self.api(http)
        api.set_token("hsoat_abc")
        with self.assertRaisesRegex(TrackerError, r"GET /tasks/99 failed with HTTP 404"):
            api.rename_task("99", "UI-1: x")
        self.assertEqual(len(http.requests), 1)

    def test_a_project_linked_to_hubstaff_tasks_gets_its_task_created_there(self):
        before = (200, {"tasks": [{"id": 9, "remote_id": 900, "summary": "Old task"}], "pagination": {}})
        after = (200, {"tasks": [{"id": 9, "remote_id": 900, "summary": "Old task"}, {"id": 10, "remote_id": 901, "summary": "UI-1 + UI-2"}],
                       "pagination": {}})
        http = RouteHttp(linked_project([before, after]))
        api = self.api(http)
        api.set_token("hsoat_abc")
        task = api.create_task("42", "UI-1 + UI-2")
        self.assertEqual((task["id"], task["summary"]), (10, "UI-1 + UI-2"))
        [post] = http.calls("POST", f"{TASKS}/lists/31/tasks")
        self.assertEqual(json.loads(post.data), {"task": {"subject": "UI-1 + UI-2", "assignee_ids": [6]}})
        self.assertEqual(post.get_header("Authorization"), "Bearer hsoat_abc")
        self.assertEqual(len(http.calls("GET", f"{V2}/projects/42/tasks?page_limit=100")), 3)

    def test_linked_lookups_follow_pages_and_polls_resume_from_the_last_page(self):
        routes = linked_project([(200, {"tasks": [{"id": 9, "remote_id": 900, "summary": "Old task"}], "pagination": {"next_page_start_id": 11}})])
        routes[("GET", f"{V2}/projects/42/tasks?page_limit=100&page_start_id=11")] = [
            (200, {"tasks": [], "pagination": {}}),
            (200, {"tasks": [{"id": 11, "remote_id": 901, "summary": "UI-1 + UI-2"}], "pagination": {}}),
        ]
        routes[("GET", f"{TASKS}/organizations/70/members?page_limit=100")] = (
            200, {"members": [{"id": 5, "email": "other@example.com"}], "pagination": {"next_page_start_id": 6}})
        routes[("GET", f"{TASKS}/organizations/70/members?page_limit=100&page_start_id=6")] = (
            200, {"members": [{"id": 6, "email": "me@example.com"}], "pagination": {}})
        http = RouteHttp(routes)
        api = self.api(http)
        api.set_token("hsoat_abc")
        self.assertEqual(api.create_task("42", "UI-1 + UI-2")["id"], 11)
        [post] = http.calls("POST", f"{TASKS}/lists/31/tasks")
        self.assertEqual(json.loads(post.data)["task"]["assignee_ids"], [6])
        self.assertEqual(len(http.calls("GET", f"{V2}/projects/42/tasks?page_limit=100")), 2)
        self.assertEqual(len(http.calls("GET", f"{V2}/projects/42/tasks?page_limit=100&page_start_id=11")), 2)

    def test_the_hubstaff_tasks_member_is_looked_up_once(self):
        synced = (200, {"tasks": [{"id": 9, "remote_id": 900, "summary": "Old task"}, {"id": 10, "remote_id": 901, "summary": "UI-1 + UI-2"}],
                        "pagination": {}})
        http = RouteHttp(linked_project([synced]))
        api = self.api(http)
        api.set_token("hsoat_abc")
        api.create_task("42", "UI-1 + UI-2")
        api.create_task("42", "UI-1 + UI-2")
        self.assertEqual(len(http.calls("GET", f"{TASKS}/organizations/70/members?page_limit=100")), 1)
        self.assertEqual(vault.load(self.home, "hubstaff")["tasks_member_ids"], {"70": 6})

    def test_a_linked_task_that_does_not_reach_hubstaff_in_time_is_an_error(self):
        never = (200, {"tasks": [{"id": 9, "remote_id": 900, "summary": "Old task"}], "pagination": {}})
        http = RouteHttp(linked_project([never]))
        api = self.api(http)
        api.set_token("hsoat_abc")
        with self.assertRaisesRegex(TrackerError, "Hubstaff Tasks.*hasn't reached Hubstaff yet"):
            api.create_task("42", "UI-1 + UI-2")
        self.assertEqual(len(http.calls("POST", f"{TASKS}/lists/31/tasks")), 1)

    def test_a_linked_project_with_no_task_to_learn_the_link_from_is_an_error(self):
        routes = linked_project([])
        routes[("GET", f"{V2}/projects/42/tasks?page_limit=100")] = (200, {"tasks": [{"id": 3}], "pagination": {}})
        http = RouteHttp(routes)
        api = self.api(http)
        api.set_token("hsoat_abc")
        with self.assertRaisesRegex(TrackerError, "Hubstaff Tasks"):
            api.create_task("42", "UI-1 + UI-2")
        self.assertEqual(http.calls("POST", f"{TASKS}/lists/31/tasks"), [])

    def test_a_project_linked_to_another_tool_gets_no_hubstaff_tasks_calls(self):
        routes = linked_project([])
        routes[("POST", f"{V2}/projects/42/tasks")] = (400, dict(LINKED[1], error_description="Project is linked to Jira"))
        http = RouteHttp(routes)
        api = self.api(http)
        api.set_token("hsoat_abc")
        with self.assertRaisesRegex(TrackerError, "another tool linked to Hubstaff"):
            api.create_task("42", "UI-1 + UI-2")
        self.assertFalse([r for r in http.requests if r.full_url.startswith(TASKS)])

    def test_renaming_a_task_from_another_linked_tool_changes_nothing(self):
        http = RouteHttp({
            ("GET", f"{V2}/tasks/5"): (200, {"task": {"id": 5, "summary": "UI-1", "project_id": 42,
                                                      "integration_id": 1, "remote_id": 900}}),
            ("GET", f"{TASKS}/tasks/900"): (404, {}),
        })
        api = self.api(http)
        api.set_token("hsoat_abc")
        with self.assertRaisesRegex(TrackerError, "another tool linked to Hubstaff"):
            api.rename_task("5", "UI-1: x")
        self.assertFalse([r for r in http.requests if r.get_method() in ("PATCH", "PUT")])

    def clocked(self, routes, seconds_per_request):
        clock = [1000.0]
        http = RouteHttp(routes)

        def opener(req, timeout=None):
            clock[0] += seconds_per_request
            return http(req, timeout)

        def sleep(seconds):
            clock[0] += seconds

        api = HubstaffApi(self.home, now=lambda: clock[0], opener=opener, sleep=sleep)
        api.set_token("hsoat_abc")
        return api, http

    def test_waiting_for_a_linked_task_stops_at_the_deadline(self):
        never = (200, {"tasks": [{"id": 9, "remote_id": 900, "summary": "Old task"}], "pagination": {}})
        api, http = self.clocked(linked_project([never]), seconds_per_request=1)
        with self.assertRaisesRegex(TrackerError, "hasn't reached Hubstaff yet"):
            api.create_task("42", "UI-1 + UI-2")
        self.assertEqual(len(http.calls("POST", f"{TASKS}/lists/31/tasks")), 1)
        # The link lookup and the last-page scan, then two polls before the 15 s run out.
        self.assertEqual(len(http.calls("GET", f"{V2}/projects/42/tasks?page_limit=100")), 4)

    def test_nothing_is_created_when_the_lookups_use_up_the_time(self):
        api, http = self.clocked(linked_project([]), seconds_per_request=2)
        with self.assertRaisesRegex(TrackerError, "nothing was created"):
            api.create_task("42", "UI-1 + UI-2")
        self.assertEqual(http.calls("POST", f"{TASKS}/lists/31/tasks"), [])

    def test_another_400_on_create_is_not_retried_in_hubstaff_tasks(self):
        routes = linked_project([])
        routes[("POST", f"{V2}/projects/42/tasks")] = (400, {"error": "summary is too long"})
        http = RouteHttp(routes)
        api = self.api(http)
        api.set_token("hsoat_abc")
        with self.assertRaisesRegex(TrackerError, "HTTP 400"):
            api.create_task("42", "UI-1 + UI-2")
        self.assertFalse([r for r in http.requests if r.full_url.startswith(TASKS)])

    def test_renaming_a_linked_task_patches_its_hubstaff_tasks_subject(self):
        http = RouteHttp({
            ("GET", f"{V2}/tasks/5"): (200, {"task": {"id": 5, "summary": "UI-1 + UI-2", "project_id": 42,
                                                      "integration_id": 1, "remote_id": 900}}),
            ("GET", f"{TASKS}/tasks/900"): (200, {"task": {"id": 900, "subject": "UI-1 + UI-2"}}),
            ("PATCH", f"{TASKS}/tasks/900"): (200, {"task": {"id": 900, "subject": "UI-1 + UI-2: thing"}}),
        })
        api = self.api(http)
        api.set_token("hsoat_abc")
        task = api.rename_task("5", "UI-1 + UI-2: thing")
        self.assertEqual((task["id"], task["summary"], task["project_id"]), (5, "UI-1 + UI-2: thing", 42))
        [patch] = http.calls("PATCH", f"{TASKS}/tasks/900")
        self.assertEqual(json.loads(patch.data), {"task": {"subject": "UI-1 + UI-2: thing"}})
        self.assertFalse([r for r in http.requests if r.get_method() == "PUT"])

    def test_401_refreshes_once_and_retries(self):
        http = FakeHttp(token_resp("acc-1"), (401, {}), token_resp("acc-2", "pat-3"), (200, {"user": {"id": 1}}))
        api = self.api(http)
        api.set_token(SECRET_PAT)
        self.assertEqual(api.me(), "1")
        self.assertEqual(http.requests[-1].get_header("Authorization"), "Bearer acc-2")

    def test_second_401_says_to_store_a_new_token(self):
        http = FakeHttp(token_resp("acc-1"), (401, {}), token_resp("acc-2", "pat-3"), (401, {}))
        api = self.api(http)
        api.set_token(SECRET_PAT)
        with self.assertRaisesRegex(TrackerError, "rejected the token.*timelog auth hubstaff"):
            api.me()

    def test_network_timeout_is_a_tracker_error(self):
        def timeout(req, timeout=None):
            raise TimeoutError("timed out")

        api = HubstaffApi(self.home, now=lambda: 1000.0, opener=timeout)
        api.set_token("hsoat_abc")
        with self.assertRaisesRegex(TrackerError, "TimeoutError"):
            api.me()

    def test_http_error_message_never_contains_the_token(self):
        http = FakeHttp((400, {}))
        api = self.api(http)
        api.set_token(SECRET_PAT)
        with self.assertRaises(TrackerError) as ctx:
            api.access_token()
        self.assertNotIn(SECRET_PAT, str(ctx.exception))
        self.assertIn("HTTP 400", str(ctx.exception))

    def test_no_token_explains_how_to_add_one(self):
        with self.assertRaisesRegex(TrackerError, "timelog auth hubstaff"):
            self.api(FakeHttp()).access_token()


if __name__ == "__main__":
    unittest.main()
