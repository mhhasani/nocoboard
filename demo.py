"""Synthetic preview data. Live connectors are never needed in demo mode."""

from datetime import datetime, timedelta, timezone

PEOPLE = [
    {"id": "alex", "display_name": "Alex Chen", "email": "alex@example.invalid"},
    {"id": "mina", "display_name": "مینا رضایی", "email": "mina@example.invalid"},
    {"id": "sam", "display_name": "Sam Rivera", "email": "sam@example.invalid"},
    {"id": "dara", "display_name": "دارا کیانی", "email": "dara@example.invalid"},
]

LATEX = (
    "## هدف\n\nزمان پاسخ صفحهٔ سفارش‌ها را پایین بیاوریم. Target: $p_{95} < 200\\,\\mathrm{ms}$ on the orders page.\n\n"
    "نرخ خطا را این‌طور حساب می‌کنیم:\n\n$$\\text{error rate} = \\frac{\\sum_i e_i}{\\sum_i r_i} \\times 100$$\n\n"
    "- [x] اندازه‌گیری وضعیت فعلی با Grafana\n- [ ] Add an index on `orders(created_at)`\n- [ ] مقایسهٔ قبل و بعد از release\n\n"
    "> Note: keep the old endpoint until the mobile app moves to v2."
)

# (title, status, owner index or None, parent story id, due in days, priority, MR ids, description)
SPECS = [
    ("Checkout redesign", "In Progress", 0, None, 12, "Medium", [], "Epic: a calmer, faster checkout."),
    ("بهبود عملکرد پنل ادمین", "In Progress", 0, None, 20, "High", [], "استوری بهبود سرعت صفحه‌های پرکاربرد ادمین."),
    ("Observability rollout", "QA", 2, None, 8, "Low", [], "Dashboards and alerts for every service."),
    ("Mobile onboarding", "Backlog", 1, None, 30, "Low", [], "First-run experience on mobile."),
    ("Speed up the orders list: p95 under 200 ms", "In Progress", 0, 2, 1, "High", [9101, 9107], LATEX),
    ("بازطراحی صفحهٔ پرداخت با Stripe-like steps", "Wait for Review", 0, 1, 3, "Medium", [9120], "مراحل پرداخت در سه گام؛ copy و آیکون‌ها از تیم دیزاین."),
    ("Write the release checklist", "Pending", 0, 3, -2, "Medium", [], "منتظر تأیید تیم SRE برای زمان release."),
    ("نمایش وضعیت سفارش به‌صورت زنده (WebSocket)", "Backlog", 0, 2, 9, "Low", [], ""),
    ("Fix rounding in fee preview: $\\lfloor x \\cdot 10^4 \\rfloor / 10^4$", "QA", 0, 1, 2, "High", [9088], "Fee preview showed `0.0001` too much for some pairs."),
    ("کش کردن نتیجهٔ گزارش‌های سنگین", "Done", 0, 2, -3, "Low", [9050], "Redis cache with a 60 s TTL."),
    ("Publish design tokens", "Released", 1, 1, -6, "Low", [9012], ""),
    ("Empty states for every list", "Not Started", 0, 4, 14, "Low", [], ""),
    ("Alert when the queue backlog grows", "In Progress", 2, 3, 4, "Medium", [9131], ""),
    ("ترجمهٔ متن‌های خطا به فارسی روان", "Wait for Review", 3, 4, 5, "Low", [9140], "متن‌ها با تیم پشتیبانی بازبینی شد."),
    ("Audit accessible form labels", "Backlog", None, 1, None, "Low", [], ""),
    ("Load test the new search API", "Not Started", 3, 2, 10, "Medium", [], ""),
]

DEMO_MRS = {
    9101: ("perf(orders): add a covering index for the orders list", "opened", None, False, False, False, 1),
    9107: ("perf(orders): stream the CSV export", "opened", None, True, False, False, 0),
    9120: ("feat(checkout): three-step payment flow", "opened", None, False, True, True, 9),
    9088: ("fix(fees): round the preview the same way as settlement", "merged", None, False, False, False, 2),
    9050: ("perf(reports): cache heavy report queries", "merged", "core/r501", False, False, False, 5),
    9012: ("feat(design): publish tokens as CSS variables", "merged", "core/r498", False, False, False, 9),
    9131: ("feat(alerts): queue backlog alert", "opened", None, False, False, False, 1),
    9140: ("i18n: friendlier Persian error messages", "opened", None, False, False, False, 2),
}


def build_demo():
    now = datetime.now(timezone.utc)
    day = now.date()
    rows, mine = {}, set()
    for iid, (title, state, person, parent, due, priority, mrs, description) in enumerate(SPECS, 1):
        sprint = None if due is None or iid <= 4 else "Q3-01" if due < 0 else "Q3-02" if due <= 7 else "Q3-03"
        rows[iid] = {
            "Id": iid, "Name": title, "Status": state, "Priority": priority,
            "Type": "Epic" if iid <= 4 else "Task",
            "Owner": [] if person is None else [PEOPLE[person]] + ([PEOPLE[1]] if iid in (5, 6) else []),
            "Teams": [{"id": 1}],
            "Sprint": sprint,
            "Start Date": (day + timedelta(days={"Q3-01": -17, "Q3-02": -3, "Q3-03": 8}.get(sprint, -3))).isoformat(),
            "End Date": (day + timedelta(days=due)).isoformat() if due is not None else None,
            "Parent Tasks": {"id": parent} if parent else None, "Last modified time": now.isoformat(),
            "Description": description or None, "_mrs": mrs,
        }
        if person == 0:
            mine.add(iid)
    return {"rows": rows, "mine": mine, "team": set(rows), "photos": {}, "transport": "demo"}


def demo_mrs(now):
    result = {}
    for iid, (title, state, tag, draft, conflicts, stale, age) in DEMO_MRS.items():
        when = (now - timedelta(days=age)).isoformat()
        result[iid] = {"iid": iid, "title": title, "url": f"https://gitlab.example.invalid/demo/-/merge_requests/{iid}",
                       "state": state, "tag": tag, "draft": draft, "conflicts": conflicts, "awaiting": False,
                       "stale": stale, "created": when, "updated": when, "merged": when if state == "merged" else None,
                       "reviewers": ["Sam Rivera", "مینا رضایی"]}
    return result


ROWS = None
MINE = set()


def demo_tasks():
    """Keep one in-memory copy so demo edits survive refreshes; nothing leaves the process."""
    global ROWS, MINE
    if ROWS is None:
        data = build_demo()
        ROWS, MINE = data["rows"], data["mine"]
    return {"rows": ROWS, "mine": MINE, "team": set(ROWS), "photos": {}, "transport": "demo"}


def demo_save(iid, expected, changes, emails):
    demo_tasks()
    row = ROWS.get(iid)
    if row is None:
        raise ValueError("Unknown demo task")
    from sources import SourceError, comparable
    if any(comparable(key, row) != (expected[key] or "") for key in changes):
        raise SourceError("edit_conflict")
    for key, value in changes.items():
        if key == "Owner":
            chosen = {emails.get(token) for token in (value or "").split(",")}
            row[key] = [person for person in PEOPLE if person["email"] in chosen]
            (MINE.add if PEOPLE[0] in row[key] else MINE.discard)(iid)
        else:
            row[key] = ({"id": int(value)} if value else None) if key == "Parent Tasks" else value
    row["Last modified time"] = datetime.now(timezone.utc).isoformat()


def demo_create(values, story):
    demo_tasks()
    iid = max(ROWS) + 1
    ROWS[iid] = {"Id": iid, "Type": "Task", "Owner": [PEOPLE[0]], "Teams": [{"id": 1}],
                 "Parent Tasks": {"id": story} if story else None,
                 "Last modified time": datetime.now(timezone.utc).isoformat(), **values}
    MINE.add(iid)
    return iid
