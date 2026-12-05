# Guide for AI agents

NocoBoard is a local web app: a Python 3.11+ standard-library server (`board.py`) that serves one HTML file
(`index.html`) and talks to NocoDB through NocoDB's MCP endpoint (`<noco_url>/mcp`, JSON-RPC over HTTP) with
the user's own OAuth token. No packages, no build step, no database.

## Setting it up for a user

1. Check Python: `python3 -c 'import sys; print(sys.version_info >= (3, 11))'`. On Ubuntu 22.04 install
   `python3.11` with apt (ask the user; it needs sudo).
2. Install:
   - Linux desktop: `./install.sh` from the repository (no root). It copies the app to
     `~/.local/share/nocoboard/app`, adds an app-menu entry, a `nocoboard` command in `~/.local/bin` and a
     `systemd --user` service on port 47330 (`NOCOBOARD_PORT` changes it).
   - Elsewhere: `python3 board.py --port 47330` (keep it running in the background).
3. Open `http://127.0.0.1:47330`. The setup page asks for the NocoDB address, then the user clicks
   **Connect NocoDB** and approves access on NocoDB. **Leave sign-in and consent to the user**: never type
   their password, approve the consent screen, or copy tokens from other tools into the board.
4. The user picks their task table; the board detects fields and writes `~/.config/nocoboard/board.toml`,
   then restarts itself.

Port busy: `--port 47331`. Status and logs: `nocoboard status`, `nocoboard logs`
(or `journalctl --user -u nocoboard`).

## Rules when changing code

- Standard library only in Python; vanilla JS/CSS in `index.html`; nothing loaded from a CDN at runtime
  (vendored files live in `vendor/` and `fonts/`).
- The server must bind to `127.0.0.1` only. Every write endpoint checks `Host` and `Origin`.
- Tokens and emails never go to the browser. People are referred to by `person_token` (a hash).
- Writes go through `save_task` / `create_record` in `sources.py`: send the values the user saw as
  `expected`, refuse on mismatch (`edit_conflict`) and read the record back after writing (`edit_unconfirmed`).
- Never write to a real NocoDB table to test. Use demo mode: `TASK_BOARD_DEMO=1 python3 board.py --port 47331`
  keeps data in memory and needs no network.
- UI strings live in the `I18N` object in `index.html` (`en` and `fa`); add both. Text that may be Persian
  gets `dir="auto"`.
- Keep personal or company settings out of git: `local-team.toml` and `brand/` are ignored.

## Checks

```sh
python3 -m py_compile *.py                    # syntax
sh -n install.sh nocoboard start.sh           # shell syntax
TASK_BOARD_DEMO=1 python3 -B board.py --port 47331 &
curl -s http://127.0.0.1:47331/api/board | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d["tasks"]), d["errors"])'
```

Expect `16 {}`. Then open the page and click through the view you changed (Board, Stories, Table, Calendar,
card dialog) in English and Persian. There is no automated UI test suite.

## Where things are

- `settings.py`: config lookup (`TASK_BOARD_CONFIG` → `local-team.toml` → `~/.config/nocoboard/board.toml`
  → setup mode), field-name mapping (`[fields]`), demo settings.
- `board.py`: `snapshot()` builds everything the page shows (tasks, people, sprints, warnings); `board()`
  caches it for 60 s; `Handler` serves files, `/api/board`, `PATCH /api/tasks/<id>`, `POST /api/tasks`,
  `/auth/login`, `/auth/callback`, `/api/setup`.
- `sources.py`: `read_noco()` (MCP, REST fallback), `save_task`, `create_record`, `owner()` (signed-in email),
  `team_rows()` (team from shared Teams links), `table_schema()` (sprint options, multi-user owner).
- `noco_auth.py`: OAuth discovery, client registration, code exchange, refresh; token file per host.
- `setup_page.py` + `setup.html`: setup steps and field detection.
- `index.html`: state `S`, `ingest()`, `renderBoard/Stories/Table/Calendar`, `openCard`, `editField`,
  `patch`, `moveTask`, `reschedule`.
