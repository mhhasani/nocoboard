"""First-run setup: NocoDB address, sign-in, then the table to show. Answers go to ~/.config/nocoboard/board.toml."""

import json
import re
from urllib.request import Request

import settings as config
from settings import DEFAULT_FIELDS, SETTINGS, https_origin
from sources import HTTP, NocoMCP, SourceError, noco_oauth_token

PLACEHOLDER = "https://nocodb.invalid"


def connected_url():
    return "" if SETTINGS["noco_url"] == PLACEHOLDER else SETTINGS["noco_url"]


def client():
    token = noco_oauth_token()
    return NocoMCP(token) if token else None


def state():
    """What the setup page needs for its current step; table names only, never tokens."""
    url = connected_url()
    result = {"noco_url": url, "signed_in": False, "tables": [], "error": None}
    if not url:
        return result
    try:
        mcp = client()
        if not mcp:
            return result
        result["signed_in"] = True
        result["user"] = mcp.call_any("whoami", {})["user"].get("email")
        for workspace in mcp.call_any("listWorkspaces", {}).get("list", []):
            bases = mcp.call_any("listBases", {"workspaceId": workspace["id"]})
            for base in bases.get("list", []) if isinstance(bases, dict) else bases:
                tables = mcp.call_any("getTablesList", {"baseId": base["id"]}).get("list", [])
                result["tables"] += [{"workspace_id": workspace["id"], "base_id": base["id"], "table_id": table["id"],
                                      "workspace": workspace.get("title") or "", "base": base.get("title") or "",
                                      "table": table.get("title") or ""} for table in tables]
    except (OSError, ValueError, KeyError, SourceError):
        result["error"] = "NocoDB did not answer. Sign in again or check the address."
        result["signed_in"] = False
    return result


def pick(fields, *, types, names=(), default=None):
    """The first field of one of these types, preferring the usual names."""
    candidates = [field for field in fields if field.get("type") in types]
    for name in names:
        for field in candidates:
            if field["title"].strip().lower() == name:
                return field
    return default if default is not None else (candidates[0] if candidates and not names else None)


def guess(choices, pattern):
    return [choice for choice in choices if re.search(pattern, choice, re.I)]


def save(body):
    if "noco_url" in body and not str(body["noco_url"]).strip():
        config.write_user_config({})
        return
    if "noco_url" in body:
        url = https_origin(str(body["noco_url"]).strip())
        with HTTP.open(Request(url + "/.well-known/oauth-authorization-server"), timeout=10) as response:
            if "authorization_endpoint" not in json.load(response):
                raise ValueError("That address does not look like a NocoDB server with sign-in support.")
        config.write_user_config({"noco_url": url})
        return
    choice = body["table"]
    ids = {key: str(choice[key]) for key in ("workspace_id", "base_id", "table_id")}
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in ids.values()):
        raise ValueError("Invalid table.")
    mcp = client()
    if not mcp:
        raise ValueError("Sign in to NocoDB first.")
    schema = mcp.call_any("getTableSchema", {"baseId": ids["base_id"], "tableId": ids["table_id"]})
    fields = [field for field in schema.get("fields", []) if field.get("title")]
    by_id = {field.get("id"): field for field in fields}
    found = {
        "Id": pick(fields, types={"ID"}),
        "Name": by_id.get(schema.get("display_field_id")) or pick(fields, types={"SingleLineText"}, names=("name", "title", "task")),
        "Status": pick(fields, types={"SingleSelect"}, names=("status", "state", "stage")) or pick(fields, types={"SingleSelect"}),
        "Owner": pick(fields, types={"User"}, names=("owner", "assignee", "assigned to", "assignees")) or pick(fields, types={"User"}),
        "Priority": pick(fields, types={"SingleSelect"}, names=("priority",)),
        "Type": pick(fields, types={"MultiSelect", "SingleSelect"}, names=("type", "kind")),
        "Doc URL": pick(fields, types={"URL"}, names=("doc url", "url", "link")),
        "Start Date": pick(fields, types={"Date", "DateTime"}, names=("start date", "start")),
        "End Date": pick(fields, types={"Date", "DateTime"}, names=("end date", "due date", "due", "deadline", "end")),
        "Parent Tasks": next((field for field in fields if field.get("type") == "LinkToAnotherRecord"
                              and (field.get("options") or {}).get("related_table_id") == ids["table_id"]), None),
        "Description": pick(fields, types={"LongText", "RichText"}, names=("description", "notes", "details")),
        "Sprint": pick(fields, types={"SingleSelect"}, names=("sprint", "iteration", "cycle")),
        "Last modified time": pick(fields, types={"LastModifiedTime"}),
        "Teams": pick(fields, types={"LinkToAnotherRecord"}, names=("teams", "team")),
    }
    missing = [key for key in ("Id", "Name", "Status", "Owner") if not found[key]]
    if missing:
        raise ValueError("This table needs " + ", ".join(missing) + " (Owner must be a User field). "
                         "Pick another table or add the fields in NocoDB.")
    statuses = [c["title"] for c in (found["Status"].get("options") or {}).get("choices", []) if c.get("title")]
    done = guess(statuses, r"done|released|closed|complete|finished|resolved|shipped") or statuses[-1:]
    values = {
        "noco_url": SETTINGS["noco_url"], **ids,
        "timezone": str(body.get("timezone") or "UTC"),
        "statuses": statuses, "done_statuses": done,
        "review_statuses": guess(statuses, r"review"), "qa_statuses": guess(statuses, r"\bqa\b|test"),
        "fields": {key: (found[key]["title"] if found.get(key) else "") for key in (*DEFAULT_FIELDS, "Teams")},
    }
    from zoneinfo import ZoneInfo
    ZoneInfo(values["timezone"])
    config.write_user_config(values)
