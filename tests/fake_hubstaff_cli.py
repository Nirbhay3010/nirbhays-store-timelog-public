#!/usr/bin/env python3
"""Stands in for HubstaffCLI: same `send <command>` interface and output shapes, state in $FAKE_HUBSTAFF_STATE."""
import json
import os
import sys

path = os.environ["FAKE_HUBSTAFF_STATE"]
with open(path) as f:
    state = json.load(f)
sys.stderr.write("objc[1]: Class NSAlertAction is implemented in both (noise the real binary prints)\n")

args = sys.argv[1:]
if args[:1] == ["--autostart"]:
    args = args[1:]
    state["down"] = False
    with open(path, "w") as f:
        json.dump(state, f)
if state.get("down") or len(args) < 2 or args[0] != "send":
    sys.stderr.write("Application is not running\n")
    sys.exit(3)
cmd, rest = args[1], args[2:]
opts = dict(zip(rest[::2], rest[1::2]))


def project(pid):
    return next(p for p in state["projects"] if str(p["id"]) == str(pid))


def save():
    state.setdefault("calls", []).append([cmd] + rest)
    with open(path, "w") as f:
        json.dump(state, f)


if cmd == "status" and "status_reply" in state:
    print(json.dumps(state["status_reply"]))
elif cmd == "status":
    t = state["timer"]
    out = {"tracking": t["tracking"]}
    if t.get("project_id"):
        p = project(t["project_id"])
        out["active_project"] = {"id": p["id"], "name": p["name"], "tracked_today": "0:01:00"}
    if t.get("task_id"):
        task = next(x for x in state["tasks"] if str(x["id"]) == str(t["task_id"]))
        out["active_task"] = {"id": task["id"], "name": task["summary"]}
    print(json.dumps(out))
elif cmd == "projects":
    print(json.dumps({"projects": state["projects"]}))
elif cmd == "tasks":
    print(json.dumps({"tasks": [
        {"id": t["id"], "summary": t["summary"]} for t in state["tasks"] if str(t["project_id"]) == opts["--project_id"]
    ]}))
elif cmd == "start-task":
    task = next(x for x in state["tasks"] if str(x["id"]) == opts["--task_id"])
    state["timer"] = {"tracking": True, "project_id": task["project_id"], "task_id": task["id"]}
    save()
    print(json.dumps({"success": True}))
elif cmd == "start-project":
    project(opts["--project_id"])
    state["timer"] = {"tracking": True, "project_id": int(opts["--project_id"]), "task_id": None}
    save()
    print(json.dumps({"success": True}))
elif cmd == "stop":
    state["timer"] = {"tracking": False}
    save()
    print(json.dumps({"success": True}))
else:
    sys.stderr.write(f"unknown command {cmd}\n")
    sys.exit(2)
