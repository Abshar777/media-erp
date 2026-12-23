"""
The demo's made-up data: an invented agency, its invented people and clients, about 100 days of work up to this
minute. Used in the demo's own process only, once, when it starts. Nothing here comes from anywhere real.
"""
import logging
import random
from datetime import date, datetime, time, timedelta, timezone

from bson import ObjectId

from app.config import settings
from app.demo.child import uploads_dir
from app.demo.people import (
    ADMIN_ID, DOMAIN, ID, NAME, PEOPLE, ROLE, ROLES, TEAMS, admin_docs, no_password, oid, role_doc, user_doc,
)
from app.utils.timezone import IST, today_ist

logger = logging.getLogger("uvicorn.error")
DAYS = 100

CLIENTS = [
    ("Copperleaf Kitchens", "Home interiors", "#b45309"), ("Halden Fitness Club", "Fitness", "#dc2626"),
    ("Tidewell Dental Care", "Healthcare", "#0891b2"), ("Orlan & Pine Travel", "Travel", "#16a34a"),
    ("Wrenfield Tutors", "Education", "#7c3aed"), ("Marrow Lane Bakery", "Food", "#ea580c"),
    ("Silverbrook Homes", "Real estate", "#475569"), ("Pebblewick Pets", "Retail", "#db2777"),
]
# (key, name, platform, group) — the "Project" picker, in place of the live list.
PROJECTS = [(f"demo-{i}", f"{name.upper()} ({'GOOGLE' if i % 3 == 2 else 'META'} ADS)", "google" if i % 3 == 2 else "meta", i // 3 + 1)
            for i, (name, *_) in enumerate(CLIENTS)]
WORK = {
    "Performance Marketing": ["Set up lead campaign for {c}", "Review ad spend for {c}", "Build lookalike audience for {c}",
                              "A/B test headlines for {c}", "Weekly ads report for {c}", "Fix pixel events for {c}"],
    "Content Studio": ["Write ad copy for {c}", "Blog post for {c}", "Reel script for {c}", "Landing page copy for {c}",
                       "Email sequence for {c}", "Keyword research for {c}"],
    "Video Production": ["Edit launch reel for {c}", "Shoot testimonials for {c}", "Cut 15s ad for {c}", "Colour grade film for {c}",
                         "Subtitles for {c} videos", "Motion intro for {c}"],
    "Design": ["Carousel creatives for {c}", "Landing page design for {c}", "Festive banner for {c}", "Refresh brand kit for {c}",
               "Story templates for {c}", "Flyer for {c}"],
    "Social Media": ["Content calendar for {c}", "Community replies for {c}", "Schedule posts for {c}", "Influencer shortlist for {c}",
                     "Monthly insights for {c}", "Hashtag plan for {c}"],
}
ABOUT = ["Follow the brand kit and keep the message to one idea.", "The client wants this ahead of their weekend offer.",
         "Use last month's best performer as the starting point.", "Two versions, please: one short, one with more detail."]
DONE = ["All done — final files attached, two sizes each.", "Finished and checked against the brief.",
        "Ready. I tried a warmer tone as the client asked.", "Completed, numbers double-checked."]
REDO = ["The logo is too small on mobile.", "Please shorten the headline, it wraps on phones.", "Colours are off from the brand kit.",
        "Numbers do not match the sheet, check last week."]


def _at(d: date, h: float) -> datetime:
    return datetime.combine(d, time(), tzinfo=IST).astimezone(timezone.utc) + timedelta(hours=h)


def _work_day(d: date) -> bool:
    return d.weekday() != 6


def _later(t: datetime, hours: float) -> datetime:
    """`hours` of working time after `t` (11:00–20:30 IST, Monday to Saturday)."""
    t = t.astimezone(IST)
    while True:
        end = t.replace(hour=20, minute=30, second=0)
        start = t.replace(hour=11, minute=0, second=0)
        t = max(t, start)
        left = (end - t).total_seconds() / 3600
        if _work_day(t.date()) and left > 0:
            if hours <= left:
                return (t + timedelta(hours=hours)).astimezone(timezone.utc)
            hours -= left
        t = (start + timedelta(days=1))


def _pictures(rnd: random.Random) -> list[dict]:
    """A few plain made-up creatives, drawn here."""
    from PIL import Image, ImageDraw, ImageFont
    out = []
    lines = ["Kitchens made\nfor Sundays", "Your first week\nis on us", "Smile without\nthe wait", "Somewhere\nquieter", "Small classes,\nbig steps", "Baked before\nyou wake"]
    for i, text in enumerate(lines):
        name, _, colour = CLIENTS[i]
        base = tuple(int(colour[k:k + 2], 16) for k in (1, 3, 5))
        img = Image.new("RGB", (900, 900), base)
        d = ImageDraw.Draw(img)
        for _ in range(7):
            x, y, r = rnd.randint(0, 900), rnd.randint(0, 900), rnd.randint(80, 330)
            d.ellipse((x - r, y - r, x + r, y + r), fill=tuple(min(255, int(c * rnd.uniform(0.75, 1.35))) for c in base))
        d.multiline_text((70, 330), text, fill="white", font=ImageFont.load_default(92), spacing=18)
        d.text((70, 800), name, fill="white", font=ImageFont.load_default(38))
        file = uploads_dir() / f"demo-creative-{i + 1}.jpg"
        img.save(file, quality=82)
        key = f"{settings.r2_root_prefix}/ad-creatives/{file.name}"
        out.append({"key": key, "url": key, "filename": f"{name.split()[0].lower()}-creative.jpg", "content_type": "image/jpeg",
                    "size": file.stat().st_size, "backend": "r2"})
    return out


def _tasks(rnd: random.Random, now: datetime, projects: list[dict], pictures: list[dict]) -> list[dict]:
    out: list[dict] = []
    today = today_ist()
    for back in range(DAYS, -1, -1):
        day = today - timedelta(days=back)
        if not _work_day(day):
            continue
        for team_id, team, _about, _colour, leaders, members in TEAMS:
            if rnd.random() < 0.18:
                continue
            leader = ID[leaders[0]]
            who = ID[rnd.choice(members)]
            made = _at(day, rnd.uniform(11, 13.5))
            if made > now:                     # early in the morning, today still has something in it
                if back or rnd.random() < 0.5:
                    continue
                made = now - timedelta(minutes=rnd.randint(4, 50))
            i = rnd.randrange(len(CLIENTS))
            steps: list[tuple[str, str, datetime, str | None, str]] = [
                ("created", leader, made, f"Assigned to {NAME[who]}", "pending")]
            t, pace = made, 0.7 + 0.12 * (int(who[-2:], 16) % 6)
            spans, reason = [], ""

            def go(action: str, by: str, hours: float, note: str | None = None) -> bool:
                nonlocal t
                t = _later(t, hours)
                if t > now:
                    return False
                steps.append((action, by, t, note, action))
                return True

            if go("started", who, rnd.uniform(0.3, 5)):
                spans.append([t, None])
                running = True
                if rnd.random() < 0.3 and go("break", who, rnd.uniform(0.5, 2)):
                    spans[-1][1] = t
                    running = go("started", who, rnd.uniform(0.3, 2))
                    if running:
                        spans.append([t, None])
                if running and steps[-1][0] == "started" and go("pending_review", who, rnd.uniform(1.5, 9) * pace):
                    spans[-1][1] = t
                    ok = True
                    if rnd.random() < 0.2:
                        reason = rnd.choice(REDO)
                        ok = go("reedit", leader, rnd.uniform(0.4, 5), reason) and go("started", who, rnd.uniform(0.3, 2))
                        if ok:
                            spans.append([t, None])
                            ok = go("pending_review", who, rnd.uniform(0.5, 3))
                            if ok:
                                spans[-1][1] = t
                    if ok:
                        go("approved", leader if rnd.random() < 0.85 else ADMIN_ID, rnd.uniform(0.3, 7))
            status = steps[-1][4]
            history, before = [], None
            for action, by, at, note, to in steps:
                history.append({"action": action, "actor_id": by, "actor_name": NAME[by], "timestamp": at, "from_status": before,
                                "to_status": to, "note": note, "team_id": team_id, "team_name": team})
                before = to
            asked = rnd.random() < 0.35
            verifier = rnd.choice([ID["Tobias"], ID["Rosalind"], ADMIN_ID])
            submitted = [s for s in steps if s[0] == "pending_review"]
            passed = status == "approved" or (submitted and rnd.random() < 0.4)
            p = projects[i]
            sent = pictures[i % len(pictures)] if team in ("Design", "Video Production") and submitted else None
            out.append({
                "_id": ObjectId(oid("e", len(out) + 1)),
                "title": rnd.choice(WORK[team]).format(c=CLIENTS[i][0]), "description": rnd.choice(ABOUT),
                "priority": rnd.choices(["low", "medium", "high"], [2, 5, 3])[0], "status": status,
                "assigned_to": who, "assigned_to_name": NAME[who],
                "due_date": (day + timedelta(days=rnd.choice([0, 1, 1, 2, 3]))).isoformat(),
                "team_id": team_id, "attachments": [], "created_by": leader, "approver_id": "", "approver_name": "",
                "verify_users": [verifier] if asked else [], "verify_teams": [],
                "verifications": [{"user_id": verifier, "name": NAME[verifier], "status": "passed" if passed else "pending", "reason": "",
                                   "at": min(_later(submitted[-1][2], rnd.uniform(0.1, 0.3)), now) if passed else None}] if asked and submitted else [],
                "caption": rnd.choice(DONE) if submitted else "", "submission_attachments": [sent] if sent else [],
                "reedit_reason": reason, "created_at": made, "updated_at": steps[-1][2],
                "timing": {"intervals": [{"started_at": a, "ended_at": b} for a, b in spans],
                           "total_seconds": int(sum((b - a).total_seconds() for a, b in spans if b)) if status == "approved" else None},
                "history": history,
                "pipeline_id": None, "pipeline_node_id": None, "pipeline_parent_task_id": None,
                "project_id": p["id"], "project_name": p["name"], "projects": [{"id": p["id"], "name": p["name"]}],
            })
    # Every column has something in it, whatever hour the demo opens: a few finished ones go back to how they were.
    for status, action in (("reedit", "reedit"), ("break", "break"), ("pending_review", "pending_review"), ("pending", "created"), ("started", "started")):
        short = 3 - sum(t["status"] == status for t in out)
        for t in reversed(out):
            at = next((n for n, h in enumerate(t["history"]) if h["action"] == action), None)
            if short <= 0:
                break
            if t["status"] != "approved" or at is None:
                continue
            short -= 1
            t["history"] = t["history"][:at + 1]
            when = t["history"][-1]["timestamp"]
            spans = [{**s, "ended_at": s["ended_at"] if s["ended_at"] <= when else None} for s in t["timing"]["intervals"] if s["started_at"] <= when]
            t.update(status=status, updated_at=when, timing={"intervals": spans, "total_seconds": None})
            if status not in ("reedit", "pending_review"):
                t.update(caption="", submission_attachments=[], verifications=[], reedit_reason="")
    for t in [t for t in out if t["status"] == "pending_review"][-3:]:        # the admin is asked to check a few
        t["verify_users"] = [ADMIN_ID]
        t["verifications"] = [{"user_id": ADMIN_ID, "name": NAME[ADMIN_ID], "status": "pending", "reason": "", "at": None}]
    # One task at a time: whatever else somebody had running is on a break.
    busy: set[str] = set()
    for t in reversed(out):
        if t["status"] != "started":
            continue
        if t["assigned_to"] in busy:
            at = min(t["updated_at"] + timedelta(minutes=30), now)
            t["timing"]["intervals"][-1]["ended_at"] = at
            t["history"].append({**t["history"][-1], "action": "break", "from_status": "started", "to_status": "break", "timestamp": at, "note": None})
            t["status"], t["updated_at"] = "break", at
        busy.add(t["assigned_to"])
    return out


async def _ads(db, rnd: random.Random, now: datetime, pictures: list[dict]) -> None:
    from app.services import ad_flag_service, ad_report_service as ar
    today, start = today_ist(), today_ist() - timedelta(days=DAYS)
    team, devika = TEAMS[0][0], ID["Devika"]
    base = {"platform": "meta", "team_id": team, "team_ids": [team], "currency": "INR", "status": "active", "pauses": [],
            "created_by": devika, "created_by_name": NAME[devika], "created_at": _at(start, 12), "updated_at": now, "end_date": None}
    reports, entries = [], []
    for a, i in enumerate((0, 1, 4)):
        reports.append({"_id": ObjectId(oid("f", a + 1)), "kind": "account", "name": f"{CLIENTS[i][0]} — Meta", "assignees": [ID["Imran"]],
                        "ad_account_ref": f"act_demo_{a + 1:03d}", "start_date": start.isoformat(), "extra_metrics": [], **base})
    ads = [("Autumn kitchens — lead form", 0, 0, "Joran", "leads", 60, 14.0), ("Free design visit", 0, 0, "Sunniva", "leads", 34, 11.0),
           ("First week free", 1, 1, "Joran", "leads", 78, 9.0), ("Evening classes — traffic", 1, 1, "Imran", "landing_page_views", 340, 6.0),
           ("Exam season — lead form", 2, 4, "Sunniva", "leads", 52, 12.0), ("Weekend bread boxes", None, 5, "Joran", "landing_page_views", 260, 4.0)]
    for n, (name, acc, pic, who, result, size, spend) in enumerate(ads):
        rid, begin = oid("f", 100 + n), start + timedelta(days=n * 6)
        r = {"_id": ObjectId(rid), "kind": "ad", "account_id": oid("f", acc + 1) if acc is not None else None, "name": name,
             "assignees": [ID[who]] + ([ADMIN_ID] if n == 0 else []), "start_date": begin.isoformat(), "result_metric": result,
             "extra_metrics": [m for m in ("impressions", "reach", "clicks", "landing_page_views") if m != result],
             "reminder_due": "12:00", "reminder_escalate": "17:00", "skip_sundays": True, **base,
             "creatives": [{"id": f"cr{n}", **pictures[pic], "uploaded_by": ID["Kofi"], "uploaded_by_name": NAME[ID["Kofi"]], "uploaded_at": _at(begin, 13)}]}
        reports.append(r)
        fading = n == 1
        for d in ar.days_between(begin, today - timedelta(days=1)):
            if not _work_day(d) and rnd.random() < 0.5:
                continue
            if d == today - timedelta(days=1) and n in (0, 4):
                continue                         # still to be typed today
            age = (d - begin).days / DAYS
            k = rnd.uniform(0.75, 1.25) * (1 + 0.5 * age) * (0.55 if fading and (today - d).days <= 8 else 1)
            paid = int(spend * 1000 * rnd.uniform(0.85, 1.15) * (1 + 0.3 * age)) * 10
            got = max(1, int(size * k))
            views = got if result == "landing_page_views" else got * rnd.randint(5, 8)
            clicks = int(views * rnd.uniform(1.15, 1.4))
            shown = int(clicks * rnd.uniform(48, 75))
            v = {"spend": paid, "impressions": shown, "reach": int(shown * rnd.uniform(0.62, 0.8)), "clicks": clicks,
                 "landing_page_views": views, **({"leads": got} if result == "leads" else {})}
            at = min(_later(_at(d + timedelta(days=1), 11), rnd.uniform(0, 2)), now)
            entries.append({"report_id": rid, "date": d.isoformat(), "values": v, "campaign_off": False, "note": "", "entered_by": ID[who],
                            "entered_by_name": NAME[ID[who]], "entered_at": at, "updated_at": at, "edits": []})
    await db[ar.REPORTS].insert_many(reports)
    await db[ar.ENTRIES].insert_many(entries)
    ad = {str(r["_id"]): r for r in reports}
    sender = {"_id": ObjectId(devika), "name": NAME[devika]}
    await ad_flag_service.create(db, sender, ad[oid("f", 101)], ID["Kofi"], TEAMS[3][0], ["high_cpl", "few_leads"],
                                 "Results halved last week. Fresh visual, same offer, please.")
    kofi = {"_id": ObjectId(ID["Kofi"]), "name": NAME[ID["Kofi"]]}
    flag = await ad_flag_service.create(db, sender, ad[oid("f", 104)], ID["Kofi"], TEAMS[3][0], ["creative_tired"], "People have seen this one too often.")
    await ad_flag_service.act(db, kofi, flag, "start", "")


def _campaign_days(rnd: random.Random, today: date, connectors: dict[str, str]) -> list[dict]:
    from app.models.marketing_data import marketing_data_doc
    out = []
    plan = [("google_ads", 0, 90), ("google_ads", 6, 120), ("facebook_ads", 1, 70), ("facebook_ads", 4, 55), ("facebook_ads", 7, 40),
            ("linkedin_ads", 6, 45), ("tiktok_ads", 5, 30), ("ga4", 3, 0)]
    for n, (platform, c, spend) in enumerate(plan):
        for back in range(DAYS, -1, -1):
            d = today - timedelta(days=back)
            k = rnd.uniform(0.75, 1.25) * (1.25 - back / 250) * (0.7 if d.weekday() == 6 else 1)
            paid = spend * k
            clicks = int((paid or 60) * rnd.uniform(1.4, 2.4))
            shown, won = int(clicks * rnd.uniform(28, 52)), max(1, int(clicks * rnd.uniform(0.03, 0.07)))
            earned = won * rnd.uniform(28, 60)
            out.append(marketing_data_doc(
                ADMIN_ID, connectors[platform], platform, d.isoformat(), f"demo-{platform}", f"demo-campaign-{n + 1}",
                f"{CLIENTS[c][0]} — {['Search', 'Leads', 'Awareness'][n % 3]}", shown, clicks, paid, won, earned,
                clicks / shown * 100, paid / clicks, earned / paid if paid else 0, rnd.choice(["mobile", "desktop"]), "AE"))
    return out


async def seed(db) -> None:
    now, today = datetime.now(timezone.utc), today_ist()
    rnd = random.Random(today.toordinal())
    joined = now - timedelta(days=400)
    ago = lambda **k: now - timedelta(**k)                                                  # noqa: E731
    stamp = lambda at: {"created_at": at, "updated_at": at}                                  # noqa: E731

    admin, _ = admin_docs()
    await db["roles"].insert_many([role_doc(*r) for r in ROLES])
    await db["users"].insert_many([admin] + [user_doc(uid, name, role, job, no_password(), joined + timedelta(days=9 * n))
                                             for n, (uid, name, role, job) in enumerate(PEOPLE)])
    await db["teams"].insert_many([{
        "_id": ObjectId(tid), "name": name, "description": about, "color": colour, "status": "active", "created_by": ADMIN_ID, **stamp(joined),
        "members": [{"user_id": u, "role": role, "joined_at": joined} for u, role in
                    [(ID[x], "leader") for x in leaders] + ([(ADMIN_ID, "leader")] if name == TEAMS[0][1] else []) + [(ID[x], "member") for x in members]],
    } for tid, name, about, colour, leaders, members in TEAMS])

    from app.services import recurrence, task_project_service
    task_project_service.SEED[:] = PROJECTS                 # in place of the live list, which names real accounts
    await task_project_service.ensure_seed(db)
    projects = await task_project_service.list_active(db)
    pictures = _pictures(rnd)
    tasks = _tasks(rnd, now, projects, pictures)
    await db["project_tasks"].insert_many(tasks)
    for title, t, who, how in (("Morning ads check", 0, ["Joran", "Sunniva"], {"frequency": "daily", "skip_sundays": True}),
                               ("Weekly content plan", 1, ["Petra"], {"frequency": "weekly", "weekday": 0}),
                               ("Month-end insights deck", 4, ["Thea"], {"frequency": "monthly", "month_day": 28})):
        await recurrence.create_series(
            db, {"title": title, "description": "Repeats by itself.", "priority": "medium", "team_id": TEAMS[t][0]},
            [ID[w] for w in who], count=None, due_offset_days=0, creator={"_id": ObjectId(ID[TEAMS[t][4][0]]), "name": NAME[ID[TEAMS[t][4][0]]]}, **how)
    await db["task_presets"].insert_many([{
        "team_id": tid, "team_key": tid, "title": w.format(c="a client"), "title_key": w.format(c="a client").lower(), "description": ABOUT[0],
        "priority": "medium", "created_by": ID[TEAMS[n][4][0]], "created_by_name": NAME[ID[TEAMS[n][4][0]]], **stamp(ago(days=60)),
    } for n, (tid, name, *_) in enumerate(TEAMS) for w in WORK[name][:3]])
    await db["pipelines"].insert_one({
        "name": "Campaign launch", "created_by": ADMIN_ID, **stamp(ago(days=80)),
        "nodes": [{"id": f"n-{i}", "team_id": TEAMS[k][0], "position": {"x": 260 * i, "y": 80}} for i, k in enumerate((1, 3, 0))],
        "edges": [{"id": "e-1", "source": "n-0", "target": "n-1", "label": "Copy approved"}, {"id": "e-2", "source": "n-1", "target": "n-2", "label": "Creative approved"}]})

    await _ads(db, rnd, now, pictures)

    # The media calendar: last month, this one and the next.
    shows = ["Product shoot", "Client film day", "Studio booking", "Reel batch", "Photo retouching", "Podcast recording"]
    await db["media_tasks"].insert_many([{
        "title": f"{rnd.choice(shows)} — {rnd.choice(CLIENTS)[0]}", "description": rnd.choice(ABOUT), "team_id": TEAMS[t][0],
        "assigned_to": ID[rnd.choice(TEAMS[t][5])], "start_date": datetime(d.year, d.month, d.day, tzinfo=timezone.utc),
        "due_date": datetime(d.year, d.month, d.day, tzinfo=timezone.utc) + timedelta(days=rnd.randint(0, 3)),
        "priority": rnd.choice(["low", "medium", "high"]), "status": "scheduled" if d > today else "active", "created_by": ADMIN_ID, **stamp(ago(days=20)),
    } for n in range(-40, 32) if n % 2 == 0 for d in [today + timedelta(days=n)] for t in [rnd.choice([2, 2, 3, 4])]])

    from app.services.fund_request_service import PLATFORMS
    money = []
    for n in range(18):
        at, state = ago(days=n * 6 + 1, hours=3), "submitted" if n < 3 else "rejected" if n in (6, 11) else "approved"
        who = [ID["Devika"], ADMIN_ID, ID["Linnea"], ID["Joran"]][n % 4]
        month, c = (at + timedelta(days=6)).astimezone(IST), CLIENTS[n % len(CLIENTS)][0]
        money.append({
            "title": f"{c} — {month:%B} ads", "purpose": f"Daily budget for the {c} campaign, {month:%B}.", "platform": PLATFORMS[n % 3],
            "amount_minor": rnd.randint(15, 90) * 10_000, "currency": settings.finance_currency.upper(), "period": f"{month:%Y-%m}", "status": state,
            "requested_by": {"id": who, "name": NAME[who], "email": f"{NAME[who].lower().replace(' ', '.')}@{DOMAIN}"},
            "finance_request_id": f"demo-{n}", "finance_error": None, "attempts": 1, "next_attempt_at": at, "claimed_until": None,
            "review": None if state == "submitted" else {"by": "Finance (demo)", "at": at + timedelta(hours=20),
                                                         "note": "Over this month's plan. Ask again next month." if state == "rejected" else ""},
            "submitted_at": at, "decided_at": None if state == "submitted" else at + timedelta(hours=20), **stamp(at)})
    await db["fund_requests"].insert_many(money)

    # Chat: a few people write to the admin, and every team talks in its group.
    from app.services import group_chat_service as groups
    await groups.ensure_team_groups(db)
    await groups.ensure_common_group(db)
    talk = [("Devika", ["Morning! The Copperleaf campaign passed 60 leads yesterday.", ">Lovely. What changed?", "New headline, and we moved money to evenings.", "Shall I ask finance for next month now?"]),
            ("Rosalind", ["Two people are on leave tomorrow, I moved their tasks.", ">Thanks, Rosalind.", "The Silverbrook review call is at four."]),
            ("Kofi", ["Three new carousels are waiting for your check.", ">Looking now."]),
            ("Marisol", ["The Halden film is graded. Want to see it before the client does?"])]
    lines = []
    for n, (who, said) in enumerate(talk):
        for i, text in enumerate(said):
            mine = text.startswith(">")
            a, b = (ADMIN_ID, ID[who]) if mine else (ID[who], ADMIN_ID)
            at = ago(hours=2 + n * 5) + timedelta(minutes=4 * i)
            read = mine or i < len(said) - 1
            lines.append({"from_user_id": a, "to_user_id": b, "content": text.lstrip(">"), "read": read, "read_at": at if read else None,
                          "attachments": [], "task_ids": [], "reply_to": None, "created_at": at})
    chatter = ["Morning all, today's list is on the board.", "I'll take the first two.", "Client loved yesterday's version.", "Can someone check my draft?",
               "Done, moved it to review.", "Nice work on the reel!", "Reminder: update your tasks before six."]
    async for g in db["chat_groups"].find({}):
        for i in range(9):
            who = rnd.choice(g["members"])
            lines.append({"group_id": str(g["_id"]), "from_user_id": who, "from_user_name": NAME.get(who, ""), "content": rnd.choice(chatter),
                          "is_system": False, "attachments": [], "task_ids": [], "reply_to": None, "created_at": ago(hours=(9 - i) * 5, minutes=rnd.randint(0, 59))})
    lines.sort(key=lambda m: m["created_at"])               # the app reads them by id: written in order
    await db["messages"].insert_many(lines)

    from app.models.notification import notification_doc
    waiting = [t for t in tasks if t["status"] == "pending_review"][-5:] or tasks[-5:]
    bell = [notification_doc(ADMIN_ID, "pending_review", "Task waiting for review", f'{t["assigned_to_name"]} submitted "{t["title"]}" for review.',
                             {"task_id": str(t["_id"]), "task_title": t["title"], "team_id": t["team_id"]}) | {"created_at": t["updated_at"]} for t in waiting]
    bell += [notification_doc(ADMIN_ID, "fund_request", "Fund request approved", "Finance approved a fund request (demo).", {}) | {"created_at": ago(days=2), "read": True},
             notification_doc(ADMIN_ID, "ad_report_due", "Numbers to add", 'Yesterday\'s numbers for "Autumn kitchens — lead form" are missing.', {"report_id": oid("f", 100)}) | {"created_at": ago(hours=1)}]
    bell += [notification_doc(ADMIN_ID, "task_approved", "Task approved", f'"{t["title"]}" was approved.', {"task_id": str(t["_id"])}) | {"created_at": t["updated_at"], "read": True}
             for t in tasks[-60:] if t["status"] == "approved"][-12:]
    await db["notifications"].insert_many(bell)
    kinds = [("report", "Weekly performance report"), ("client_invite", "You are invited to your client space"), ("password_reset", "Your sign-in code"),
             ("rule_alert", "Alert: spend above plan"), ("general", "Task summary for the week")]
    await db["email_logs"].insert_many([{
        "to": f"{NAME[p[0]].lower().replace(' ', '.')}@{DOMAIN}", "subject": kinds[n % 5][1], "status": "failed" if n % 13 == 7 else "sent",
        "error": "Mailbox is full" if n % 13 == 7 else None, "from_email": f"noreply@{DOMAIN}", "category": kinds[n % 5][0], "created_at": ago(hours=n * 26 + 2),
    } for n in range(60) for p in [PEOPLE[n % len(PEOPLE)]]])
    await db["company_holidays"].insert_one({"date": (today - timedelta(days=45)).isoformat(), "name": "Founders' Day"})

    # The screens that are reached by address only.
    from app.utils.encryption import encrypt
    linked = {}
    for platform, name in (("google_ads", "Google Ads"), ("facebook_ads", "Meta Ads"), ("linkedin_ads", "LinkedIn Ads"), ("tiktok_ads", "TikTok Ads"),
                           ("ga4", "Website analytics"), ("instagram_login", "Instagram")):
        res = await db["connectors"].insert_one({
            "user_id": ADMIN_ID, "platform": platform, "name": f"{name} (demo)", "status": "connected", "sync_frequency": "daily",
            "encrypted_access_token": encrypt("demo_token_placeholder"), "encrypted_refresh_token": None, "token_expires_at": None,
            "last_synced_at": ago(hours=5), "error_message": None, "platform_account_id": f"demo-{platform}", **stamp(ago(days=95))})
        linked[platform] = str(res.inserted_id)
    await db["sync_runs"].insert_many([{
        "connector_id": cid, "connector_name": p, "platform": p, "user_id": ADMIN_ID, "status": "success", "started_at": ago(days=n, hours=5),
        "finished_at": ago(days=n, hours=5) + timedelta(seconds=41), "records_synced": rnd.randint(20, 90), "error": None} for p, cid in linked.items() for n in range(7)])
    await db["clients"].insert_many([{
        "agency_user_id": ADMIN_ID, "name": f"{name} team", "company": name, "email": f"hello@{name.split()[0].lower()}.example", "phone": None,
        "website": f"https://{name.split()[0].lower()}.example", "industry": trade, "notes": "", "color": colour, "status": "prospect" if n == 7 else "active",
        "invite_token": None, "invited_at": None, "accepted_at": None, **stamp(ago(days=200 - n * 12))} for n, (name, trade, colour) in enumerate(CLIENTS)])
    whose = {c["company"]: str(c["_id"]) async for c in db["clients"].find({}, {"company": 1})}
    days = _campaign_days(rnd, today, linked)
    for d in days:             # each campaign is named after its client
        d["client_id"] = whose.get(d["campaign_name"].split(" — ")[0])
    await db["marketing_data"].insert_many(days)
    owner = {"user_id": ADMIN_ID}
    camp = lambda n, c, k: {"campaign_id": f"demo-campaign-{n}", "campaign_name": f"{CLIENTS[c][0]} — {k}"}     # noqa: E731
    await db["budget_goals"].insert_many([
        {**owner, **camp(1, 0, "Search"), "platform": "google_ads", "connector_id": linked["google_ads"], "total_budget": 3400.0, "alert_threshold_pct": 80, "period": "monthly", **stamp(ago(days=50))},
        {**owner, **camp(3, 1, "Awareness"), "platform": "facebook_ads", "connector_id": linked["facebook_ads"], "total_budget": 1500.0, "alert_threshold_pct": 75, "period": "monthly", **stamp(ago(days=40))}])
    rule = {**owner, "name": "Spend above plan", "platform": "facebook_ads", "connector_id": linked["facebook_ads"], "campaign_id": None, "metric": "spend",
            "operator": "gt", "threshold": 90, "action": "alert", "email_recipients": [], "cooldown_minutes": 60, "enabled": True, "last_triggered_at": ago(days=1), "triggered_count": 4, **stamp(ago(days=60))}
    rid = str((await db["rules"].insert_one(rule)).inserted_id)
    await db["rule_triggers"].insert_many([{**owner, "rule_id": rid, "rule_name": rule["name"], **camp(3, 1, "Awareness"), "platform": "facebook_ads", "metric": "spend",
                                            "operator": "gt", "threshold": 90, "actual_value": 90 + n * 3.5, "action_taken": "alert", "action_result": "sent", "triggered_at": ago(days=n + 1)} for n in range(4)])
    await db["email_schedules"].insert_one({**owner, "name": "Monday summary", "frequency": "weekly", "day_of_week": 0, "day_of_month": None, "send_time": "09:00",
                                            "recipients": [f"rosalind.keene@{DOMAIN}"], "platforms": ["google_ads", "facebook_ads"], "date_range_days": 7, "enabled": True,
                                            "last_sent_at": ago(days=3), "next_send_at": now + timedelta(days=4), **stamp(ago(days=70))})
    await db["reports"].insert_many([{**owner, "name": n, "metrics": m, "dimensions": d, "filters": {}, "chart_type": k, **stamp(ago(days=30))} for n, m, d, k in
                                     (("Spend by platform", ["spend", "conversions"], ["platform"], "bar"), ("Daily clicks", ["clicks", "spend"], ["date"], "line"))])
    await db["kpi_targets"].insert_many([{**owner, "metric": m, "target_value": v, "period": "monthly", "platform": None, "label": None, **stamp(ago(days=60))}
                                         for m, v in (("spend", 15000.0), ("conversions", 1200.0), ("roas", 3.0))])
    await db["custom_metrics"].insert_one({**owner, "name": "cost_per_conv", "label": "Cost per conversion", "formula": "spend / conversions", "created_at": ago(days=60)})
    await db["scheduled_posts"].insert_many([{
        **owner, "connector_id": linked["instagram_login"], "platform": "instagram_login", "caption": f"{CLIENTS[n][0]}: something new this week.",
        "image_url": pictures[n]["key"], "video_url": None, "scheduled_at": now + timedelta(days=n - 2, hours=3), "status": "published" if n < 2 else "pending",
        "published_at": ago(days=2 - n) if n < 2 else None, "error": None, "page_id": None, "ig_user_id": "demo-instagram", **stamp(ago(days=6))} for n in range(6)])
    await db["ai_queries"].insert_one({**owner, "question": "Which platform brought the most conversions last month?", "pipeline": [],
                                       "result": [{"_id": "google_ads", "conversions": 512}, {"_id": "facebook_ads", "conversions": 430}],
                                       "explanation": "Google Ads led with 512 conversions, Meta followed with 430 (a made-up example).", "created_at": ago(days=3)})
    await db["whitelabel"].insert_one({**owner, "company_name": "Brightlane Media", "logo_url": None, "primary_color": "#6366f1", "accent_color": "#8b5cf6",
                                       "footer_text": "Brightlane Media — demo", "report_title_prefix": None, "hide_mediaerp_branding": False, "custom_font": None, "updated_at": now})
    await db["subscriptions"].insert_one({**owner, "plan": "enterprise", "status": "active", "billing_period": "yearly", "current_period_end": now + timedelta(days=200),
                                          "stripe_customer_id": None, "stripe_subscription_id": None, "cancel_at_period_end": False, **stamp(joined)})
    await db["audit_logs"].insert_many([{**owner, "action": a, "resource_type": r, "resource_id": None, "details": {}, "ip_address": None, "created_at": ago(days=n, hours=2)}
                                        for n, (a, r) in enumerate([("create", "team"), ("update", "user"), ("create", "report"), ("update", "role"), ("create", "connector")])])


# ── My Wallet (the live app asks the HRMS) ────────────────────────────────────

def demo_wallet(user: dict, month: str | None) -> dict:
    """The signed-in person's month, shaped as the HRMS sends it (frontend/types/wallet.ts)."""
    today = datetime.now(timezone(timedelta(hours=4))).date()
    y, m = map(int, (month or f"{today:%Y-%m}").split("-"))
    first = date(y, m, 1)
    dim = ((first + timedelta(days=32)).replace(day=1) - first).days
    uid = str(user["_id"])
    rnd = random.Random(f"{uid}{y}{m}")
    pay = 9000.0 + int(uid[-2:], 16) % 9 * 750
    each = round(pay / 30, 2)
    days, lost = [], 0.0
    for n in range(dim):
        d = first + timedelta(days=n)
        ahead, rest = d > today, d.weekday() == 6
        kind, label, cut, note = "on_time", "On time", None, None
        late = rnd.random()
        came, left = _at(d, 11 + rnd.uniform(-0.2, 0.05)), _at(d, 20.5 + rnd.uniform(0, 0.4))
        if ahead:
            kind, label = "upcoming", "Still to come"
        elif rest:
            kind, label = "rest_day", "Weekly rest"
        elif n == 11:
            kind, label, note = "paid_leave", "Paid leave", "Approved by HR"
        elif n == 17:
            kind, label, left = "half_day", "Half day", _at(d, 15.5)
            cut = {"kind": "lop", "days": 0.5, "amount": round(each / 2, 2), "reason": "Half day: half a day's pay"}
        elif late < 0.1:
            kind, label, came, note = "late", "Late", _at(d, 11.4), "Within the month's allowance"
        here = kind in ("on_time", "half_day", "late") and d < today
        credit = 0.0 if n >= 30 else each
        if n == dim - 1 and dim < 30:
            credit = round(pay - each * (dim - 1), 2)
        lost += cut["amount"] if cut else 0
        days.append({"date": d.isoformat(), "kind": kind, "label": label, "checkIn": came.isoformat() if here or (d == today and kind == "on_time" and came < datetime.now(timezone.utc)) else None,
                     "checkOut": left.isoformat() if here else None, "lateMinutes": 24 if kind == "late" else 0, "workedMinutes": 560 if here else 0,
                     "credit": credit, "counted": not ahead, "deductions": [cut] if cut else [], "note": note})
    extra = 350.0
    credited = round(sum(d["credit"] for d in days if d["counted"]) + (extra if first <= today else 0), 2)
    net = round(credited - lost, 2)
    over = (first + timedelta(days=dim)) <= today
    settled = over and (today - (first + timedelta(days=dim))).days >= 5
    paid = net if settled else 0.0
    when = first + timedelta(days=dim + 4)
    return {
        "employee": {"_id": uid, "name": user.get("name", ""), "employeeCode": f"BL-{int(uid[-2:], 16):03d}", "designation": user.get("designation", "")},
        "month": f"{y}-{m:02d}", "currency": "AED", "status": "paid" if settled else "awaiting_payroll" if over else "in_progress",
        "today": today.isoformat(), "firstMonth": f"{today - timedelta(days=330):%Y-%m}", "complete": over,
        "salary": {"monthly": pay, "perDay": each, "monthTotal": pay, "structureName": "Standard", "employedShare": 1, "daysInMonth": dim},
        "muted": None, "payslip": {"status": "paid", "netPay": net, "issuedAt": when.isoformat(), "paidAt": when.isoformat()} if settled else None,
        "days": days, "reconcile": [],
        "items": [{"label": "Phone and internet", "amount": extra, "direction": "credit", "group": "structure", "note": None, "counted": True}],
        "commission": [], "payments": [{"date": when.isoformat(), "source": "payroll", "label": "Salary", "method": "Bank transfer", "account": "", "reference": f"DEMO-{y}{m:02d}",
                                        "amount": net, "reversed": False, "note": None}] if settled else [],
        "totals": {"credited": credited, "deducted": round(lost, 2), "net": net, "paid": paid, "balance": round(net - paid, 2), "financePayable": None},
        "finance": {"connected": True, "error": None, "crmError": None, "runNumbers": [], "onHold": None},
    }
