from __future__ import annotations

import fcntl
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

from .. import vault
from .base import TrackerError

API = "https://api.hubstaff.com/v2"
TASKS_API = "https://tasks.hubstaff.com/api/v1"
TOKEN_URL = "https://account.hubstaff.com/access_tokens"
# Hubstaff's Cloudflare refuses Python's default User-Agent with a 403 (error 1010).
USER_AGENT = "timelog/1.0"
SECRET = "hubstaff"
# A task created in Hubstaff Tasks reaches Hubstaff in about 10 s. The prompt hook creating it has 30 s in all.
SYNC_TRIES = 6
SYNC_PAUSE = 2.0
LINKED_SECONDS = 15.0
POLL_TIMEOUT = 5


class HubstaffApi:
    """Hubstaff API v2, and Hubstaff Tasks for projects linked to it, with a personal access token (rotating
    refresh token) or an organization token."""

    def __init__(self, home: Path, now: Callable[[], float] = time.time, opener: Callable = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep):
        self.home = home
        self.now = now
        self.opener = opener
        self.sleep = sleep

    def has_token(self) -> bool:
        s = vault.load(self.home, SECRET)
        return bool(s.get("org_token") or s.get("refresh_token"))

    def set_token(self, token: str) -> None:
        token = token.strip()
        if not token:
            raise TrackerError("Empty token")
        key = "org_token" if token.startswith("hsoat_") else "refresh_token"
        vault.save(self.home, SECRET, {key: token})

    def _valid(self, s: dict) -> bool:
        return bool(s.get("access_token")) and s.get("expires_at", 0) - 300 > self.now()

    def access_token(self, force_refresh: bool = False) -> str:
        s = vault.load(self.home, SECRET)
        if s.get("org_token"):
            return s["org_token"]
        if not force_refresh and self._valid(s):
            return s["access_token"]
        # The refresh token rotates on every exchange, so only one process may exchange it at a time.
        self.home.mkdir(parents=True, exist_ok=True)
        with open(self.home / "hubstaff-token.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fresh = vault.load(self.home, SECRET)
            if fresh.get("access_token") != s.get("access_token") and self._valid(fresh):
                return fresh["access_token"]
            return self._exchange(fresh)

    def _exchange(self, s: dict) -> str:
        if not s.get("refresh_token"):
            raise TrackerError("No Hubstaff token. Run `timelog auth hubstaff` in a terminal.")
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": s["refresh_token"]}).encode()
        resp = self._send(urllib.request.Request(
            TOKEN_URL, data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT},
        ), "token exchange")
        s.update(
            access_token=resp["access_token"],
            refresh_token=resp.get("refresh_token") or s["refresh_token"],
            expires_at=self.now() + int(resp.get("expires_in") or 86400),
        )
        vault.save(self.home, SECRET, s)
        return s["access_token"]

    def me(self) -> str:
        cached = vault.load(self.home, SECRET).get("user_id")
        if cached:
            return cached
        user_id = str(self.call("GET", "/users/me")["user"]["id"])
        vault.save(self.home, SECRET, dict(vault.load(self.home, SECRET), user_id=user_id))
        return user_id

    def create_task(self, project_id: str, summary: str) -> dict:
        deadline = self.now() + LINKED_SECONDS
        body = {"summary": summary, "assignee_id": int(self.me())}
        try:
            return self.call("POST", f"/projects/{project_id}/tasks", body)["task"]
        except _HttpError as e:
            # 12004: the project's tasks come from a linked tool; timelog can create them only in Hubstaff Tasks.
            if not (e.code == 400 and e.detail.get("error_code") == 12004):
                raise
            if "hubstaff tasks" not in str(e.detail.get("error_description", "")).lower():
                raise TrackerError("This project's tasks come from another tool linked to Hubstaff; create the task "
                                   "there.") from None
        return self._create_linked(project_id, summary, deadline)

    def _create_linked(self, project_id: str, summary: str, deadline: float) -> dict:
        """Create the task in Hubstaff Tasks, which owns the project's tasks, and return it once Hubstaff has it."""
        pages = self._pages(f"/projects/{project_id}/tasks", "tasks")
        sample = next((t for _, tasks in pages for t in tasks if t.get("remote_id")), None)
        if sample is None:
            raise TrackerError("This project keeps its tasks in Hubstaff Tasks and has none yet, so timelog can't find "
                               "where to add one. Create the first task in Hubstaff Tasks.")
        tasks_project = self._linked(sample)["list"]["project_id"]
        organization = self.call("GET", f"/projects/{tasks_project}", api=TASKS_API)["project"]["organization_id"]
        lists = [x for x in self.call("GET", f"/projects/{tasks_project}/lists", api=TASKS_API).get("lists") or []
                 if x.get("type") != "done"]
        target = next((x for x in lists if str(x.get("name", "")).strip().lower() == "in progress"),
                      lists[0] if lists else None)
        if target is None:
            raise TrackerError("The project's Hubstaff Tasks board has no open list to add a task to.")
        body = {"task": {"subject": summary, "assignee_ids": [self._tasks_member(organization)]}}
        start: Optional[str] = None
        for start, _ in self._pages(f"/projects/{project_id}/tasks", "tasks"):
            pass  # each poll then reads only from the last page on
        if self.now() > deadline:
            raise TrackerError("Hubstaff answered too slowly to create the shared task in time; nothing was created.")
        created = self.call("POST", f"/lists/{target['id']}/tasks", body, api=TASKS_API)["task"]
        for attempt in range(SYNC_TRIES):
            if attempt:
                if self.now() + SYNC_PAUSE > deadline:
                    break
                self.sleep(SYNC_PAUSE)
            start, task = self._find_remote(project_id, str(created["id"]), start)
            if task:
                return task
        raise TrackerError(f"Created '{summary}' in Hubstaff Tasks, but it hasn't reached Hubstaff yet. "
                           "It will show up in a minute.")

    def _find_remote(self, project_id: str, remote: str, start: Optional[str]) -> Tuple[Optional[str], Optional[dict]]:
        """Look for the project's task linked to `remote`, from page `start` on; also return the last page's start."""
        for start, tasks in self._pages(f"/projects/{project_id}/tasks", "tasks", start=start, timeout=POLL_TIMEOUT):
            found = next((t for t in tasks if str(t.get("remote_id")) == remote), None)
            if found:
                return start, found
        return start, None

    def _tasks_member(self, organization: int) -> int:
        """The person's Hubstaff Tasks member id, which differs from their Hubstaff user id; found by email once."""
        cached = (vault.load(self.home, SECRET).get("tasks_member_ids") or {}).get(str(organization))
        if cached:
            return int(cached)
        email = str(self.call("GET", "/users/me")["user"].get("email") or "").lower()
        for _, members in self._pages(f"/organizations/{organization}/members", "members", api=TASKS_API):
            member = next((m for m in members if str(m.get("email") or "").lower() == email), None)
            if member:
                s = vault.load(self.home, SECRET)
                s["tasks_member_ids"] = dict(s.get("tasks_member_ids") or {}, **{str(organization): member["id"]})
                vault.save(self.home, SECRET, s)
                return int(member["id"])
        raise TrackerError("You aren't a member of this project's Hubstaff Tasks organization.")

    def _pages(self, path: str, key: str, api: str = API, start: Optional[str] = None,
               timeout: float = 20) -> Iterator[Tuple[Optional[str], List[dict]]]:
        """Each page's start id and items, following the pagination from page `start`."""
        while True:
            d = self.call("GET", f"{path}?page_limit=100" + (f"&page_start_id={start}" if start else ""), api=api,
                          timeout=timeout)
            yield start, d.get(key) or []
            following = (d.get("pagination") or {}).get("next_page_start_id")
            if not following:
                return
            start = str(following)

    def rename_task(self, task_id: str, summary: str) -> dict:
        """PUT needs the task's current lock_version; a 409 means it changed after the read, so read it again once."""
        try:
            return self._rename(task_id, summary)
        except _HttpError as e:
            if e.code != 409:
                raise
        return self._rename(task_id, summary)

    def _rename(self, task_id: str, summary: str) -> dict:
        task = self.call("GET", f"/tasks/{task_id}")["task"]
        if task.get("integration_id") and task.get("remote_id"):
            # Hubstaff Tasks owns a linked task's name; it takes a PATCH with no lock_version.
            self._linked(task)
            self.call("PATCH", f"/tasks/{task['remote_id']}", {"task": {"subject": summary}}, api=TASKS_API)
            return dict(task, summary=summary)
        return self.call("PUT", f"/tasks/{task_id}", {"summary": summary, "lock_version": task["lock_version"]})["task"]

    def _linked(self, task: dict) -> dict:
        """The Hubstaff Tasks task behind a linked Hubstaff task. Matched by name, since another linked tool's ids
        mean nothing in Hubstaff Tasks."""
        try:
            linked = self.call("GET", f"/tasks/{task['remote_id']}", api=TASKS_API)["task"]
        except _HttpError as e:
            if e.code != 404:
                raise
            linked = {}
        if str(linked.get("subject", "")).strip().lower() != str(task.get("summary", "")).strip().lower():
            raise TrackerError("This project's tasks come from another tool linked to Hubstaff; change them there.")
        return linked

    def call(self, method: str, path: str, body: Optional[dict] = None, api: str = API, timeout: float = 20) -> dict:
        what = f"{method} {path}" if api == API else f"{method} (Hubstaff Tasks) {path}"
        try:
            return self._send(self._request(method, api + path, body, self.access_token()), what, timeout)
        except _Unauthorized:
            pass
        try:
            return self._send(self._request(method, api + path, body, self.access_token(force_refresh=True)), what,
                              timeout)
        except _Unauthorized:
            raise TrackerError("Hubstaff rejected the token. Run `timelog auth hubstaff` in a terminal with a new "
                               "personal access token.") from None

    def _request(self, method: str, url: str, body: Optional[dict], token: str) -> urllib.request.Request:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": USER_AGENT}
        if data is not None:
            headers["Content-Type"] = "application/json"
        return urllib.request.Request(url, data=data, method=method, headers=headers)

    def _send(self, req: urllib.request.Request, what: str, timeout: float = 20) -> dict:
        try:
            with self.opener(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read(4096) or b"{}")
            except (ValueError, OSError):
                detail = {}
            e.close()
            if e.code == 401 and what != "token exchange":
                raise _Unauthorized() from None
            raise _HttpError(f"Hubstaff API {what} failed with HTTP {e.code}", e.code,
                             detail if isinstance(detail, dict) else {}) from None
        except urllib.error.URLError as e:
            raise TrackerError(f"Hubstaff API unreachable ({e.reason})") from None
        except OSError as e:
            raise TrackerError(f"Hubstaff API {what} failed ({type(e).__name__})") from None
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            raise TrackerError(f"Hubstaff API {what} returned something that isn't JSON") from None


class _Unauthorized(TrackerError):
    pass


class _HttpError(TrackerError):
    def __init__(self, message: str, code: int, detail: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.detail = detail or {}
