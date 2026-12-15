"""NocoDB task access and read-only GitLab access."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

import noco_auth
from settings import CONFIG_DIR as CONFIG, SETTINGS

NOCO = SETTINGS["noco_url"]
MCP_URL = NOCO + "/mcp"
RECORD_SCOPE = {"baseId": SETTINGS["base_id"], "tableId": SETTINGS["table_id"]}
IDENTITY = {"email": (SETTINGS.get("my_email") or "").strip().lower()}
EDITABLE_FIELDS = ("Name", "Status", "Priority", "Start Date", "End Date", "Description", "Parent Tasks", "Owner", "Sprint")
WORKSPACE = SETTINGS["workspace_id"]
TEAM_VIEW = SETTINGS.get("team_view_id") or ""
TEAMS = {"create": dict(SETTINGS.get("create_teams") or {})}
GITLAB = SETTINGS.get("gitlab")
GIT_HOST = GITLAB["url"] if GITLAB else ""
PROJECT_URL = GIT_HOST + "/" + GITLAB["project"] if GITLAB else ""
MR_API = GIT_HOST + "/api/v4/projects/" + quote(GITLAB["project"], safe="") + "/merge_requests" if GITLAB else ""
REPO = GITLAB.get("checkout") if GITLAB else None
RELEASE_PATTERNS = tuple(re.compile(value) for value in (GITLAB or {}).get("release_tags", []))
FIELD_NAMES = SETTINGS["fields"]
FIELDS = list(filter(None, FIELD_NAMES.values()))
REQUIRED_FIELDS = ("Id", "Name", "Status", "Owner")
REPORTED_MISSING = set()
VALUE_MAPS = {"Status": SETTINGS.get("status_values", {}), "Priority": SETTINGS.get("priority_values", {})}
KEY = re.compile(SETTINGS["issue_key_pattern"], re.I)
MR_MARK = re.compile(r"(?<!\w)!(\d+)\b")
MR_LINK = re.compile(re.escape(PROJECT_URL) + r"/-/merge_requests/(\d+)\b" if GITLAB else r"(?!)")


class SourceError(Exception):
    """Carries a stable, safe message for the local UI."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


HTTP = build_opener(NoRedirect())


def get_json(url, headers, params=None):
    if params:
        url += "?" + urlencode(params)
    with HTTP.open(Request(url, headers={"Accept": "application/json"} | headers),
                   timeout=10) as response:
        return json.load(response), response.headers


def timestamp(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def claude_noco_session():
    path = Path.home() / ".claude/.credentials.json"
    try:
        entries = json.loads(path.read_text()).get("mcpOAuth", {}).values()
        return next((entry for entry in entries if entry.get("serverUrl") == MCP_URL), {})
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=1)
def refresh_claude_connector(minute):
    # Let the credential owner refresh and rotate its own OAuth tokens.
    try:
        subprocess.run(["claude", "mcp", "get", SETTINGS["mcp_server_name"]], cwd=Path(__file__).resolve().parent,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=7, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def noco_oauth_token():
    if token := os.environ.get("TASK_BOARD_NOCO_MCP_TOKEN") or noco_auth.access_token():
        return token
    entry = claude_noco_session()
    now = time.time() * 1000
    if entry.get("expiresAt", now + 1) <= now and entry.get("refreshToken"):
        refresh_claude_connector(int(now) // 60000)
        entry = claude_noco_session()
    return entry.get("accessToken", "") if entry.get("expiresAt", now + 1) > now else ""


class NocoMCP:
    TOOLS = {"queryRecords", "getRecord", "getTableSchema", "whoami"}

    def __init__(self, token):
        self.headers = {"Authorization": f"Bearer {token}",
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json"}
        self.serial = 0
        result = self.rpc("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "local-task-board", "version": "1.0"},
        })
        self.headers["MCP-Protocol-Version"] = result["protocolVersion"]
        self.rpc("notifications/initialized", {}, notification=True)

    def rpc(self, method, params, notification=False):
        self.serial += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            payload["id"] = self.serial
        request = Request(MCP_URL, headers=self.headers, data=json.dumps(payload).encode(),
                          method="POST")
        with HTTP.open(request, timeout=10) as response:
            if session := response.headers.get("Mcp-Session-Id"):
                self.headers["Mcp-Session-Id"] = session
            if notification:
                return None
            if response.headers.get_content_type() == "text/event-stream":
                data = []
                for line in response:
                    line = line.rstrip(b"\r\n")
                    if line.startswith(b"data:"):
                        data.append(line[5:].lstrip())
                    elif not line and data:
                        packet = json.loads(b"\n".join(data))
                        if packet.get("id") == self.serial:
                            break
                        data.clear()
                else:
                    raise SourceError("mcp_response")
            else:
                packet = json.load(response)
        if "result" not in packet:
            raise SourceError("mcp_response")
        return packet["result"]

    def read(self, name, **arguments):
        if name not in self.TOOLS:
            raise ValueError("Unsupported read tool")
        return self.call_tool(name, arguments)

    def update_task(self, iid, changes, emails):
        if not changes or changes.keys() - set(EDITABLE_FIELDS) or any(not FIELD_NAMES[key] for key in changes):
            raise ValueError("Unsupported task update")
        mapped = {FIELD_NAMES[key]: (int(value) if value else []) if key == "Parent Tasks"
                  else (",".join(emails[token] for token in value.split(",")) if value else None) if key == "Owner"
                  else VALUE_MAPS.get(key, {}).get(value, value) for key, value in changes.items()}
        return self.call_tool("updateRecords", {
            "records": [{"id": iid, "fields": mapped}], "returnFields": list(mapped),
        })

    def call_any(self, name, arguments):
        """A tool call without the configured table scope, for the setup page's workspace and table lists."""
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise SourceError("mcp_tool")
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])

    def call_tool(self, name, arguments):
        result = self.rpc("tools/call", {"name": name, "arguments": RECORD_SCOPE | arguments})
        if result.get("isError"):
            raise SourceError("mcp_tool")
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])


def mcp_rows(client, filter_=None, *, view_id=None):
    result = []
    page = 1
    options = {"fields": table_fields(), "pageSize": 100}
    if filter_:
        options["filter"] = filter_ | {"field": FIELD_NAMES[filter_["field"]]}
    if view_id:
        options["viewId"] = view_id
    while page:
        data = client.read("queryRecords", page=page, **options)
        result.extend(data["records"])
        next_page = data.get("next_page")
        if next_page and next_page <= page:
            raise SourceError("noco_pagination")
        page = next_page
    return [map_fields(row["fields"]) | {"Id": row["id"]} for row in result]


def map_fields(row):
    normalized = {key: row[source] for key, source in FIELD_NAMES.items() if source and source in row}
    for key, choices in VALUE_MAPS.items():
        if key in normalized:
            normalized[key] = {value: label for label, value in choices.items()}.get(normalized[key], normalized[key])
    return normalized


def task_owners(row):
    owners = row.get("Owner") or []
    if isinstance(owners, str):
        return [{"email": item} for item in re.split(r"[,;\s]+", owners) if item]
    if isinstance(owners, dict):
        return [owners]
    return [person if isinstance(person, dict) else {"email": person}
            for person in owners if isinstance(person, (dict, str))]


def owned(row):
    return any(str(person.get("email", "")).strip().lower() == owner() for person in task_owners(row))


def owner():
    """The signed-in person's email: my_email from the config, else what NocoDB says about the credential."""
    return IDENTITY["email"]


def team_rows(rows, mine):
    """Without a configured team view, the team is every task that shares a Teams link with my own tasks."""
    if not FIELD_NAMES.get("Teams"):
        return rows
    teams = {team["id"]: team["name"] for row in mine for team in task_teams(row)}
    if not SETTINGS.get("create_teams"):
        TEAMS["create"] = {name: int(key) if key.isdigit() else key for key, name in teams.items()}
    return [row for row in rows if teams.keys() & {team["id"] for team in task_teams(row)}]


def person_key(person):
    return str(person.get("id") or person.get("email") or "").strip().lower()


def person_token(person):
    """The opaque id the page uses for a person, so emails never reach the browser."""
    return hashlib.sha256(person_key(person).encode()).hexdigest()[:24] if person_key(person) else ""


@lru_cache(maxsize=2)
def table_schema(bucket):
    """The table's field definitions, read at most every 10 minutes."""
    token = noco_oauth_token()
    return NocoMCP(token).read("getTableSchema", includeSystem=True) if token else {}


def table_fields():
    """The mapped fields the table still has: NocoDB rejects a whole query that names a missing field."""
    titles = {item.get("title") for item in table_schema(int(time.time()) // 600).get("fields", [])}
    if not titles:
        return FIELDS
    missing = {key: name for key, name in FIELD_NAMES.items() if name and name not in titles}
    if missing.keys() & set(REQUIRED_FIELDS):
        raise SourceError("noco_fields")
    if new := set(missing.values()) - REPORTED_MISSING:
        REPORTED_MISSING.update(new)
        print("NocoBoard: skipping fields the table no longer has: " + ", ".join(sorted(new))
              + ". Map them under [fields] in the board config.", file=sys.stderr)
    return [name for name in FIELDS if name in titles]


def schema_field(field, bucket):
    return next((item for item in table_schema(bucket).get("fields", [])
                 if FIELD_NAMES.get(field) and item.get("title") == FIELD_NAMES[field]), {})


def select_choices(field, bucket):
    """Options of a single-select field as NocoDB defines them."""
    options = schema_field(field, bucket).get("options") or {}
    return tuple(choice["title"] for choice in options.get("choices", []) if choice.get("title"))


def multiple_owners(bucket):
    """Whether the Owner field takes several people (NocoDB's "allow multiple users")."""
    return bool((schema_field("Owner", bucket).get("options") or {}).get("allow_multiple_users"))

def task_teams(row):
    value = row.get("Teams")
    teams = value if isinstance(value, list) else [value]
    names = {str(record): title for title, record in (SETTINGS.get("create_teams") or {}).items()}
    return [{"id": str(team["id"]), "name": names.get(str(team["id"])) or
             next(iter((team.get("fields") or {}).values()), str(team["id"]))}
            for team in teams if isinstance(team, dict) and team.get("id") is not None]


def profile_photo(person):
    meta = person.get("meta")
    icon = meta.get("icon") if isinstance(meta, dict) else None
    value = icon.get("signedPath") if isinstance(icon, dict) else None
    if not isinstance(value, str):
        return None
    path = unquote(value).lstrip("/")
    if not path.startswith("dltemp/") or any(piece in {".", ".."} for piece in path.split("/")):
        return None
    if any(char in path for char in "\\?#\r\n"):
        return None
    return NOCO + "/" + value.lstrip("/")


photo_cache = {}


def collect_photos(result, load_record):
    photos = {}
    seen = set()
    now = time.time()
    for key in list(photo_cache):
        if photo_cache[key][0] <= now:
            del photo_cache[key]
    for iid, row in result["rows"].items():
        ids = {person_key(person) for person in task_owners(row)} - {""}
        if not ids - seen:
            continue
        people = task_owners(row)
        missing = {person_key(person) for person in people if
                   not profile_photo(person) and person_key(person) not in photo_cache} - seen - {""}
        if missing:
            try:
                people += task_owners(load_record(iid))
            except (OSError, ValueError, KeyError, SourceError):
                pass
            else:
                for key in missing:
                    photo_cache[key] = (now + 180, None)
        for person in people:
            key = person_key(person)
            if not key:
                continue
            if url := profile_photo(person):
                photo_cache[key] = (now + 180, url)
            elif key in photo_cache:
                url = photo_cache[key][1]
            if url and key in ids:
                photos[key] = url
        seen.update(ids)
    result["photos"] = photos
    return result


def parent_ids(row):
    value = row.get("Parent Tasks")
    entries = value if isinstance(value, list) else [value]
    return [int(str(key)) for entry in entries
            if isinstance(entry, dict) and
            (key := entry.get("id") or entry.get("Id")) and str(key).isdigit()]


def read_mcp_tasks(token):
    client = NocoMCP(token)
    if not IDENTITY["email"]:
        IDENTITY["email"] = str(client.read("whoami")["user"]["email"]).strip().lower()
    mine = mcp_rows(client, {"field": "Owner", "operator": "eq", "value": owner()})
    team = mcp_rows(client, view_id=TEAM_VIEW) if TEAM_VIEW else team_rows(mcp_rows(client), mine)
    result = collect_tasks(
        mine, team,
        lambda ids: mcp_rows(client, {"field": "Id", "operator": "in", "value": ids}),
        "mcp",
    )
    return collect_photos(result, lambda iid: map_fields(client.read("getRecord", recordId=iid)["fields"]))


def read_rest_tasks():
    token_file = SETTINGS.get("noco_token_file")
    token = os.environ.get("TASK_BOARD_NOCO_TOKEN") or (Path(token_file).read_text().strip() if token_file else "")
    if not token:
        raise SourceError("credentials")
    headers = {"xc-auth" if token.count(".") == 2 else "xc-token": token}
    if not IDENTITY["email"]:
        IDENTITY["email"] = str(get_json(NOCO + "/api/v1/auth/user/me", headers)[0]["email"]).strip().lower()
    url = NOCO + "/api/v2/tables/" + RECORD_SCOPE["tableId"] + "/records"

    def records(where=None, *, view_id=None):
        rows = []
        offset = 0
        while True:
            params = {"limit": 200, "offset": offset}
            if where:
                params["where"] = where
            if view_id:
                params["viewId"] = view_id
            data, _ = get_json(url, headers, params)
            chunk = data["list"]
            rows.extend(map_fields(row) for row in chunk)
            page = data.get("pageInfo", {})
            if not chunk or page.get("isLastPage") or "pageInfo" not in data and len(chunk) < 200:
                return rows
            offset += len(chunk)

    try:
        rows = records(f'({FIELD_NAMES["Owner"]},eq,{owner()})')
    except HTTPError as error:
        if error.code not in {400, 422}:
            raise
        rows = []
    if not any(map(owned, rows)):
        rows = records()
    team = records(view_id=TEAM_VIEW) if TEAM_VIEW else team_rows(records(), [row for row in rows if owned(row)])
    result = collect_tasks(rows, team, lambda ids: records(f'({FIELD_NAMES["Id"]},in,{",".join(map(str, ids))})'), "rest")
    return collect_photos(result, lambda iid: map_fields(get_json(f"{url}/{iid}", headers)[0]))


def collect_tasks(personal_rows, team_rows, get_parents, transport):
    team = {int(row["Id"]): row for row in team_rows}
    mine = {int(row["Id"]): row for row in (*personal_rows, *team_rows) if owned(row)}
    all_rows = team | mine
    needed = {parent for row in all_rows.values() for parent in parent_ids(row)} - all_rows.keys()
    while needed:
        batch = sorted(needed)[:50]
        needed.difference_update(batch)
        for row in get_parents(batch):
            key = int(row["Id"])
            if key not in all_rows:
                all_rows[key] = row
                needed.update(set(parent_ids(row)) - all_rows.keys())
    return {"rows": all_rows, "mine": set(mine), "team": set(team), "transport": transport}


def read_noco():
    mcp_error = None
    if token := noco_oauth_token():
        try:
            return read_mcp_tasks(token)
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError, SourceError) as error:
            mcp_error = error
    try:
        return read_rest_tasks()
    except (HTTPError, FileNotFoundError, SourceError) as rest_error:
        # An MCP failure other than a refused token is the real cause; the REST fallback token may simply be stale.
        if mcp_error is not None and not refused(mcp_error):
            raise mcp_error from None
        if refused(rest_error) or refused(mcp_error):
            raise SourceError("noco_expired") from None
        if isinstance(rest_error, FileNotFoundError):
            raise SourceError("credentials") from None
        raise


def refused(error):
    return isinstance(error, HTTPError) and error.code == 401


def comparable(key, fields):
    """A field's current value as the plain string the board sends back."""
    if key == "Parent Tasks":
        ids = parent_ids(fields)
        return str(ids[0]) if ids else ""
    if key == "Owner":
        return ",".join(sorted(filter(None, map(person_token, task_owners(fields)))))
    value = fields.get(key) or ""
    return value[:10] if key in ("Start Date", "End Date") else value


def save_task(iid, expected, changes, emails):
    token = noco_oauth_token()
    if not token:
        raise SourceError("noco_expired")
    client = NocoMCP(token)
    record = client.read("getRecord", recordId=iid, fields=[FIELD_NAMES[key] for key in ("Owner", *changes)])
    fields = map_fields(record["fields"])
    if SETTINGS.get("only_own_tasks") and not owned(fields):
        raise SourceError("not_owner")
    if any(comparable(key, fields) != (expected[key] or "") for key in changes):
        raise SourceError("edit_conflict")
    result = client.update_task(iid, changes, emails)
    fresh = map_fields(client.read("getRecord", recordId=iid, fields=[FIELD_NAMES[key] for key in changes])["fields"])
    if any(comparable(key, fresh) != (value or "") for key, value in changes.items()):
        raise SourceError("edit_unconfirmed")
    return result


def create_record(values, assignee):
    token = noco_oauth_token()
    if not token:
        raise SourceError("noco_expired")
    client = NocoMCP(token)
    fields = dict(SETTINGS.get("create_fields", {}))
    for key, value in values.items():
        if FIELD_NAMES.get(key) and value is not None:
            fields[FIELD_NAMES[key]] = VALUE_MAPS.get(key, {}).get(value, value)
    if assignee:
        fields[FIELD_NAMES["Owner"]] = assignee
    result = client.call_tool("createRecords", {
        "records": [{"fields": fields}], "returnFields": [FIELD_NAMES["Name"]],
    })
    records = result.get("records", []) if isinstance(result, dict) else result
    if not records or not isinstance(records[0], dict) or not str(records[0].get("id", "")).isdigit():
        raise SourceError("create_unconfirmed")
    return int(records[0]["id"])


def link_created_record(iid, field, target):
    token = noco_oauth_token()
    if not token:
        raise SourceError("noco_expired")
    return NocoMCP(token).call_tool("linkRecords", {
        "fieldId": field, "records": [{"id": iid, "links": [{"id": target}]}],
    })


def gitlab_headers():
    if token := os.environ.get("TASK_BOARD_GITLAB_TOKEN"):
        return {"PRIVATE-TOKEN": token}
    if token_file := GITLAB.get("token_file"):
        return {"PRIVATE-TOKEN": Path(token_file).read_text().strip()}
    config = (CONFIG / "glab-cli/config.yml").read_text()
    host = re.search(r"(?m)^( +)" + re.escape(GIT_HOST.removeprefix("https://")) + r":[ \t]*$", config)
    if host:
        indent = len(host[1])
        block = re.split(rf"(?m)^ {{0,{indent}}}\S", config[host.end():], maxsplit=1)[0]
        if token := re.search(r"(?m)^ +token:[ \t]*([^\n]+)", block):
            return {"PRIVATE-TOKEN": token[1].strip().strip("\"'")}
    raise SourceError("credentials")


def read_gitlab():
    if not GITLAB:
        return {}
    headers = gitlab_headers()
    rows = {}
    page = 1
    while page:
        batch, response = get_json(MR_API, headers, {
            "author_id": int(GITLAB["author_id"]), "per_page": 100, "order_by": "updated_at", "page": page,
        })
        rows.update((mr["iid"], mr) for mr in batch)
        header = response.get("X-Next-Page")
        page = int(header) if header else page + 1 if header is None and len(batch) == 100 else 0
    return rows


def related_mrs(mine, references):
    unseen = references - mine.keys()
    if not unseen:
        return {}
    headers = gitlab_headers()

    def read(iid):
        try:
            return get_json(f"{MR_API}/{iid}", headers)[0]
        except (HTTPError, URLError, TimeoutError, ValueError):
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        return {mr["iid"]: mr for mr in pool.map(read, sorted(unseen)) if mr}


def tags_for(sha):
    if not REPO or not RELEASE_PATTERNS or not sha or not re.fullmatch(r"[a-f0-9]{40,64}", sha):
        return ()
    result = subprocess.run(
        ["git", "-C", str(REPO), "tag", "--contains", sha, "--list"],
        text=True, capture_output=True, check=False, timeout=5,
        env=os.environ | {"GIT_OPTIONAL_LOCKS": "0"},
    )
    return tuple(tag for tag in result.stdout.splitlines()
                 if any(pattern.fullmatch(tag) for pattern in RELEASE_PATTERNS))


@lru_cache(maxsize=2048)
def release_cache(sha, minute):
    try:
        return tags_for(sha)
    except (OSError, subprocess.TimeoutExpired):
        return ()


@lru_cache(maxsize=2048)
def first_release(tags):
    if not tags:
        return None
    result = subprocess.run(["sort", "-V"], input="\n".join(tags), text=True,
                            capture_output=True, check=True, timeout=3)
    return result.stdout.splitlines()[0]


confirmed_tags = {}


def release_tag(mr, now):
    tags = set()
    for sha in (mr.get("squash_commit_sha"), mr.get("merge_commit_sha")):
        if sha:
            matches = confirmed_tags.get(sha) or release_cache(sha, int(now.timestamp()) // 60)
            if matches:
                confirmed_tags[sha] = matches
                tags.update(matches)
    return first_release(tuple(sorted(tags)))


def enrich_mrs(mrs, wanted, now):
    possible_checks = []
    projected = {}
    recent_cutoff = now - timedelta(days=60)
    stale_cutoff = now - timedelta(days=7)
    for iid, mr in mrs.items():
        updated = timestamp(mr.get("updated_at"))
        created = timestamp(mr.get("created_at"))
        opened = mr["state"] == "opened"
        if iid not in wanted and not opened and (not updated or updated < recent_cutoff):
            continue
        tag = release_tag(mr, now) if mr["state"] == "merged" else None
        is_old = opened and created and created <= stale_cutoff
        inactive = opened and updated and updated <= stale_cutoff
        conflicts = bool(mr.get("has_conflicts")) or mr.get("detailed_merge_status") == "conflict"
        awaiting = mr.get("detailed_merge_status") == "not_approved"
        stale = bool(inactive or is_old and (conflicts or awaiting))
        item = {
            "iid": iid, "title": mr["title"], "url": f"{PROJECT_URL}/-/merge_requests/{iid}",
            "state": mr["state"], "tag": tag, "draft": bool(mr.get("draft") or mr.get("work_in_progress")),
            "conflicts": conflicts, "awaiting": awaiting, "stale": stale,
            "created": mr.get("created_at"), "updated": mr.get("updated_at"),
            "merged": mr.get("merged_at"),
            "reviewers": [r.get("name") or r["username"] for r in mr.get("reviewers") or []],
        }
        projected[iid] = item
        if is_old and not stale:
            possible_checks.append(iid)

    if possible_checks:
        headers = gitlab_headers()

        def approved(iid):
            try:
                payload, _ = get_json(f"{MR_API}/{iid}/approvals", headers)
                return payload.get("approved") is False or (payload.get("approvals_left") or 0) > 0
            except (HTTPError, URLError, TimeoutError, ValueError):
                return False

        with ThreadPoolExecutor(max_workers=8) as pool:
            for iid, pending in zip(possible_checks, pool.map(approved, possible_checks)):
                if pending:
                    projected[iid]["awaiting"] = projected[iid]["stale"] = True
    return projected


def mr_index(mrs):
    index = defaultdict(set)
    for iid, mr in mrs.items():
        for field in ("title", "description", "source_branch"):
            for key in KEY.findall(mr.get(field) or ""):
                index[key.upper()].add(iid)
    return index


def task_url(iid):
    return f"{table_url()}?rowId={iid}"


def table_url():
    return f"{NOCO}/{WORKSPACE}/{RECORD_SCOPE['baseId']}/{RECORD_SCOPE['tableId']}"
