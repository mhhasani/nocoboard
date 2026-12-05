"""Personal task board on a loopback-only HTTP server."""

import argparse
import sys
from html import escape
import hashlib
import json
import os
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request
from zoneinfo import ZoneInfo

import noco_auth
import settings as config
import setup_page
from settings import DEMO, SETTINGS
from sources import (EDITABLE_FIELDS, FIELD_NAMES, GITLAB, HTTP, MR_LINK, MR_MARK, PROJECT_URL, TEAMS, owner,
                     SourceError, create_record, enrich_mrs, link_created_record, parent_ids,
                     multiple_owners, person_key, read_gitlab, read_noco, related_mrs, save_task, select_choices, task_owners,
                     task_teams, table_url, task_url, timestamp)

HERE = Path(__file__).resolve().parent
STATIC_FILES = {
    "/fonts/vazirmatn.woff2": "font/woff2",
    "/fonts/geist.woff2": "font/woff2",
    "/assets/logo.svg": "image/svg+xml",
    "/vendor/markdown-it.min.js": "application/javascript",
    "/vendor/katex.min.js": "application/javascript",
    "/vendor/math-auto-render.min.js": "application/javascript",
    "/vendor/katex.min.css": "text/css",
}
STATIC_FILES.update({f"/vendor/fonts/{path.name}": "font/woff2"
                     for path in (HERE / "vendor/fonts").glob("KaTeX_*.woff2")})
BOARD_TZ = ZoneInfo(SETTINGS["timezone"])
# Board columns in order; a team overrides them with `statuses`, `done_statuses` and `review_statuses` in its TOML.
STATUS_ORDER = SETTINGS.get("statuses") or ["Backlog", "Not Started", "In Progress", "Wait for Review", "Pending", "QA",
                                            "Done", "Released"]
DONE = set(SETTINGS.get("done_statuses") or {"Done", "Released"} & set(STATUS_ORDER) or STATUS_ORDER[-1:])
REVIEW = set(SETTINGS.get("review_statuses") or {"Wait for Review"} & set(STATUS_ORDER))
QA_STATES = set(SETTINGS.get("qa_statuses") or {"QA"} & set(STATUS_ORDER))
STATUSES = set(STATUS_ORDER)
PRIORITIES = {"High", "Medium", "Low", None}
NORMAL_ERRORS = (OSError, ValueError, KeyError, TypeError, URLError, SourceError)
SPRINT = os.environ.get("TASK_BOARD_SPRINT", "").strip()


def guarded(fetch):
    try:
        return fetch(), None
    except SourceError as error:
        return None, str(error)
    except HTTPError as error:
        return None, f"http_{error.code}"
    except NORMAL_ERRORS:
        return None, "unavailable"


def calendar_date(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def manual_links():
    if not GITLAB or not SETTINGS.get("links_file"):
        return {}, None

    def read():
        data = json.loads(Path(SETTINGS["links_file"]).read_text())
        if not isinstance(data, dict):
            raise ValueError("Invalid links")
        return {
            key.lower(): {int(str(item)) for item in ids if str(item).isdigit()}
            for key, ids in data.items() if isinstance(ids, list)
        }

    links, error = guarded(read)
    return links or {}, error


def display_assignees(row, photos, avatars):
    seen = set()
    assignees = []
    for person in task_owners(row):
        key = person_key(person)
        name = next((str(person[field]).strip() for field in ("display_name", "name", "username")
                     if str(person.get(field) or "").strip()), "")
        if not name:
            name = str(person.get("email") or "").partition("@")[0].strip()
        if not name or (identity := key or name) in seen:
            continue
        seen.add(identity)
        token = hashlib.sha256(identity.encode()).hexdigest()[:24]
        avatar = None
        if photo := photos.get(key):
            avatars[token] = photo
            avatar = "/api/avatars/" + token
        assignees.append({"id": token, "name": name, "avatar": avatar,
                          "me": str(person.get("email", "")).strip().lower() == owner()})
    return assignees


def make_tasks(noco, links, avatars):
    tasks = {}
    for iid, row in noco["rows"].items():
        name = row.get("Name") or f"#{iid}"
        description = row.get("Description") or ""
        doc = row.get("Doc URL") or ""
        references = {int(number) for number in MR_LINK.findall(doc)}
        references.update(links.get(f"nocodb:{iid}", set()))
        mentioned = {int(number) for number in MR_LINK.findall(description)}
        if GITLAB:
            mentioned.update(int(number) for number in MR_MARK.findall(description))
        mentioned -= references
        types = row.get("Type") or []
        if isinstance(types, str):
            types = types.split(",")
        tasks[iid] = {
            "id": iid, "name": name, "url": task_url(iid),
            "status": row.get("Status") or "", "priority": row.get("Priority") or "",
            "assignees": display_assignees(row, noco.get("photos", {}), avatars),
            "epic": any(str(kind).strip().lower() == "epic" for kind in types),
            "owned": iid in noco["mine"], "parents": [pid for pid in parent_ids(row)
                                                       if pid != iid and pid in noco["rows"]],
            "in_team": iid in noco["team"],
            "teams": task_teams(row),
            "mrs": sorted(references), "mentioned": sorted(mentioned), "warnings": [], "sprint": row.get("Sprint"),
            "start": row.get("Start Date"), "end": row.get("End Date"),
            "description": description,
            "modified": row.get("Last modified time") or row.get("UpdatedAt"),
        }
    return tasks


def evaluate(tasks, mrs, authored, noco_ok, noco_date):
    warnings = []
    linked = defaultdict(list)

    def report(rule, task=None, ids=()):
        if task:
            task["warnings"].append(rule)
        warnings.append({"rule": rule, "task": task["id"] if task else None, "mrs": list(ids)})

    for task in tasks.values():
        refs = task["mrs"]
        for iid in refs:
            linked[iid].append(task["id"])
        known = [mrs[iid] for iid in refs if iid in mrs]
        state = task["status"]
        if refs and len(known) == len(refs) and all(mr["state"] == "merged" for mr in known):
            if state not in DONE | QA_STATES:
                report("merged_behind", task, refs)
        if "Released" in STATUSES and state == "Done" and (released := [mr["iid"] for mr in known if mr["tag"]]):
            report("released", task, released)
        if state in DONE and (opened := [mr["iid"] for mr in known if mr["state"] == "opened"]):
            report("open_left", task, opened)
        due = calendar_date(task["end"])
        task["overdue"] = bool(state not in DONE and due and due < noco_date)

    orphans = []
    for iid, mr in mrs.items():
        mr["tasks"] = linked[iid]
        if mr["stale"]:
            if mr["tasks"]:
                for tid in mr["tasks"]:
                    report("stale", tasks[tid], [iid])
            else:
                report("stale", ids=[iid])
        if noco_ok and iid in authored and mr["state"] == "opened" and not mr["tasks"]:
            orphans.append(iid)

    for task in tasks.values():
        task["warnings"] = sorted(set(task["warnings"]))
    return warnings, orphans


CURRENT_SPRINT = {"name": ""}


def sprint_list(tasks, today):
    """Sprints in NocoDB order, each with the date range its tasks cover; the current one contains today."""
    if not FIELD_NAMES.get("Sprint"):
        return []
    names = list(SETTINGS.get("sprints") or [])
    if not names and not DEMO:
        names = list(guarded(lambda: select_choices("Sprint", int(time.time()) // 600))[0] or ())
    names += sorted({str(t["sprint"]) for t in tasks.values() if t["sprint"]} - set(names))
    result = []
    for name in names:
        members = [t for t in tasks.values() if t["sprint"] == name]
        starts = [d for t in members if (d := calendar_date(t["start"]))]
        ends = [d for t in members if (d := calendar_date(t["end"]))]
        start, end = (min(starts) if starts else None), (max(ends) if ends else None)
        result.append({"name": name, "count": len(members), "start": start and str(start), "end": end and str(end),
                       "current": bool(start and end and start <= today <= end)})
    current = [item for item in result if item["current"]]
    for item in sorted(current, key=lambda item: item["start"])[:-1]:
        item["current"] = False
    return result


def summarize(tasks, warnings, today):
    work = [task for task in tasks if not task["epic"]]
    sprint = SPRINT or CURRENT_SPRINT.get("name") or max((str(t["sprint"]) for t in work if t["sprint"]), default="")

    def completed(task):
        if task["status"] not in DONE:
            return False
        if sprint:
            return task["sprint"] == sprint
        modified = timestamp(task["modified"])
        return bool(modified and today - timedelta(days=13) <= modified.astimezone(BOARD_TZ).date() <= today)

    return {
        "open": sum(task["status"] not in DONE for task in work),
        "review": sum(task["status"] in REVIEW for task in work),
        "qa": sum(task["status"] in QA_STATES for task in work),
        "completed": sum(completed(task) for task in work),
        "attention": len(warnings), "sprint": sprint,
    }


def snapshot():
    if DEMO:
        from demo import demo_tasks
        noco, noco_error, git, git_error = demo_tasks(), None, {}, None
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            noco_future = pool.submit(guarded, read_noco)
            git_future = pool.submit(guarded, read_gitlab)
            noco, noco_error = noco_future.result()
            git, git_error = git_future.result()
    now = datetime.now(timezone.utc)
    today = now.astimezone(BOARD_TZ).date()
    links, links_error = manual_links()
    git = git or {}
    avatars = {}
    tasks = make_tasks(noco, links, avatars) if noco else {}
    refs = {iid for task in tasks.values() for iid in task["mrs"] + task["mentioned"]}
    mrs = {}
    extra = {}
    if GITLAB and not git_error:
        extra = related_mrs(git, refs)
        mrs = enrich_mrs(git | extra, refs, now)
    if DEMO and GITLAB:
        from demo import demo_mrs
        mrs = demo_mrs(now)
        for iid, task in tasks.items():
            task["mrs"] = list(noco["rows"][iid].get("_mrs") or [])
        git = {iid: {} for iid in mrs}
    warnings, orphans = evaluate(tasks, mrs, git, not noco_error, today)
    sprints = sprint_list(tasks, today)
    CURRENT_SPRINT["name"] = next((item["name"] for item in sprints if item["current"]), "")
    scopes = {"team": set(), "mine": set(), "unassigned": set()}
    people = {}
    teams = {str(record): title for title, record in TEAMS["create"].items()}
    assignees = {"mine": owner(), "unassigned": None}
    if noco:
        for row in noco["rows"].values():
            for person in task_owners(row):
                if (key := person_key(person)) and (email := person.get("email")):
                    assignees[hashlib.sha256(key.encode()).hexdigest()[:24]] = email
    for iid, task in tasks.items():
        if task["owned"]:
            scopes["mine"].add(iid)
        if not task["in_team"]:
            continue
        scopes["team"].add(iid)
        for team in task["teams"]:
            teams.setdefault(team["id"], team["name"])
        if not task["assignees"]:
            scopes["unassigned"].add(iid)
        for person in task["assignees"]:
            key = person["id"]
            scopes.setdefault(key, set()).add(iid)
            people[key] = person
    summaries = {
        scope: summarize((tasks[iid] for iid in ids),
                         [w for w in warnings if w["task"] in ids or scope == "mine" and w["task"] is None],
                         today) | {"task_count": len(ids)}
        for scope, ids in scopes.items()
    }

    cutoff = now - timedelta(days=60)
    recent = [item["iid"] for item in sorted(mrs.values(), key=lambda mr: mr["updated"] or "", reverse=True)
              if (dt := timestamp(item["updated"])) and dt >= cutoff]
    errors = {key: value for key, value in {
        "nocodb": noco_error, "gitlab": git_error, "links": links_error,
    }.items() if value}
    return {
        "refreshed": now.isoformat(), "errors": errors,
        "counts": {"nocodb": len(tasks), "owned": sum(t["owned"] for t in tasks.values()),
                   "gitlab": len(git), "recent": len(recent)},
        "transport": noco["transport"] if noco else None,
        "tasks": list(tasks.values()), "mrs": mrs, "recent": recent,
        "recent_mine": [iid for iid in recent if iid in git], "orphans": orphans,
        "warnings": warnings, "summary": summaries["mine"], "summaries": summaries,
        "people": list(people.values()),
        "teams": [{"id": key, "name": name} for key, name in sorted(teams.items(), key=lambda item: str(item[1]))],
        "creation_teams": [{"id": str(key), "name": name} for name, key in TEAMS["create"].items()],
        "gitlab_url": PROJECT_URL + "/-/merge_requests" if GITLAB else None,
        "nocodb_url": table_url() + ("/" + SETTINGS["team_view_id"] if SETTINGS.get("team_view_id") else ""),
        "team_name": SETTINGS.get("team_name") or " & ".join(TEAMS["create"]) or "Task Board", "brand": SETTINGS["brand"],
        "multi_owner": DEMO or bool(guarded(lambda: multiple_owners(int(time.time()) // 600))[0]),
        "signed_in": owner(), "edit_others": not SETTINGS.get("only_own_tasks"),
        "sprints": sprints, "current_sprint": CURRENT_SPRINT["name"],
        "statuses": STATUS_ORDER, "done_statuses": sorted(DONE), "review_statuses": sorted(REVIEW),
        "qa_statuses": sorted(QA_STATES),
        "timezone": SETTINGS["timezone"], "editable_fields": [key for key in EDITABLE_FIELDS if FIELD_NAMES[key]],
        "available_fields": [key for key, value in FIELD_NAMES.items() if value],
        "workspace_key": hashlib.sha256((table_url() + (SETTINGS.get("team_view_id") or "")).encode()).hexdigest()[:16],
        "boards": json.loads(os.environ.get("TASK_BOARD_REGISTRY", "[]")),
        "demo": DEMO,
        "_avatar_paths": avatars,
        "_assignees": assignees,
    }


cache = None
expires = 0
lock = threading.Lock()
creation_lock = threading.Lock()
creation_receipts = {}


def board():
    global cache, expires
    with lock:
        if time.monotonic() >= expires:
            cache = snapshot()
            expires = time.monotonic() + 60
        return cache


def decode_edit(body):
    if not isinstance(body, dict):
        raise ValueError("Invalid edit")
    expected, changes = body.get("expected"), body.get("changes")
    if not isinstance(expected, dict) or set(expected) != set(EDITABLE_FIELDS):
        raise ValueError("Missing original values")
    if any(value is not None and not isinstance(value, str) for value in expected.values()):
        raise ValueError("Invalid original values")
    if not isinstance(changes, dict) or not changes or changes.keys() - {
        key for key in EDITABLE_FIELDS if FIELD_NAMES[key]
    }:
        raise ValueError("Invalid changes")
    if any(value is not None and not isinstance(value, str) for value in changes.values()):
        raise ValueError("Invalid values")
    if "Status" in changes and changes["Status"] not in STATUSES:
        raise ValueError("Invalid status")
    if "Priority" in changes and changes["Priority"] not in PRIORITIES:
        raise ValueError("Invalid priority")
    for key in ("Start Date", "End Date"):
        if changes.get(key) is not None and str(calendar_date(changes[key])) != changes[key]:
            raise ValueError("Invalid date")
    if "Name" in changes and not (changes["Name"] or "").strip() or len(changes.get("Name") or "") > 250:
        raise ValueError("Invalid title")
    if "Parent Tasks" in changes and changes["Parent Tasks"] is not None:
        story = changes["Parent Tasks"]
        if not (story.isascii() and story.isdecimal() and len(story) <= 12):
            raise ValueError("Invalid parent story")
        parent = next((t for t in board()["tasks"] if t["id"] == int(story)), None)
        if not parent or not parent["epic"]:
            raise ValueError("Invalid parent story")
    if len(changes.get("Description") or "") > 16000:
        raise ValueError("Description is too long")
    if changes.get("Owner"):
        people = {key for key, email in board()["_assignees"].items() if email and key not in ("mine", "unassigned")}
        tokens = changes["Owner"].split(",")
        if set(tokens) - people or len(set(tokens)) != len(tokens) or len(tokens) > 1 and not board()["multi_owner"]:
            raise ValueError("Invalid owner")
        changes["Owner"] = ",".join(sorted(tokens))
    if changes.get("Sprint") and changes["Sprint"] not in [item["name"] for item in board()["sprints"]]:
        raise ValueError("Invalid sprint")
    return expected, changes


def decode_create(body, data):
    if not isinstance(body, dict) or set(body) != {"draft", "name", "status", "priority",
                                                  "due", "description", "assignee", "team", "story"}:
        raise ValueError("Invalid task")
    if any(not isinstance(value, str) for value in body.values()):
        raise ValueError("Invalid task fields")
    name = body["name"].strip()
    if not name or len(name) > 250 or len(body["description"]) > 16000:
        raise ValueError("Invalid title or description")
    if body["status"] not in STATUSES or (body["priority"] or None) not in PRIORITIES:
        raise ValueError("Invalid task status or priority")
    if body["due"] and str(calendar_date(body["due"])) != body["due"]:
        raise ValueError("Invalid due date")
    if not re.fullmatch(r"[a-f0-9-]{36}", body["draft"]) or body["assignee"] not in data["_assignees"]:
        raise ValueError("Invalid draft or assignee")
    destinations = {str(value): value for value in TEAMS["create"].values()}
    links = []
    if destinations:
        if body["team"] not in destinations or not FIELD_NAMES.get("Teams"):
            raise ValueError("Select a team")
        links.append((FIELD_NAMES["Teams"], destinations[body["team"]]))
    elif body["team"]:
        raise ValueError("Unknown team")
    if story := body["story"]:
        if not story.isascii() or not story.isdecimal() or len(story) > 12:
            raise ValueError("Invalid parent story")
        parent = next((task for task in data["tasks"] if task["id"] == int(story)
                       and task["epic"] and (task["owned"] or task["in_team"])), None)
        if not parent or not FIELD_NAMES["Parent Tasks"]:
            raise ValueError("Invalid parent story")
        links.append((FIELD_NAMES["Parent Tasks"], parent["id"]))
    values = {"Name": name, "Status": body["status"], "Priority": body["priority"] or None,
              "End Date": body["due"] or None, "Description": body["description"] or None}
    return values, data["_assignees"][body["assignee"]], links


def create_task(body):
    global expires
    with creation_lock:
        data = board()
        if DEMO:
            from demo import demo_create
            values, _, links = decode_create(body, data)
            story = next((target for field, target in links if field == FIELD_NAMES["Parent Tasks"]), None)
            iid = demo_create(values, story)
            with lock:
                expires = 0
            return {"id": iid, "pending": False, "url": task_url(iid)}
        if data.get("transport") != "mcp":
            raise SourceError("noco_expired")
        values, assignee, links = decode_create(body, data)
        draft = body["draft"]
        receipt = creation_receipts.get(draft)
        if receipt is None:
            # Keep the receipt before linking so retries never create another row.
            iid = create_record(values, assignee)
            receipt = {"id": iid, "body": body, "pending": links}
            creation_receipts[draft] = receipt
            if len(creation_receipts) > 256:
                del creation_receipts[next(iter(creation_receipts))]
        elif receipt["body"] != body:
            raise ValueError("This draft has already been submitted")
        for field, target in list(receipt["pending"]):
            _, error = guarded(lambda: link_created_record(receipt["id"], field, target))
            if not error:
                receipt["pending"].remove((field, target))
        with lock:
            expires = 0
        return {"id": receipt["id"], "pending": bool(receipt["pending"]), "url": task_url(receipt["id"])}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_body(self, body, mime, status=200, cache_control="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                         "connect-src 'self'; font-src 'self'; img-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, payload, status=200):
        self.send_body(json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

    def allowed_host(self):
        return self.headers.get("Host") in {f"127.0.0.1:{self.server.server_port}",
                                            f"localhost:{self.server.server_port}"}

    def send_avatar(self, token):
        limit = 512 * 1024
        try:
            url = board()["_avatar_paths"][token]
            with HTTP.open(Request(url), timeout=5) as response:
                mime = response.headers.get_content_type()
                if mime not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
                    raise ValueError("Invalid image format")
                contents = response.read(limit + 1)
            if not contents or len(contents) > limit:
                raise ValueError("Invalid image size")
        except NORMAL_ERRORS:
            self.send_json({"error": "avatar_unavailable"}, 404)
            return
        self.send_body(contents, mime, cache_control="private, max-age=900")

    def send_brand(self, kind):
        """The configured logo or background picture; the bundled logo when none is set."""
        types = {".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
        configured = SETTINGS.get(kind)
        target = Path(configured) if configured else HERE / "assets/logo.svg" if kind == "logo" else None
        if not target or not target.is_file() or target.suffix.lower() not in types:
            self.send_json({"error": "not_found"}, 404)
            return
        self.send_body(target.read_bytes(), types[target.suffix.lower()], cache_control="private, max-age=3600")

    def sign_in(self, path, query):
        global expires
        redirect = f"http://127.0.0.1:{self.server.server_port}/auth/callback"
        try:
            if path == "/auth/login":
                target = noco_auth.start(redirect)
            else:
                if query.get("error"):
                    raise ValueError("NocoDB did not grant access: " + query["error"][0][:80])
                noco_auth.finish(query.get("code", [""])[0], query.get("state", [""])[0])
                expires = 0
                target = "/"
        except (OSError, ValueError, KeyError) as error:
            message = str(error) if isinstance(error, ValueError) else "NocoDB sign-in failed. Try again."
            page = (f"<!DOCTYPE html><meta charset=utf-8><title>Task Board</title><body style='font:15px system-ui;"
                    f"padding:40px'><p>{escape(message)}</p><p><a href='/'>Back to the board</a></p>")
            self.send_body(page.encode(), "text/html; charset=utf-8", status=400)
            return
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_GET(self):
        if not self.allowed_host():
            self.send_json({"error": "invalid_host"}, 403)
            return
        path = urlsplit(self.path).path
        if path in ("/assets/logo", "/assets/background"):
            self.send_brand(path.rsplit("/", 1)[1])
            return
        if config.SETUP and path not in STATIC_FILES and path not in ("/auth/login", "/auth/callback"):
            if path == "/api/setup":
                self.send_json(setup_page.state())
            else:
                self.send_body((HERE / "setup.html").read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/":
            self.send_body((HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
            return
        if path in STATIC_FILES:
            asset = HERE / path.lstrip("/")
            if not asset.is_file():
                self.send_json({"error": "not_found"}, 404)
                return
            self.send_body(asset.read_bytes(), STATIC_FILES[path], cache_control="private, max-age=86400")
            return
        if path.startswith("/api/avatars/"):
            self.send_avatar(path.removeprefix("/api/avatars/"))
            return
        if path in ("/auth/login", "/auth/callback") and not DEMO:
            self.sign_in(path, parse_qs(urlsplit(self.path).query))
            return
        if path not in {"/api/board", "/api/nocodb", "/api/gitlab"}:
            self.send_json({"error": "not_found"}, 404)
            return
        try:
            data = board()
        except (NORMAL_ERRORS + (HTTPError,)):
            self.send_json({"error": "unavailable"}, 503)
            return
        if path == "/api/nocodb":
            self.send_json({"count": data["counts"]["nocodb"], "transport": data["transport"],
                            "error": data["errors"].get("nocodb"), "tasks": data["tasks"]})
        elif path == "/api/gitlab":
            self.send_json({"count": data["counts"]["gitlab"], "error": data["errors"].get("gitlab"),
                            "mrs": data["mrs"]})
        else:
            self.send_json({key: value for key, value in data.items() if not key.startswith("_")})

    def do_PATCH(self):
        global expires
        host = self.headers.get("Host")
        if not self.allowed_host() or self.headers.get("Origin") != f"http://{host}":
            self.send_json({"error": "invalid_origin"}, 403)
            return
        parts = urlsplit(self.path).path.strip("/").split("/")
        if len(parts) != 3 or parts[:2] != ["api", "tasks"] or not (
            parts[2].isascii() and parts[2].isdecimal() and len(parts[2]) <= 12
        ):
            self.send_json({"error": "not_found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 131072:
                raise ValueError("Invalid body")
            expected, changes = decode_edit(json.loads(self.rfile.read(length)))
        except ValueError:
            self.send_json({"error": "invalid_edit"}, 400)
            return
        if DEMO:
            from demo import demo_save
            save = demo_save
        else:
            save = save_task
        emails = board()["_assignees"]
        with lock:
            _, error = guarded(lambda: save(int(parts[2]), expected, changes, emails))
            expires = 0
        if error:
            status = {"edit_conflict": 409, "not_owner": 403, "http_403": 403,
                      "noco_expired": 401, "http_401": 401}.get(error, 502)
            self.send_json({"error": error}, status)
        else:
            self.send_json({"saved": True})

    def do_POST(self):
        if urlsplit(self.path).path == "/api/setup":
            self.setup_post()
            return
        self.task_post()

    def setup_post(self):
        if not config.SETUP or not self.allowed_host() or self.headers.get("Origin") != f'http://{self.headers.get("Host")}':
            self.send_json({"error": "invalid_origin"}, 403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 8192:
                raise ValueError("Invalid request.")
            setup_page.save(json.loads(self.rfile.read(length)))
        except (ValueError, KeyError, TypeError) as error:
            self.send_json({"error": str(error) or "Invalid request."}, 400)
            return
        except (OSError, SourceError):
            self.send_json({"error": "NocoDB could not be reached. Check the address and try again."}, 502)
            return
        self.send_json({"saved": True})
        threading.Timer(0.4, restart).start()

    def task_post(self):
        if not self.allowed_host() or self.headers.get("Origin") != f'http://{self.headers.get("Host")}':
            self.send_json({"error": "invalid_origin"}, 403)
            return
        if urlsplit(self.path).path != "/api/tasks":
            self.send_json({"error": "not_found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= 65536:
                raise ValueError("Invalid body")
            result = create_task(json.loads(self.rfile.read(length)))
        except ValueError:
            self.send_json({"error": "invalid_task"}, 400)
        except SourceError as error:
            self.send_json({"error": str(error)}, 401 if str(error) == "noco_expired" else 502)
        except NORMAL_ERRORS:
            self.send_json({"error": "create_unconfirmed"}, 502)
        else:
            self.send_json(result, 201)


def restart():
    """Reloads the settings the setup page saved by starting this process again on the same port."""
    os.execv(sys.executable, [sys.executable, *sys.argv])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=int(os.environ.get("NOCOBOARD_PORT", "47330")))
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        parser.exit(1, "The loopback port is unavailable. Try --port 47331.\n")
    with server:
        print(f"Task board: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
