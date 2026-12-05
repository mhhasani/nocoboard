# NocoBoard

A fast, good-looking board for the tasks you keep in [NocoDB](https://nocodb.com): Trello-style lists, a story
view, a sortable table and a calendar, with full editing, so day-to-day work no longer needs the NocoDB grid.
It runs on your own computer, signs in with your own NocoDB account and works with any task table.

![Board](docs/screenshots/board.jpg)

| Card with Markdown and LaTeX | Calendar with sprints | Persian, right-to-left, dark |
| --- | --- | --- |
| ![Card](docs/screenshots/card.jpg) | ![Calendar](docs/screenshots/calendar.jpg) | ![Persian](docs/screenshots/board-persian-dark.jpg) |

## Features

- **Board**: one list per status; drag cards between lists (with Undo) or within a list; quick add; card
  labels and covers by story; keyboard shortcuts (`?` shows them).
- **Card**: edit title, status, priority, start and due dates, story (parent task), people, sprint and the
  description. Descriptions are Markdown with LaTeX (`$x^2$`, `$$…$$`), with a split live preview and a
  full-screen editor (`F11`). A personal checklist per card stays in your browser.
- **Stories, Table, Calendar**: stories as swimlanes; a sortable table with owners and sprints; a month calendar
  with Jalali dates, sprint bands, drag-to-reschedule and an overdue / coming-up list.
- **Sprints**: pick a sprint at the top and every view shows only its tasks; the current sprint is found
  from task dates.
- **Teams and people**: "My tasks", the whole team (people who share a Teams link with you, or a NocoDB view),
  or one person. Several people per task when the NocoDB user field allows it.
- **Mixed-direction text**: every line picks its own direction, so Persian and English stay readable.
  English or Persian interface, light or dark theme, five backgrounds.
- **Safe writes**: the board changes NocoDB only when you edit; each write is checked against the values you
  saw (another person's change is never overwritten) and read back to confirm it landed.

## Install

Needs Python 3.11+ only (no packages). On Ubuntu 24.04 that is already installed; on 22.04 run
`sudo apt install python3.11`.

**Ubuntu / Linux desktop** (adds NocoBoard to the app menu, starts it at login, adds a `nocoboard` command):

```sh
curl -fsSL https://raw.githubusercontent.com/mhhasani/nocoboard/main/install.sh | sh
```

or from a clone: `./install.sh`. Then open **NocoBoard** from the app menu (or run `nocoboard open`).
`nocoboard update` installs the latest version (from your clone, after `git pull`, or from GitHub).
`nocoboard status | logs | restart | stop | demo | uninstall [--purge]` manage it. Only one app window is
open at a time.

**Any OS, no install**: `python3 board.py` and open <http://127.0.0.1:47330>.

**Try it without NocoDB**: `./start.sh --demo` (fake data in memory, nothing is sent anywhere).

## First run

The setup page asks three things:

1. Your NocoDB address (`https://…`).
2. **Connect NocoDB**: you sign in on NocoDB and approve access. The board registers itself as an OAuth client
   (PKCE) and keeps the token in `~/.config/nocoboard/` (mode 600) on your computer only.
3. The table that holds your tasks. The board finds the fields itself: a title, a Status single-select and an
   Owner user field are required; priority, dates, a parent-task link (stories), sprint, teams and a
   description are used when present. Statuses become the board's lists in NocoDB's order.

Answers are saved to `~/.config/nocoboard/board.toml`. Your email comes from NocoDB and your team from the
Teams links on your own tasks.

## Configuration (optional)

Everything works without a config file. To fine-tune (field names, which statuses count as done, a team
view, your logo, a background photo, owner-only editing, GitLab merge-request status), copy
`team.example.toml` to `local-team.toml` (git-ignored) or edit `~/.config/nocoboard/board.toml`.
Order of lookup: `TASK_BOARD_CONFIG`, `./local-team.toml`, `~/.config/nocoboard/board.toml`, setup page.

## Privacy and security

- The server listens on `127.0.0.1` only and checks the `Host` and `Origin` of every request.
- Tokens never reach the browser; people are identified in the page by opaque ids, not emails.
- What NocoDB lets your account do is what the board can do; `only_own_tasks = true` narrows edits to your
  own tasks.

## Project layout

| File | Role |
| --- | --- |
| `board.py` | HTTP server, snapshot of tasks, edit/create endpoints, sign-in routes |
| `sources.py` | NocoDB (MCP over HTTP) and optional GitLab readers and writers |
| `noco_auth.py` | OAuth sign-in with NocoDB (dynamic client registration + PKCE) |
| `settings.py` | config lookup, validation, setup mode |
| `setup_page.py`, `setup.html` | first-run setup |
| `index.html` | the whole interface (vanilla JS/CSS, no build step) |
| `demo.py` | demo data |
| `install.sh`, `nocoboard` | Linux installer and launcher |
| `vendor/`, `fonts/` | markdown-it, KaTeX, Geist and Vazirmatn, with their licenses |

See [AGENTS.md](AGENTS.md) for a guide aimed at AI coding agents (setup on someone's machine, checks, internals).
