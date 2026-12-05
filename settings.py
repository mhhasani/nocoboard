"""Local deployment settings. Source credentials are supplied separately."""

import json
import os
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
CONFIG_DIR = Path.home() / ".config"
DEFAULT_FIELDS = {
    key: key for key in ("Id", "Name", "Status", "Priority", "Type", "Doc URL", "Owner",
                        "Start Date", "End Date", "Parent Tasks", "Description", "Sprint",
                        "Last modified time")
}
DEMO = os.environ.get("TASK_BOARD_DEMO") == "1"
USER_CONFIG = CONFIG_DIR / "nocoboard" / "board.toml"
SETUP = False  # True until a NocoDB table is chosen on the first-run setup page.
TABLE_KEYS = ("workspace_id", "base_id", "table_id")
DEMO_SETTINGS = {
    "team_name": os.environ.get("TASK_BOARD_DEMO_NAME", "Demo workspace"), "brand": "plain",
    "timezone": "UTC", "noco_url": "https://example.invalid", "workspace_id": "demo",
    "base_id": "demo", "table_id": "tasks", "team_view_id": "team",
    "my_email": "alex@example.invalid", "issue_key_pattern": r"\bDEMO-\d+\b",
    "fields": {"Teams": "Teams"}, "create_teams": {"Studio": 1, "Platform": 2},
}


def setup_settings(noco_url):
    """Placeholders that let the server start and show the setup page before a table is chosen."""
    return {"noco_url": noco_url or "https://nocodb.invalid", "workspace_id": "setup", "base_id": "setup",
            "table_id": "setup", "timezone": "UTC", "mcp_server_name": "nocodb", "fields": {},
            "issue_key_pattern": r"(?!)"}


def toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def write_user_config(values):
    """Saves the setup page's answers to ~/.config/nocoboard/board.toml."""
    lines = ["# Written by the NocoBoard setup page. Edit freely; see team.example.toml for every option.", ""]
    tables = {key: value for key, value in values.items() if isinstance(value, dict)}
    lines += [f"{key} = {toml_value(value)}" for key, value in values.items() if key not in tables]
    for name, table in tables.items():
        lines += ["", f"[{name}]"] + [f"{toml_value(key)} = {toml_value(value)}" for key, value in table.items()]
    USER_CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = USER_CONFIG.with_suffix(".tmp")
    temp.write_text("\n".join(lines) + "\n")
    os.replace(temp, USER_CONFIG)



def https_origin(value):
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or (
        parsed.path not in ("", "/") or parsed.query or parsed.fragment
    ):
        raise ValueError("An HTTPS source origin is required.")
    return parsed.geturl().rstrip("/")


def load():
    global SETUP
    path = os.environ.get("TASK_BOARD_CONFIG")
    local = HERE / "local-team.toml"
    custom = (Path(path).expanduser().resolve() if path else local if local.is_file()
              else USER_CONFIG if USER_CONFIG.is_file() else None)
    saved = tomllib.loads(custom.read_text()) if custom and not DEMO else {}
    if not DEMO and not all(isinstance(saved.get(key), str) and saved[key].strip() for key in TABLE_KEYS):
        if path:
            raise SystemExit(f"{path} must set noco_url, workspace_id, base_id and table_id.")
        SETUP = True
        return setup_settings(https_origin(saved["noco_url"]) if saved.get("noco_url") else None)
    if DEMO:
        settings = dict(DEMO_SETTINGS)
    elif custom:
        settings = saved
        for key in ("workspace_id", "base_id", "table_id", "noco_url"):
            if not isinstance(settings.get(key), str) or not settings[key].strip():
                raise ValueError(f'Task board config requires "{key}".')
        settings.setdefault("brand", "plain")
        settings.setdefault("timezone", "UTC")
        settings.setdefault("mcp_server_name", "nocodb")
        settings.setdefault("issue_key_pattern", r"\b[A-Z][A-Z0-9]+-\d+\b")
        for key in ("links_file", "noco_token_file", "logo", "background"):
            if settings.get(key):
                settings[key] = str(custom.parent / Path(settings[key]).expanduser())
    else:
        raise SystemExit("Set TASK_BOARD_CONFIG to a team TOML or run ./start.sh --demo.")
    settings["noco_url"] = https_origin(settings["noco_url"])
    ZoneInfo(settings["timezone"])
    for key in ("workspace_id", "base_id", "table_id", "team_view_id"):
        if not re.fullmatch(r"[a-zA-Z0-9_-]*" if key == "team_view_id" else r"[a-zA-Z0-9_-]+", settings.get(key) or ""):
            raise ValueError(f'Invalid "{key}".')
    if settings.get("my_email") and not re.fullmatch(r"[^\s,()@]+@[^\s,()@]+", settings["my_email"]):
        raise ValueError("Invalid my_email.")
    settings["fields"] = DEFAULT_FIELDS | settings.get("fields", {})
    if any(not isinstance(value, str) for value in settings["fields"].values()):
        raise ValueError("Field names must be strings. Use an empty name to omit optional fields.")
    if any(not settings["fields"][key] for key in ("Id", "Name", "Status", "Owner")):
        raise ValueError("The Id, Name, Status and Owner fields are required.")
    if len(set(filter(None, settings["fields"].values()))) != sum(map(bool, settings["fields"].values())):
        raise ValueError("Field names must be unique.")
    if any(not isinstance(value, (int, str)) or not str(value).strip()
           for value in settings.get("create_teams", {}).values()):
        raise ValueError("Team destinations must be NocoDB record IDs.")
    if gitlab := settings.get("gitlab"):
        gitlab["url"] = https_origin(gitlab["url"])
        if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", gitlab["project"]) or int(gitlab["author_id"]) <= 0:
            raise ValueError("Invalid GitLab project or author.")
        for key in ("checkout", "token_file"):
            if custom and gitlab.get(key):
                gitlab[key] = str(custom.parent / Path(gitlab[key]).expanduser())
    return settings


SETTINGS = load()
