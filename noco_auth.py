"""Signs the board in to NocoDB with each person's own OAuth consent (PKCE, dynamic client registration).

Tokens are stored per NocoDB host in ~/.config/nocoboard/ with mode 600 and never reach the browser.
"""

import base64
import hashlib
import json
import os
import secrets
import threading
import time
from functools import lru_cache
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from settings import CONFIG_DIR, SETTINGS

NOCO = SETTINGS["noco_url"]
STORE = CONFIG_DIR / "nocoboard" / f"auth-{urlsplit(NOCO).hostname}.json"
PENDING = {}
LOCK = threading.Lock()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


HTTP = build_opener(NoRedirect())


def post(url, payload, *, form):
    body = urlencode(payload).encode() if form else json.dumps(payload).encode()
    kind = "application/x-www-form-urlencoded" if form else "application/json"
    request = Request(url, data=body, method="POST", headers={"Content-Type": kind, "Accept": "application/json"})
    with HTTP.open(request, timeout=10) as response:
        return json.load(response)


@lru_cache(maxsize=1)
def metadata():
    with HTTP.open(Request(NOCO + "/.well-known/oauth-authorization-server"), timeout=10) as response:
        data = json.load(response)
    keys = ("authorization_endpoint", "token_endpoint", "registration_endpoint")
    if any(not str(data.get(key, "")).startswith(NOCO + "/") for key in keys):
        raise ValueError("NocoDB OAuth endpoints are not on the configured host")
    return data


def load():
    try:
        return json.loads(STORE.read_text())
    except (OSError, ValueError):
        return {}


def save(data):
    STORE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = STORE.with_suffix(".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as file:
        json.dump(data, file)
    os.replace(temp, STORE)


def keep_token(data, response, client):
    data["token"] = {
        "client_id": client, "access_token": response["access_token"],
        "refresh_token": response.get("refresh_token") or data.get("token", {}).get("refresh_token"),
        "expires_at": time.time() + int(response.get("expires_in") or 3600),
    }
    save(data)
    return data["token"]["access_token"]


def start(redirect_uri):
    """Returns the NocoDB consent URL; registers this board as an OAuth client on first use."""
    meta = metadata()
    with LOCK:
        data = load()
        client = data.get("clients", {}).get(redirect_uri)
        if not client:
            client = post(meta["registration_endpoint"], {
                "client_name": "Task Board (local)", "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }, form=False)["client_id"]
            data.setdefault("clients", {})[redirect_uri] = client
            save(data)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    now = time.time()
    for key in [key for key, value in PENDING.items() if value[3] < now - 600]:
        PENDING.pop(key, None)
    PENDING[state] = (verifier, redirect_uri, client, now)
    return meta["authorization_endpoint"] + "?" + urlencode({
        "response_type": "code", "client_id": client, "redirect_uri": redirect_uri, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256", "resource": NOCO + "/mcp",
    })


def finish(code, state):
    verifier, redirect_uri, client, created = PENDING.pop(state, (None,) * 4)
    if not verifier or created < time.time() - 600 or not code:
        raise ValueError("The sign-in link expired. Start again.")
    response = post(metadata()["token_endpoint"], {
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
        "client_id": client, "code_verifier": verifier, "resource": NOCO + "/mcp",
    }, form=True)
    with LOCK:
        keep_token(load(), response, client)


def access_token():
    """The stored access token, refreshed when it is about to expire; empty when not signed in."""
    with LOCK:
        data = load()
        token = data.get("token") or {}
        if not token.get("access_token"):
            return ""
        if token.get("expires_at", 0) > time.time() + 60:
            return token["access_token"]
        if not token.get("refresh_token"):
            return ""
        try:
            response = post(metadata()["token_endpoint"], {
                "grant_type": "refresh_token", "refresh_token": token["refresh_token"],
                "client_id": token["client_id"], "resource": NOCO + "/mcp",
            }, form=True)
        except (OSError, ValueError):
            return ""
        return keep_token(data, response, token["client_id"])


def sign_out():
    with LOCK:
        data = load()
        if data.pop("token", None) is not None:
            save(data)
