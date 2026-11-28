"""
Projects / Kanban router.

Visibility rules:
  - Super admin (role="admin"):  sees ALL tasks
  - Team leader:                 sees all tasks in their teams
  - Regular member:              sees only tasks assigned to them

Endpoints
---------
  GET    /api/v1/projects          — list tasks (visibility-filtered)
  POST   /api/v1/projects          — create task
  PUT    /api/v1/projects/{id}     — update task / move column
  DELETE /api/v1/projects/{id}     — delete task
  GET    /api/v1/projects/overview/pdf — the Overview (same filters) as a PDF
"""

import asyncio
import io
import math

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.database import get_db
from app.middleware.auth import get_current_user
from app.schemas.project import (
    BatchCreateRequest,
    CreateTaskRequest,
    UpdateRecurringRequest,
    UpdateTaskRequest,
)
from app.services.project_service import (
    create_task,
    delete_task,
    list_tasks,
    update_task,
)
from app.utils.response import error_response, success_response
from app.utils.storage import canonicalize_attachments

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


async def _fire_notifications(
    db,
    task: dict,
    event: str,
    actor_id: str,
    actor_name: str,
) -> None:
    """
    Create notifications for the right recipients based on a task event.

    Events
    ------
    created          → team leaders get team_task_assigned; assigned employee gets task_assigned
    assigned         → assigned employee gets task_assigned
    started          → team leaders get task_started
    break            → team leaders get task_break
    pending_review   → team leaders + admins/coordinator/super-admin get pending_review
    approved         → assigned employee + elevated roles get task_approved
    reedit           → assigned employee + elevated roles get task_reedit
    """
    from bson import ObjectId
    from app.services.notification_service import push_notification
    from app.services import whatsapp_service as wa

    assigned_to   = task.get("assigned_to") or ""
    assigned_name = task.get("assigned_to_name") or "Someone"
    team_id       = task.get("team_id") or ""
    task_id       = task.get("id") or str(task.get("_id", ""))
    task_title    = task.get("title") or "Task"
    reedit_reason = task.get("reedit_reason") or ""
    due_date      = task.get("due_date") or "Not set"
    meta          = {"task_id": task_id, "task_title": task_title, "team_id": team_id}

    # Fetch assigned user's WhatsApp phone (optional — skipped if not set)
    assigned_phone = ""
    if assigned_to and ObjectId.is_valid(assigned_to):
        _u = await db["users"].find_one({"_id": ObjectId(assigned_to)}, {"whatsapp_phone": 1})
        if _u:
            assigned_phone = _u.get("whatsapp_phone") or ""

    # ── 1. Notify assigned employee ───────────────────────────────────────────
    if event in ("created", "assigned") and assigned_to and assigned_to != actor_id:
        await push_notification(
            db, assigned_to, "task_assigned",
            "New task assigned to you",
            f'"{task_title}" has been assigned to you.',
            meta,
        )
        if assigned_phone:
            try:
                await wa.notify_task_assigned(assigned_phone, assigned_name, task_title, due_date)
            except Exception as _wa_err:
                print(f"[WA] task_assigned fire failed: {_wa_err}", flush=True)

    elif event == "pending_review" and assigned_to and assigned_to != actor_id:
        # Leader submitted the task on the employee's behalf — tell them
        await push_notification(
            db, assigned_to, "pending_review",
            "Your task is now in review",
            f'"{task_title}" has been submitted for review.',
            meta,
        )

    elif event == "approved" and assigned_to:
        await push_notification(
            db, assigned_to, "task_approved",
            "Task approved ✓",
            f'Your task "{task_title}" has been approved!',
            meta,
        )
        if assigned_phone:
            try:
                await wa.notify_task_approved(assigned_phone, assigned_name, task_title, actor_name)
            except Exception as _wa_err:
                print(f"[WA] task_approved fire failed: {_wa_err}", flush=True)

    elif event == "reedit" and assigned_to:
        suffix = f" Reason: {reedit_reason}" if reedit_reason else ""
        await push_notification(
            db, assigned_to, "task_reedit",
            "Task sent back for revision",
            f'"{task_title}" needs revision.{suffix}',
            meta,
        )
        if assigned_phone:
            try:
                await wa.notify_task_reedit(assigned_phone, assigned_name, task_title, actor_name, reedit_reason)
            except Exception as _wa_err:
                print(f"[WA] task_reedit fire failed: {_wa_err}", flush=True)

    # ── 2. Notify team leader(s) ──────────────────────────────────────────────
    leader_ids: list[str] = []
    team_member_ids: list[str] = []
    if team_id and ObjectId.is_valid(team_id):
        team_doc = await db["teams"].find_one({"_id": ObjectId(team_id)})
        if team_doc:
            team_member_ids = [m["user_id"] for m in team_doc.get("members", [])]
            leader_ids = [
                m["user_id"]
                for m in team_doc.get("members", [])
                if m.get("role") == "leader" and m["user_id"] != actor_id
            ]

    # Stand-ins of this team's away leaders: new work always, reviews if allowed.
    standin_ids: list[str] = []
    standin_review_ids: list[str] = []
    if team_id:
        from app.services.standin_service import live_for_team as _live_for_team
        for _sd in await _live_for_team(db, str(team_id)):
            sid = _sd["standin_id"]
            if sid == actor_id or sid in leader_ids or sid in standin_ids:
                continue
            standin_ids.append(sid)
            if _sd.get("can_review"):
                standin_review_ids.append(sid)

    leader_notif = {
        "created":        ("team_task_assigned", "New task in your team",
                           f'A new task "{task_title}" was added to your team.'),
        "started":        ("task_started", "Employee started a task",
                           f'{assigned_name} started working on "{task_title}".'),
        "break":          ("task_break", "Employee took a break",
                           f'{assigned_name} paused work on "{task_title}".'),
        "pending_review": ("pending_review", "Task ready for review",
                           f'{assigned_name} submitted "{task_title}" for your review.'),
    }
    if event in leader_notif:
        ntype, ntitle, nmsg = leader_notif[event]
        for lid in leader_ids:
            await push_notification(db, lid, ntype, ntitle, nmsg, meta)
        for sid in (standin_ids if event == "created" else standin_review_ids if event == "pending_review" else []):
            if sid != assigned_to:
                await push_notification(db, sid, ntype, ntitle, nmsg, meta)

    # A named approver may be an ordinary member, so they are not in leader_ids
    # and would otherwise never hear that work is waiting on them.
    if event == "pending_review":
        approver_id = task.get("approver_id") or ""
        if approver_id and approver_id != actor_id and approver_id not in leader_ids and approver_id not in standin_review_ids:
            await push_notification(
                db, approver_id, "pending_review", "Task awaiting your approval",
                f'{assigned_name} submitted "{task_title}" for your approval.', meta,
            )

    # ── 3. Notify elevated roles (Admin, Coordinator, Super Admin) ────────────
    # "created" — new task in any team (so admins can see it in Assign Work)
    # "pending_review" / "approved" / "reedit" — workflow oversight
    if event in ("created", "pending_review", "approved", "reedit"):
        elevated_roles = await db["roles"].find({
            "is_system_role": True,
            "role_name": {"$in": ["Admin", "Coordinator", "Super Admin"]},
        }).to_list(20)
        role_id_strs = [str(r["_id"]) for r in elevated_roles]
        # Map role_id → role_name so we can scope Coordinators to their own teams.
        role_name_by_id = {str(r["_id"]): r.get("role_name", "") for r in elevated_roles}
        if role_id_strs:
            elevated_users = await db["users"].find(
                {"role_id": {"$in": role_id_strs}, "is_active": {"$ne": False}}
            ).to_list(200)

            elevated_notif = {
                "created":        ("team_task_assigned", "New task assigned to a team",
                                   f'A new task "{task_title}" is waiting to be assigned.'),
                "pending_review": ("pending_review", "Task awaiting review",
                                   f'{assigned_name} submitted "{task_title}" for review.'),
                "approved":       ("task_approved", "Task approved",
                                   f'"{task_title}" was approved by {actor_name}.'),
                "reedit":         ("task_reedit", "Task sent for revision",
                                   f'"{task_title}" was sent back for revision by {actor_name}.'),
            }
            ntype, ntitle, nmsg = elevated_notif[event]
            for u in elevated_users:
                uid = str(u["_id"])
                if uid in (actor_id, assigned_to) or uid in leader_ids or uid in standin_ids:
                    continue  # avoid duplicate / self-notify
                # Coordinators only oversee the teams they belong to; Admin and
                # Super Admin stay global (company-wide oversight).
                if role_name_by_id.get(u.get("role_id", "")) == "Coordinator" and uid not in team_member_ids:
                    continue
                await push_notification(db, uid, ntype, ntitle, nmsg, meta)


async def _resolve_visibility(current_user: dict, team_id: str, db: AsyncIOMotorDatabase):
    """
    Return (visibility, uid, leader_team_ids).

    visibility levels
    -----------------
    "all"          → no restriction (Super Admin / Admin / Coordinator)
    "team"         → all tasks in one specific team (Team Leader of that team)
    "leader_teams" → tasks in every team the caller leads (Team Leader, no team_id filter)
    "own"          → only tasks assigned to uid (Employee / member)

    leader_team_ids is set only when visibility == "leader_teams".
    """
    from bson import ObjectId
    from bson.errors import InvalidId

    uid       = str(current_user["_id"])
    role_doc  = current_user.get("_role") or {}
    role_name = role_doc.get("role_name", "")

    # ── Elevated roles see everything ─────────────────────────────────────────
    if role_name in ("Super Admin", "Admin", "Coordinator"):
        return "all", uid, None

    # ── Team Leader — scoped to teams they lead ───────────────────────────────
    if role_name == "Team Leader":
        if team_id:
            # Specific team requested — check whether they lead it
            try:
                team = await db["teams"].find_one({"_id": ObjectId(team_id)})
            except (InvalidId, Exception):
                team = None
            if team:
                for m in team.get("members", []):
                    if m["user_id"] == uid:
                        if m["role"] == "leader":
                            return "team", uid, None    # sees all tasks in that team
                        else:
                            return "own", uid, None     # member → own tasks only
            return "own", uid, None
        else:
            # No team filter — collect all teams where they are leader
            leader_teams = await db["teams"].find(
                {"members": {"$elemMatch": {"user_id": uid, "role": "leader"}}}
            ).to_list(500)
            if leader_teams:
                ids = [str(t["_id"]) for t in leader_teams]
                return "leader_teams", uid, ids
            return "own", uid, None

    # ── Employee / other — own tasks only ─────────────────────────────────────
    return "own", uid, None


async def _teams_shared_with(
    db: AsyncIOMotorDatabase, team_ids: list[str], member_id: str
) -> list[str]:
    """
    Which of `team_ids` have `member_id` as a member.

    This is the authorisation check for a Team Leader browsing a person: a
    leader may open only the people they lead, and see them only inside the
    teams they lead them in. An empty result means "not one of yours".
    """
    from bson import ObjectId

    oids = [ObjectId(t) for t in team_ids if t and ObjectId.is_valid(t)]
    if not oids or not member_id:
        return []
    docs = await db["teams"].find(
        {"_id": {"$in": oids}, "members.user_id": member_id}, {"_id": 1}
    ).to_list(500)
    return [str(d["_id"]) for d in docs]


async def query_scoped_tasks(
    current_user: dict,
    db: AsyncIOMotorDatabase,
    *,
    search: str = "",
    status: str = "",
    priority: str = "",
    date_filter: str = "",
    date_from: str = "",
    date_to: str = "",
    team_id: str = "",
    member_id: str = "",
    scope: str = "",
    page: int = 1,
    limit: int = 0,
) -> tuple[list[dict], int]:
    """
    The task list a user may see, with every filter applied — the one place
    that decides it. GET /projects and the Overview PDF both call this, so a
    download can never show more, less or different tasks than the screen.

    A refused member browse (not one of yours) returns ([], 0), which callers
    present exactly like "no tasks" — it must not confirm the user exists.
    """
    visibility, uid, leader_team_ids = await _resolve_visibility(current_user, team_id, db)

    # Member filter — only allowed for elevated roles or team leaders.
    # A regular member is locked to their own tasks regardless of this param.
    browsing_member = False
    member_team_ids: list[str] | None = None
    if member_id and visibility in ("all", "team", "leader_teams"):
        if visibility in ("team", "leader_teams"):
            # A Team Leader may browse only the people they lead. Before this
            # check, a leader with no team_id could pass ANY user id and read
            # that person's tasks across every team, including teams the leader
            # has nothing to do with. Elevated roles ("all") already see
            # everything, so they skip it.
            scope_ids = [team_id] if visibility == "team" else (leader_team_ids or [])
            shared = await _teams_shared_with(db, scope_ids, member_id)
            if not shared:
                # Answer exactly like "no tasks": an error would confirm the
                # user exists, and this is not a question we answer.
                return [], 0
            if visibility == "leader_teams":
                # No single team chosen: confine to every team they share.
                # ("team" is already confined by the team_id filter itself.)
                member_team_ids = shared
        visibility       = "own"   # reuse own-filter logic
        uid              = member_id
        leader_team_ids  = None    # replaced by member_team_ids / team_id
        browsing_member  = True

    # "Needs my approval" has to know which teams you lead, which visibility
    # only works out for a plain Team Leader. Resolve it directly so the scope
    # also works for an elevated role, who has no leader_team_ids.
    approver_team_ids: list[str] = []
    if scope == "needs_my_approval":
        led = await db["teams"].find(
            {"members": {"$elemMatch": {"user_id": uid, "role": "leader"}}}, {"_id": 1}
        ).to_list(500)
        approver_team_ids = [str(t["_id"]) for t in led]

    return await list_tasks(
        db,
        search=search,
        status=status,
        priority=priority,
        include_teamless=browsing_member,
        team_ids=member_team_ids,
        date_filter=date_filter,
        date_from=date_from,
        date_to=date_to,
        team_id=team_id,
        visibility=visibility,
        user_id=uid,
        leader_team_ids=leader_team_ids or [],
        scope=scope,
        approver_team_ids=approver_team_ids,
        page=page,
        limit=limit,
    )


@router.get("")
async def get_tasks(
    search: str = Query(default=""),
    status: str = Query(default=""),
    priority: str = Query(default=""),
    date_filter: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    team_id: str = Query(default=""),
    member_id: str = Query(default=""),
    # Quick scope: assigned_to_me | created_by_me | needs_my_approval | verify_by_me
    scope: str = Query(default=""),
    # Pagination (mirrors /users). limit=0 keeps the legacy "return everything
    # up to the safety ceiling" behaviour so existing callers are unaffected.
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=0, ge=0, le=500),
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    tasks, total = await query_scoped_tasks(
        current_user, db,
        search=search, status=status, priority=priority,
        date_filter=date_filter, date_from=date_from, date_to=date_to,
        team_id=team_id, member_id=member_id, scope=scope,
        page=page, limit=limit,
    )

    # `data` stays a plain array so existing callers keep working; pagination
    # lives in `meta`. With limit=0 this degrades to "everything up to the
    # ceiling", which is the pre-pagination behaviour.
    if limit and limit > 0:
        pages = max(1, math.ceil(total / limit))
        has_more = page < pages
    else:
        pages, has_more = 1, total > len(tasks)

    return success_response(
        data=tasks,
        message=(
            f"Showing {len(tasks)} of {total} tasks" if has_more or total > len(tasks)
            else "Tasks retrieved"
        ),
        meta={
            "total": total,
            "returned": len(tasks),
            "page": page,
            "limit": limit,
            "pages": pages,
            "has_more": has_more,
            # true when the caller is NOT paging and we still had to cut the list
            "truncated": (not limit) and total > len(tasks),
        },
    )


@router.get("/overview/pdf")
async def export_overview_pdf(
    member_id: str = Query(default=""),
    date_filter: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    # Display name of the Overview preset ("last7", "last_month", …) — only
    # labels the dates; the dates themselves always come from the filter.
    range_name: str = Query(default=""),
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """
    Download the Overview as a PDF — the same member and date filters, the same
    tasks (query_scoped_tasks, exactly what GET /projects returns to the
    Overview) and the same formulas as the page.
    """
    from bson import ObjectId
    from app.services.overview_report_service import build_pdf, describe_period, slug
    from app.services.worktime import load_holidays
    from app.services.ad_report_service import names_for as ar_names

    tasks, _ = await query_scoped_tasks(
        current_user, db,
        member_id=member_id, date_filter=date_filter, date_from=date_from, date_to=date_to,
    )

    async def team_names_for(ids) -> dict[str, str]:
        oids = [ObjectId(i) for i in {i for i in ids if i} if ObjectId.is_valid(i)]
        if not oids:
            return {}
        docs = await db["teams"].find({"_id": {"$in": oids}}, {"name": 1}).to_list(len(oids))
        return {str(d["_id"]): d.get("name", "") for d in docs}

    viewer = current_user.get("name") or current_user.get("email") or "you"
    visibility, uid, leader_team_ids = await _resolve_visibility(current_user, "", db)
    heading, scope_line, who = f"{viewer}'s overview", "", "mine"

    if member_id and visibility in ("all", "team", "leader_teams"):
        # Name the person only when the viewer may browse them — the same rule
        # query_scoped_tasks applies. A refused id gets an empty, nameless
        # report, so a download can't confirm that a user exists.
        allowed_teams: list[str] | None = None
        if visibility == "all":
            member_doc = await db["users"].find_one(
                {"_id": ObjectId(member_id)}, {"name": 1, "email": 1}
            ) if ObjectId.is_valid(member_id) else None
            if member_doc:
                mine = await db["teams"].find({"members.user_id": member_id}, {"_id": 1}).to_list(200)
                allowed_teams = [str(t["_id"]) for t in mine]
        else:
            allowed_teams = await _teams_shared_with(db, leader_team_ids or [], member_id) or None
            member_doc = await db["users"].find_one(
                {"_id": ObjectId(member_id)}, {"name": 1, "email": 1}
            ) if allowed_teams else None
        if allowed_teams is not None and member_doc:
            name = member_doc.get("name") or member_doc.get("email") or "Member"
            names = await team_names_for(allowed_teams)
            heading, who = f"{name}'s overview", slug(name)
            scope_line = ("Teams: " + ", ".join(sorted(names.values()))) if names else ""
        else:
            heading, who = "Member overview", "member"
    elif visibility == "all":
        scope_line = "Everyone's tasks, all teams"
    elif visibility == "leader_teams":
        names = await team_names_for(leader_team_ids or [])
        scope_line = ("Teams you lead: " + ", ".join(sorted(names.values()))) if names else ""
    else:
        scope_line = "Your tasks"

    period_label, period_file = describe_period(date_filter, date_from, date_to, range_name)
    team_names = await team_names_for(t.get("team_id") for t in tasks)

    # reportlab is CPU-bound; keep the event loop free for everyone else.
    pdf = await asyncio.to_thread(
        build_pdf, tasks=tasks, heading=heading, scope_line=scope_line,
        period_label=period_label, generated_by=viewer, team_names=team_names,
        holidays=await load_holidays(db),     # "Late by" skips company holidays, like Performance
        people=await ar_names(db, [t.get("assigned_to") for t in tasks if not t.get("assigned_to_name")]),
    )
    from app.utils.timezone import now_ist
    # "made-…" so a date range and the generation time never read as one run of dates.
    filename = f"overview_{who}_{period_file}_made-{now_ist().strftime('%Y-%m-%d-%H%M')}.pdf"
    return StreamingResponse(
        io.BytesIO(pdf),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("", status_code=201)
async def add_task(
    body: CreateTaskRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    # Every task-creation rule lives in the factory, so the batch endpoint and
    # the repeating-task scheduler create tasks by exactly the same rules.
    from app.services.task_factory import TaskRaiseError, raise_task

    try:
        task = await raise_task(db, body.model_dump(), current_user)
    except TaskRaiseError as exc:
        return error_response(exc.message, status_code=exc.status_code)
    return success_response(data=task, message="Task created", status_code=201)


# ── Multiple assignees + repeating tasks ─────────────────────────────────────
# Registered BEFORE "/{task_id}" routes so "recurring" is never read as an id.

@router.post("/batch", status_code=201)
async def add_task_batch(
    body: BatchCreateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """
    One task for several people — each gets their own copy — optionally
    repeating daily / weekly / monthly. Every copy goes through
    task_factory.raise_task, the same path as POST /projects.

    The form only calls this for 2+ people or a repeat; one person with no
    repeat still uses POST /projects, unchanged.
    """
    import uuid

    from app.services import recurrence as rec
    from app.services.task_factory import TaskRaiseError, raise_task

    assignees, names, err = await rec.validate_assignees(db, body.assignees)
    if err:
        return error_response(err, status_code=422)

    template = body.model_dump(exclude={"assignees", "repeat", "assigned_to", "assigned_to_name"})
    uid = str(current_user["_id"])

    # Mirrors raise_task: work for anyone but yourself needs a team. Checked up
    # front so a mixed list can't half-succeed (you first, everyone else refused).
    if not (template.get("team_id") or "").strip() and any(a != uid for a in assignees):
        return error_response("Please select a team.", status_code=422)

    # ── Repeating ─────────────────────────────────────────────────────────────
    if body.repeat:
        r = body.repeat
        # Daily skips Sundays unless the leader says otherwise.
        skip_sundays = r.frequency == "daily" and (r.skip_sundays is not False)
        msg = rec.validate_repeat(r.frequency, r.count, r.due_offset_days, r.weekday, r.month_day, r.weekdays,
                                  r.skip_sundays)
        if msg:
            return error_response(msg, status_code=422)
        if not (template.get("title") or "").strip():
            return error_response("Task name is required.", status_code=422)
        if not await rec.can_create_series(current_user, template.get("team_id"), db):
            return error_response("Only a team leader can set up repeating tasks.", status_code=403)

        today = rec.today_ist()
        starts = rec.first_date(r.frequency, today, r.weekday, r.month_day, r.weekdays, skip_sundays)
        if starts > today:
            # Nothing is created today, so check now what the first copy would
            # trip over later (raise_task's approver rule) rather than letting the
            # series pause itself on its first day.
            approver = (template.get("approver_id") or "").strip()
            if approver:
                from app.services import workflow
                if not await workflow.can_assign_to_others(current_user, template.get("team_id"), db):
                    return error_response("Only a team leader can choose who approves a task.", status_code=403)
                if not await workflow.is_team_member(db, template.get("team_id"), approver):
                    return error_response("The approver must be a leader or member of the selected team.", status_code=422)

        series, result = await rec.create_series(
            db, template, assignees, r.frequency, r.count, r.due_offset_days, current_user,
            weekday=r.weekday, month_day=r.month_day, weekdays=r.weekdays, skip_sundays=skip_sundays,
        )
        if not result["created"] and starts > today:
            return success_response(
                data={"tasks": [], "errors": [], "series": rec.serialize_series(series, names)},
                message=f"Repeating task set — the first task is created on {starts.strftime('%a')} {starts.day} {starts.strftime('%b')}",
                status_code=201,
            )
        if not result["created"]:
            # Nobody could get even the first copy — don't leave a series behind
            # that would fail the same way every day.
            await db["recurring_tasks"].delete_one({"_id": series["_id"]})
            reason = result["paused_reason"] or "Could not create the task."
            return error_response(reason, status_code=422)
        n = len(result["created"])
        return success_response(
            data={"tasks": result["created"], "errors": result["errors"],
                  "series": rec.serialize_series(series, names)},
            message=f"Repeating task started — {n} task{'s' if n != 1 else ''} created today",
            status_code=201,
        )

    # ── Once, several people ──────────────────────────────────────────────────
    batch_id = uuid.uuid4().hex if len(assignees) > 1 else None
    created, errors = [], []
    for a in assignees:
        data = dict(template)
        data.update({"assigned_to": a, "assigned_to_name": names.get(a, "")})
        if batch_id:
            data["batch_id"] = batch_id
        try:
            created.append(await raise_task(db, data, current_user))
        except TaskRaiseError as exc:
            if not created:
                # Failed on the first person: a problem with the task itself
                # (title, team, approver…). Nothing was created — answer exactly
                # as a single create would.
                return error_response(exc.message, status_code=exc.status_code)
            errors.append({"user_id": a, "name": names.get(a, ""), "message": exc.message})
    n = len(created)
    return success_response(
        data={"tasks": created, "errors": errors, "series": None},
        message=f"{n} task{'s' if n != 1 else ''} created",
        status_code=201,
    )


async def _assignee_names(db: AsyncIOMotorDatabase, series_docs: list[dict]) -> dict[str, str]:
    from bson import ObjectId
    ids = {a for s in series_docs for a in s.get("assignees", []) if ObjectId.is_valid(a)}
    if not ids:
        return {}
    users = await db["users"].find(
        {"_id": {"$in": [ObjectId(i) for i in ids]}}, {"name": 1}
    ).to_list(len(ids))
    return {str(u["_id"]): u.get("name", "") for u in users}


@router.get("/recurring")
async def list_recurring(
    status: str = Query(default=""),
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """Repeating series the caller can manage: their own, their teams', or all (admins)."""
    from app.services import recurrence as rec

    uid = str(current_user["_id"])
    if rec._is_elevated(current_user):
        query: dict = {}
    else:
        led = await db["teams"].find(
            {"members": {"$elemMatch": {"user_id": uid, "role": "leader"}}}, {"_id": 1}
        ).to_list(500)
        query = {"$or": [{"created_by": uid}, {"team_id": {"$in": [str(t["_id"]) for t in led]}}]}
    if status:
        query["status"] = status
    docs = await db["recurring_tasks"].find(query).sort("created_at", -1).to_list(500)
    rank = {"active": 0, "paused": 1, "completed": 2, "stopped": 3}
    docs.sort(key=lambda d: rank.get(d.get("status"), 9))      # stable: newest first within each
    names = await _assignee_names(db, docs)
    return success_response(data=[rec.serialize_series(d, names) for d in docs],
                            message="Repeating tasks retrieved")


@router.get("/recurring/{series_id}")
async def get_recurring(
    series_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """One series, for those a copy involves or who manage it; managing is checked on PATCH."""
    from bson import ObjectId
    from app.services import recurrence as rec

    if not ObjectId.is_valid(series_id):
        return error_response("Repeating task not found.", status_code=404)
    s = await db["recurring_tasks"].find_one({"_id": ObjectId(series_id)})
    # Same answer as a missing id, so a stranger can't confirm a series exists.
    if not s or not await rec.can_view_series(current_user, s, db):
        return error_response("Repeating task not found.", status_code=404)
    data = rec.serialize_series(s, await _assignee_names(db, [s]))
    data["can_manage"] = await rec.can_manage_series(current_user, s, db)
    return success_response(data=data, message="Repeating task retrieved")


@router.patch("/recurring/{series_id}")
async def update_recurring(
    series_id: str,
    body: UpdateRecurringRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """Pause / resume / stop, or edit FUTURE copies. Copies already created never change."""
    from datetime import datetime, timezone
    from bson import ObjectId
    from app.services import recurrence as rec

    if not ObjectId.is_valid(series_id):
        return error_response("Repeating task not found.", status_code=404)
    s = await db["recurring_tasks"].find_one({"_id": ObjectId(series_id)})
    if not s:
        return error_response("Repeating task not found.", status_code=404)
    if not await rec.can_manage_series(current_user, s, db):
        return error_response("You can't change this repeating task.", status_code=403)

    ended = s.get("status") in ("completed", "stopped")
    updates: dict = {}
    if body.title is not None:
        if not body.title.strip():
            return error_response("Task name is required.", status_code=422)
        updates["title"] = body.title.strip()
    if body.description is not None:
        updates["description"] = body.description
    if body.priority is not None:
        if body.priority not in ("low", "medium", "high"):
            return error_response("Priority must be low, medium or high.", status_code=422)
        updates["priority"] = body.priority
    if body.due_offset_days is not None:
        msg = rec.validate_repeat(s["frequency"], None, body.due_offset_days)
        if msg:
            return error_response(msg, status_code=422)
        updates["due_offset_days"] = body.due_offset_days
    if body.assignees is not None:
        ids, _, err = await rec.validate_assignees(db, body.assignees)
        if err:
            return error_response(err, status_code=422)
        updates["assignees"] = ids

    if body.skip_sundays is not None and s.get("frequency") != "daily":
        return error_response("Skipping Sundays is for a daily task.", status_code=422)

    if updates or (body.skip_sundays is not None and body.skip_sundays != rec.skips_sundays(s)):
        if ended:
            return error_response("This repeating task has ended and can't be edited.", status_code=409)
    if updates:
        updates["updated_at"] = datetime.now(timezone.utc)
        await db["recurring_tasks"].update_one({"_id": s["_id"]}, {"$set": updates})
        s = await db["recurring_tasks"].find_one({"_id": s["_id"]})
    if body.skip_sundays is not None and body.skip_sundays != rec.skips_sundays(s):
        if not await rec.set_skip_sundays(db, s, body.skip_sundays):
            return error_response("This repeating task just changed — refresh and try again.", status_code=409)
        s = await db["recurring_tasks"].find_one({"_id": s["_id"]})
        if s.get("status") == "active":
            await rec.advance_series(db, s["_id"])      # today's copy now, if today is a day again

    if body.action == "pause":
        if s["status"] != "active":
            return error_response("Only an active repeating task can be paused.", status_code=409)
        await db["recurring_tasks"].update_one(
            {"_id": s["_id"], "status": "active"},
            {"$set": {"status": "paused",
                      "paused_reason": f"Paused by {current_user.get('name', 'a leader')}",
                      "updated_at": datetime.now(timezone.utc)}},
        )
    elif body.action == "resume":
        if s["status"] != "paused":
            return error_response("Only a paused repeating task can be resumed.", status_code=409)
        await rec.resume_series(db, s)
    elif body.action == "stop":
        if ended:
            return error_response("This repeating task has already ended.", status_code=409)
        await db["recurring_tasks"].update_one(
            {"_id": s["_id"]},
            {"$set": {"status": "stopped", "next_date": None,
                      "updated_at": datetime.now(timezone.utc)}},
        )

    s = await db["recurring_tasks"].find_one({"_id": s["_id"]})
    data = rec.serialize_series(s, await _assignee_names(db, [s]))
    data["can_manage"] = True
    return success_response(data=data, message="Repeating task updated")


@router.get("/leader/queue")
async def leader_queue(
    search: str = Query(default=""),
    priority: str = Query(default=""),
    date_filter: str = Query(default=""),   # today|this_week|this_month|this_year|custom
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    assigned: str = Query(default=""),      # "assigned" | "unassigned"
    scope: str = Query(default=""),         # assigned_to_me | needs_my_approval | created_by_me
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """
    Leader Desk feed (team leaders + admins):
      - review:   pending_review tasks from teams the user leads
      - incoming: new (pending) **unassigned** work in those teams — the
                  "Assign Work" queue, i.e. work still waiting to be distributed
      - teams:    the led teams with their members (for the assign dropdown)
    """
    from bson import ObjectId
    from app.services.project_service import _serialize

    uid = str(current_user["_id"])
    role_doc   = current_user.get("_role") or {}
    role_name  = role_doc.get("role_name", "")
    # SA / Admin / Coordinator see all teams' queues; Team Leaders see only their led teams
    is_elevated = role_name in ("Super Admin", "Admin", "Coordinator")

    if is_elevated:
        teams = await db["teams"].find({}).to_list(500)
    else:
        teams = await db["teams"].find(
            {"members": {"$elemMatch": {"user_id": uid, "role": "leader"}}}
        ).to_list(500)

    # Teams this user is standing in for (a leader away handed them the desk).
    from app.services import standin_service as _standin
    standin_pairs = [] if is_elevated else await _standin.live_pairs_for_standin(db, uid)
    standin_live: dict = {}
    for _t, _d in standin_pairs:          # per team, the hand-over that grants the most
        if _t not in standin_live or (_d.get("can_review") and not standin_live[_t].get("can_review")):
            standin_live[_t] = _d
    led_ids = {str(t["_id"]) for t in teams}
    standin_only = [t for t in standin_live if t not in led_ids]
    if standin_only:
        teams = teams + await db["teams"].find(
            {"_id": {"$in": [ObjectId(t) for t in standin_only]}}).to_list(50)

    if not teams:
        return success_response(
            data={"is_leader": is_elevated, "review": [], "incoming": [], "reedit": [], "teams": [],
                  "standin": [], "led_team_ids": []},
            message="Leader queue",
        )

    team_ids = [str(t["_id"]) for t in teams]
    # Pending Reviews: teams you lead, plus teams you stand in for with review rights.
    review_team_ids = [t for t in team_ids if t in led_ids or (t in standin_live and standin_live[t].get("can_review"))]

    # Resolve member names for the assign dropdown
    member_ids = {m["user_id"] for t in teams for m in t.get("members", [])}
    valid = [ObjectId(i) for i in member_ids if ObjectId.is_valid(i)]
    users = await db["users"].find({"_id": {"$in": valid}}, {"name": 1, "email": 1}).to_list(1000)
    name_map = {str(u["_id"]): (u.get("name") or u.get("email", "")) for u in users}

    teams_out = [{
        "id": str(t["_id"]),
        "name": t.get("name", ""),
        "color": t.get("color", "#6366f1"),
        "members": [
            {"id": m["user_id"], "name": name_map.get(m["user_id"], ""), "role": m.get("role", "member")}
            for m in t.get("members", [])
        ],
    } for t in teams]

    # ── Shared filters across all three desks ─────────────────────────────────
    # Built once and merged into each query, so a search or a date range means
    # the same thing on every tab rather than only on the one it was added to.
    from app.utils.timezone import ist_period_start_utc, ist_day_start_utc, ist_day_end_utc

    def _filters() -> dict:
        f: dict = {}
        if search:
            f["$or"] = [
                {"title": {"$regex": search, "$options": "i"}},
                {"description": {"$regex": search, "$options": "i"}},
            ]
        if priority:
            f["priority"] = priority
        if date_filter == "custom":
            # Same parsing as list_tasks: these arrive as "YYYY-MM-DD" strings
            # and the helpers take a date, not a string.
            from datetime import datetime as _dt
            rng = {}
            try:
                if date_from:
                    rng["$gte"] = ist_day_start_utc(_dt.strptime(date_from, "%Y-%m-%d").date())
                if date_to:
                    rng["$lte"] = ist_day_end_utc(_dt.strptime(date_to, "%Y-%m-%d").date())
            except ValueError:
                rng = {}   # a malformed date should not silently hide everything
            if rng:
                f["created_at"] = rng
        elif date_filter:
            start = ist_period_start_utc(date_filter)
            if start:
                f["created_at"] = {"$gte": start}
        # Same three quick scopes as the Projects board, so the chips mean the
        # same thing on both screens.
        if scope == "assigned_to_me":
            f.setdefault("$and", []).append({"assigned_to": uid})
        elif scope == "created_by_me":
            f["created_by"] = uid
        elif scope == "needs_my_approval":
            # Waiting on you specifically. The Review desk is already
            # pending_review, so this narrows it to tasks you were named on;
            # on the other desks it correctly yields nothing.
            f["approver_id"] = uid
        return f

    # Called per query, not shared: the dict carries a mutable $and list, and
    # spreading one instance into all three desks would let an append in the
    # second leak into the third.

    def _in_scope(q: dict, ids: list[str] | None = None) -> dict:
        """
        Restrict a desk to the teams in view — plus, for elevated roles, work
        that belongs to no team at all.

        A task can be raised with no team (work you take on yourself), and such
        a task has no team leader to own it. Matching on team alone therefore
        hid it from every desk, so nobody could see it to approve it and it sat
        in review forever. There is no leader to route it to, so it lands with
        the admins, who may approve anything anyway.

        Nested under $and rather than written to `team_id`: _filters() already
        owns a top-level $or for `search`, and a second one would silently drop
        the search terms.
        """
        scope: dict = {"team_id": {"$in": ids if ids is not None else team_ids}}
        if is_elevated:
            scope = {"$or": [
                {"team_id": {"$in": team_ids}},
                {"team_id": {"$in": ["", None]}},
                {"team_id": {"$exists": False}},
            ]}
        q.setdefault("$and", []).append(scope)
        return q

    review_q = _in_scope({"status": "pending_review", **_filters()}, None if is_elevated else review_team_ids)
    # Teams you review only as a stand-in: never your own submissions (a leader approves those).
    standin_review_teams = [t for t in review_team_ids if t not in led_ids] if not is_elevated else []
    if standin_review_teams:
        review_q.setdefault("$and", []).append(
            {"$or": [{"team_id": {"$nin": standin_review_teams}}, {"assigned_to": {"$ne": uid}}]})
    review = await db["project_tasks"].find(review_q).sort("updated_at", -1).to_list(500)

    # Only work that is still UNASSIGNED belongs in the "Assign Work" queue.
    # Once a leader assigns a task — including to themselves — it is distributed
    # and leaves this queue, showing up on the assignee's board instead.
    # (Previously this also matched `assigned_to == uid`, which trapped a
    #  leader's self-assigned work here forever and made self-assign look broken.)
    # `assigned` widens this beyond the default unassigned-only view, so a
    # leader can also look at work they have already handed out.
    incoming_q: dict = _in_scope({"status": "pending", **_filters()})
    # Nested under $and rather than assigned to the key directly: a scope like
    # assigned_to_me has already set `assigned_to`, and writing it again here
    # silently threw that away — the chip appeared active while the desk went
    # on listing unassigned work.
    if assigned == "assigned":
        incoming_q.setdefault("$and", []).append({"assigned_to": {"$nin": ["", None]}})
    elif assigned != "all":
        incoming_q.setdefault("$and", []).append({"assigned_to": {"$in": ["", None]}})
    incoming = await db["project_tasks"].find(incoming_q).sort("created_at", -1).to_list(500)

    # Reedit desk — tasks returned for revision that now live in one of this
    # leader's teams. When a leader routes a task to another team and that team
    # sends it back to reedit, it is returned to the routing leader's team (see
    # edit_task), so it surfaces here for the leader who originally routed it.
    reedit = await db["project_tasks"].find(
        _in_scope({"status": "reedit", **_filters()})
    ).sort("updated_at", -1).to_list(500)

    return success_response(
        data={
            "is_leader": True,
            "review":   [_serialize(t) for t in review],
            "incoming": [_serialize(t) for t in incoming],
            "reedit":   [_serialize(t) for t in reedit],
            "teams":    teams_out,
            # Teams on this desk only because you stand in for their leader.
            # One row per (team, away leader) — a person may stand in for two leaders.
            "standin": [{
                "team_id": t, "team_name": next((x.get("name", "") for x in teams if str(x["_id"]) == t), ""),
                "leader_name": d.get("leader_name", ""),
                "end_date": d.get("end_date"),
                "can_review": bool(d.get("can_review")),
            } for t, d in standin_pairs if t in standin_only],
            "led_team_ids": sorted(led_ids) if not is_elevated else team_ids,
        },
        message="Leader queue",
    )



_ELEVATED_ROLES = ("Super Admin", "Admin", "Coordinator")


async def _can_view_task(db, user: dict, doc: dict) -> bool:
    """Admin roles, the assignee, the creator, or any member of the task's team."""
    from bson import ObjectId
    uid = str(user["_id"])
    if (user.get("_role") or {}).get("role_name", "") in _ELEVATED_ROLES:
        return True
    if uid in (doc.get("assigned_to", ""), doc.get("created_by", "")):
        return True
    if doc.get("team_id") and ObjectId.is_valid(doc["team_id"]):
        team = await db["teams"].find_one({"_id": ObjectId(doc["team_id"])}, {"members": 1})
        if team and any(m.get("user_id") == uid for m in team.get("members", [])):
            return True
    return False


async def _can_delete_task(db, user: dict, doc: dict) -> bool:
    """Admin roles, whoever created it, or a leader of its team — not the assignee or teammates."""
    from bson import ObjectId
    uid = str(user["_id"])
    if (user.get("_role") or {}).get("role_name", "") in _ELEVATED_ROLES or doc.get("created_by") == uid:
        return True
    if doc.get("team_id") and ObjectId.is_valid(doc["team_id"]):
        return bool(await db["teams"].find_one(
            {"_id": ObjectId(doc["team_id"]), "members": {"$elemMatch": {"user_id": uid, "role": "leader"}}}, {"_id": 1}))
    return False


@router.get("/{task_id}")
async def get_task_detail(
    task_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    """
    Full detail for a single task (used by the detail modal, incl. from chat
    task references). Visible to elevated roles, the assignee, the creator, or
    any member of the task's team.
    """
    from bson import ObjectId
    from bson.errors import InvalidId
    from app.services.project_service import _serialize

    try:
        oid = ObjectId(task_id)
    except InvalidId:
        return error_response("Invalid task ID", status_code=422)
    doc = await db["project_tasks"].find_one({"_id": oid})
    if not doc:
        return error_response("Task not found", status_code=404)

    if not await _can_view_task(db, current_user, doc):
        return error_response("You don't have access to this task", status_code=403)

    # Aggregate the full routing-chain history (across every team the task
    # passed through) plus a compact team-flow summary.
    from app.services.project_service import get_chain_history
    merged_history, team_flow = await get_chain_history(db, doc)
    out = _serialize(doc)
    out["history"] = merged_history
    out["team_flow"] = team_flow
    return success_response(data=out, message="Task retrieved")


@router.put("/{task_id}")
async def edit_task(
    task_id: str,
    body: UpdateTaskRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    from bson import ObjectId
    from bson.errors import InvalidId
    from app.services import workflow

    updates = body.model_dump(exclude_none=True)
    new_status = updates.get("status")
    destination_team_id = updates.pop("destination_team_id", None)
    next_leader_id   = updates.pop("next_leader_id", None)
    next_leader_name = updates.pop("next_leader_name", None)
    next_approver_id   = updates.pop("next_approver_id", None)
    next_approver_name = updates.pop("next_approver_name", None)
    transfer_to_id   = updates.pop("transfer_to_id", None)
    transfer_to_name = updates.pop("transfer_to_name", None)
    transfer_reason  = (updates.pop("transfer_reason", "") or "").strip()
    verify_users  = updates.pop("verify_users", None)
    verify_teams  = updates.pop("verify_teams", None)
    project_id    = updates.pop("project_id", None)
    project_ids   = updates.pop("project_ids", None)

    try:
        oid = ObjectId(task_id)
    except InvalidId:
        return error_response("Invalid task ID", status_code=422)

    current = await db["project_tasks"].find_one({"_id": oid})
    if not current:
        return error_response("Task not found", status_code=404)
    # Same rule as viewing it. Every finer rule below (approve, assign,
    # transfer…) still applies on top; this only shuts out strangers, who
    # could previously rename or re-status any task by its id.
    if not await _can_view_task(db, current_user, current):
        return error_response("You don't have access to this task", status_code=403)

    # Projects: project_ids ([] clears) or the older single project_id ("" clears).
    # Several — setting them, or touching a task that already has several — is
    # for team leaders and admins. (Empty values rather than $unset: update_task only $sets.)
    if project_ids is not None or project_id is not None:
        from app.services import task_project_service as tps
        try:
            projects = await tps.resolve_many(db, project_ids if project_ids is not None else ([project_id] if project_id else []),
                                              already=tps.task_projects(current))
        except tps.ProjectError as exc:
            return error_response(exc.message, status_code=exc.status_code)
        if (len(projects) > 1 or len(tps.task_projects(current)) > 1) and not await tps.can_manage(db, current_user):
            return error_response("Only a team leader can change a task's projects when there's more than one.", status_code=403)
        updates.update(tps.project_fields(projects))
    cur_status = current.get("status", "pending")

    # Enforce the workflow state machine on any status change
    if new_status and new_status != cur_status:
        if not workflow.is_allowed(cur_status, new_status):
            return error_response(workflow.transition_error(cur_status, new_status), status_code=400)
        # Approve / send-to-reedit (leaving pending_review) is leader/admin only
        if cur_status in workflow.LEADER_ONLY_FROM:
            if not await workflow.can_approve(current_user, current, db):
                if current.get("assigned_to") == str(current_user["_id"]):
                    from app.services.standin_service import standing_in_for as _standing_in_for
                    if await _standing_in_for(db, str(current_user["_id"]), current.get("team_id"), review=True):
                        return error_response(
                            "You can't approve or send back your own work — a team leader will.", status_code=403)
                return error_response(
                    "Only a team leader can approve a task or send it to reedit.",
                    status_code=403,
                )
        # Verification gate. Applies to approval only — sending work back for
        # rework while people are still checking it is perfectly reasonable.
        if new_status == "approved" and not workflow.all_verified(current):
            waiting = workflow.pending_verifiers(current)
            names = ", ".join(v.get("name") or "someone" for v in waiting[:4])
            more = f" and {len(waiting) - 4} more" if len(waiting) > 4 else ""
            return error_response(
                f"Still waiting on verification from {names}{more}.",
                status_code=400,
            )
        # Sending to reedit requires a reason
        if new_status == "reedit":
            if not (updates.get("reedit_reason") or "").strip():
                return error_response("Please add a reason for sending this task to reedit.", status_code=400)
        else:
            # leaving/entering any other state clears a stale reedit reason
            updates.setdefault("reedit_reason", "")
        # "one started task per person" — bump the assignee's other started task
        if new_status == "started":
            await workflow.bump_other_started(db, current)

        # Apply timing update for this transition
        from datetime import datetime, timezone as tz
        updates["timing"] = workflow.apply_timing(
            cur_status, new_status, current.get("timing"), datetime.now(tz.utc)
        )

    # Reassigning is open to anyone on the task's team.
    if "assigned_to" in updates and updates["assigned_to"] != current.get("assigned_to"):
        if not await workflow.can_assign_task(current_user, current.get("team_id"), db):
            return error_response(
                "You must be a member of this task's team to assign it.", status_code=403
            )

    # Changing who approves a task grants approval rights, so it is gated the
    # same way. Note can_assign_to_others deliberately does NOT include the
    # named approver, so an approver cannot re-point approval at someone else
    # (or keep it on themselves after a leader revokes it).
    if "approver_id" in updates and (updates.get("approver_id") or "") != (current.get("approver_id") or ""):
        if not await workflow.can_assign_to_others(current_user, current.get("team_id"), db):
            return error_response(
                "Only a team leader can choose who approves a task.", status_code=403
            )
        new_approver = (updates.get("approver_id") or "").strip()
        if new_approver:
            if not await workflow.is_team_member(db, current.get("team_id"), new_approver):
                return error_response(
                    "The approver must be a leader or member of this task's team.",
                    status_code=422,
                )
            updates["approver_id"] = new_approver
        else:
            # Clearing the approver falls back to leader-only approval.
            updates["approver_id"] = ""
            updates["approver_name"] = ""

    # ── Reedit return-to-origin ────────────────────────────────────────────────
    # When a leader sends a *routed* task back to reedit, it returns to the
    # leader (and team) that routed it, appearing in their Leader Desk › Reedit.
    # Only a leader/admin of the current team may return it.
    if new_status == "reedit" and current.get("origin_team_id"):
        origin_team_id = current.get("origin_team_id") or ""
        if origin_team_id and origin_team_id != current.get("team_id"):
            from app.services.standin_service import standing_in_for as _standing_in_for
            if not (await workflow.can_approve(current_user, current, db)
                    or await _standing_in_for(db, str(current_user["_id"]), current.get("team_id"))):
                return error_response(
                    "Only a team leader can send a task back to reedit.",
                    status_code=403,
                )
            from bson import ObjectId as _OID
            returning_team_name = ""
            if current.get("team_id") and _OID.is_valid(current["team_id"]):
                _rt = await db["teams"].find_one({"_id": _OID(current["team_id"])}, {"name": 1})
                returning_team_name = (_rt or {}).get("name", "")
            # Send it home: origin team, unassigned so that leader can redistribute.
            updates["team_id"] = origin_team_id
            updates["assigned_to"] = ""
            updates["assigned_to_name"] = ""
            updates["former_team_name"] = returning_team_name
            updates["former_assigned_to_name"] = (
                current.get("assigned_to_name", "") or current.get("assigned_to", "")
            )

    # ── Peer transfer ─────────────────────────────────────────────────────────
    # Handing your own work to a teammate. Allowed from ANY status: a handover
    # is about who does the work, not where the task sits in the workflow, so
    # it does not touch `status` and never bypasses the state machine above.
    transfer_from_id = ""
    transfer_from_name = ""
    # actor_* are assigned further down for the notification block; the history
    # write below needs them here.
    actor_id   = str(current_user["_id"])
    actor_name = current_user.get("name", "")
    if transfer_to_id:
        if not await workflow.can_transfer_own_task(current_user, current, db):
            return error_response(
                "You can only transfer a task that is assigned to you.", status_code=403
            )
        if not transfer_reason:
            return error_response(
                "Please add a reason for transferring this task.", status_code=400
            )
        if transfer_to_id == current.get("assigned_to"):
            return error_response(
                "This task is already assigned to that person.", status_code=400
            )
        if not ObjectId.is_valid(transfer_to_id):
            return error_response("Invalid user ID", status_code=422)
        # Keep the work inside its team — otherwise a transfer becomes a way to
        # push a task onto someone who can't even see the board it lives on.
        if current.get("team_id") and not await workflow.is_team_member(
            db, current.get("team_id"), transfer_to_id
        ):
            return error_response(
                "You can only transfer to a member of this task's team.", status_code=422
            )
        target = await db["users"].find_one({"_id": ObjectId(transfer_to_id)}, {"name": 1})
        if not target:
            return error_response("That user no longer exists.", status_code=422)

        transfer_from_id = current.get("assigned_to", "") or ""
        transfer_from_name = current.get("assigned_to_name", "") or transfer_from_id
        resolved_name = transfer_to_name or target.get("name", "")

        from datetime import datetime, timezone as _tz
        updates["assigned_to"] = transfer_to_id
        updates["assigned_to_name"] = resolved_name
        updates["transfer_reason"] = transfer_reason
        await db["project_tasks"].update_one(
            {"_id": oid},
            {"$push": {"history": {
                "action":      "transferred",
                "actor_id":    actor_id,
                "actor_name":  actor_name,
                "timestamp":   datetime.now(_tz.utc),
                "from_status": cur_status,
                "to_status":   cur_status,
                "note":        (
                    f"Transferred from {transfer_from_name or 'unassigned'} "
                    f"to {resolved_name} — {transfer_reason}"
                ),
                "team_id":     current.get("team_id", ""),
            }}},
        )

    # ── Verifier selection ────────────────────────────────────────────────────
    # Stored as chosen; teams stay as team ids and are expanded later, so the
    # roster is resolved when people are actually asked rather than frozen at
    # the moment someone happened to fill the field in.
    if verify_users is not None or verify_teams is not None:
        if not await workflow.can_assign_task(current_user, current.get("team_id"), db):
            return error_response(
                "You must be a member of this task's team to set verifiers.",
                status_code=403,
            )
        if verify_users is not None:
            updates["verify_users"] = [u for u in verify_users if u]
            # Naming someone again by hand undoes an earlier "Remove verifier".
            excluded = current.get("verify_excluded") or []
            if any(u in excluded for u in updates["verify_users"]):
                updates["verify_excluded"] = [x for x in excluded if x not in updates["verify_users"]]
        if verify_teams is not None:
            updates["verify_teams"] = [t for t in verify_teams if t]

    # ── Entering review: require the note, and keep the screenshots ──────────
    # The note is what the approver reads first, so it is enforced here and not
    # only in the UI — an API caller must not be able to hand in work with no
    # word about what was done.
    if new_status == "pending_review" and new_status != cur_status:
        note = (body.caption if body.caption is not None else current.get("caption", "")) or ""
        if not note.strip():
            return error_response(
                "Add a note saying what you completed before submitting for review.",
                status_code=422,
            )
        if body.submission_attachments is not None:
            # Persist `key`, not the read-time signed URL the client sent back.
            updates["submission_attachments"] = canonicalize_attachments(
                [a.model_dump() for a in body.submission_attachments]
            )

    # ── Entering review: expand the verifier list and ask them ────────────────
    # Only those who rejected are re-armed; anyone who already passed is not
    # asked to look at the same work twice.
    verifiers_to_notify: list[dict] = []
    if new_status == "pending_review" and new_status != cur_status:
        chosen_users = updates.get("verify_users", current.get("verify_users") or [])
        chosen_teams = updates.get("verify_teams", current.get("verify_teams") or [])
        fresh = await workflow.resolve_verifiers(
            db, chosen_users, chosen_teams,
            exclude_user_id=current.get("assigned_to", "") or "",
        )
        # Someone taken off with "Remove verifier" stays off on resubmission,
        # even when a team they are in is still chosen.
        excluded = set(updates.get("verify_excluded", current.get("verify_excluded") or []))
        fresh = [v for v in fresh if v["user_id"] not in excluded]
        merged = workflow.merge_verifications(current.get("verifications") or [], fresh)
        updates["verifications"] = merged
        verifiers_to_notify = [
            v for v in merged if v.get("status") == workflow.VERIFY_PENDING
        ]

    # ── Verifiers changed while the task is already in review (2026-11-28) ────
    # The round under way was fixed when the task was submitted. People added now
    # are asked straight away; nobody is taken off this way — clearing the field
    # here only changes the next round. Taking someone off the round under way is
    # "Remove verifier" (Admin, Coordinator, Super Admin), so a leader cannot drop
    # the checker and approve alone.
    elif (
        cur_status == "pending_review"
        and new_status in (None, "pending_review")
        and (verify_users is not None or verify_teams is not None)
    ):
        chosen_users = updates.get("verify_users", current.get("verify_users") or [])
        chosen_teams = updates.get("verify_teams", current.get("verify_teams") or [])
        fresh = await workflow.resolve_verifiers(
            db, chosen_users, chosen_teams,
            exclude_user_id=current.get("assigned_to", "") or "",
        )
        excluded = set(updates.get("verify_excluded", current.get("verify_excluded") or []))
        existing = current.get("verifications") or []
        have = {v.get("user_id") for v in existing}
        added = [v for v in fresh if v["user_id"] not in have and v["user_id"] not in excluded]
        if added:
            updates["verifications"] = existing + added
            verifiers_to_notify = added

    task = await update_task(db, task_id, updates)
    if not task:
        return error_response("Task not found", status_code=404)

    # Ask the verifiers, once the submission has actually landed.
    if verifiers_to_notify:
        from app.services.notification_service import push_notification
        from app.config import settings as _settings
        title = task.get("title", "Task")
        for v in verifiers_to_notify:
            try:
                await push_notification(
                    db, v["user_id"], "verify_requested",
                    "A task needs your verification",
                    f'{actor_name} submitted "{title}" and needs you to verify it.',
                    {
                        "task_id": task_id,
                        "task_title": title,
                        "team_id": current.get("team_id", ""),
                        "verify_url": f"{_settings.frontend_url}/verify/{task_id}",
                    },
                )
            except Exception as exc:
                print(f"[verify] notify failed for {v['user_id']}: {exc}", flush=True)

    # Tell both sides. Fired after the write so neither is told about a change
    # that failed to land.
    if transfer_to_id:
        title = task.get("title", "Task")
        meta = {
            "task_id": task_id,
            "task_title": title,
            "team_id": current.get("team_id", ""),
        }
        from app.services.notification_service import push_notification
        try:
            await push_notification(
                db, transfer_to_id, "task_transferred",
                "A task was transferred to you",
                f'{actor_name} transferred "{title}" to you — {transfer_reason}',
                meta,
            )
            # Both sides get a record, including whoever initiated it — the
            # point is that a handover is documented for each party, not just
            # that the recipient is alerted.
            if transfer_from_id:
                you_did_it = transfer_from_id == actor_id
                await push_notification(
                    db, transfer_from_id, "task_transferred",
                    "You transferred a task" if you_did_it
                    else "A task was transferred away from you",
                    (
                        f'You transferred "{title}" to {updates["assigned_to_name"]} '
                        f'— {transfer_reason}'
                        if you_did_it else
                        f'{actor_name} transferred "{title}" to '
                        f'{updates["assigned_to_name"]} — {transfer_reason}'
                    ),
                    meta,
                )
        except Exception as exc:
            # Never fail the transfer itself over a notification.
            print(f"[transfer] notification failed: {exc}", flush=True)

    # ── Append audit history (tagged with the team the action happened in) ──────
    # `current` still holds the pre-update team, so a reedit that returns a task
    # to its origin team is correctly attributed to the team that raised it.
    from datetime import datetime as _dtm, timezone as _tz
    acting_team_id = current.get("team_id") or ""
    acting_team_name = ""
    if acting_team_id and ObjectId.is_valid(acting_team_id):
        _t = await db["teams"].find_one({"_id": ObjectId(acting_team_id)}, {"name": 1})
        acting_team_name = (_t or {}).get("name", "")
    # Acting for an away leader? Say so in the history.
    _as_standin = ""
    if (acting_team_id and ObjectId.is_valid(acting_team_id) and not current_user.get("_auto_approval")
            and (current_user.get("_role") or {}).get("role_name", "") not in _ELEVATED_ROLES
            and ((new_status and new_status != cur_status and new_status in ("approved", "reedit"))
                 or (updates.get("assigned_to") and updates["assigned_to"] != actor_id
                     and updates["assigned_to"] != current.get("assigned_to")))):
        if not await db["teams"].find_one({"_id": ObjectId(acting_team_id),
                                           "members": {"$elemMatch": {"user_id": actor_id, "role": "leader"}}}, {"_id": 1}):
            from app.services.standin_service import standing_in_for as _standing_in_for
            _sd = await _standing_in_for(db, actor_id, acting_team_id)
            _as_standin = (_sd or {}).get("leader_name", "")
    _sfx = f" · as stand-in for {_as_standin}" if _as_standin else ""
    _hist: list[dict] = []
    if new_status and new_status != cur_status:
        _hist.append({
            "action":      new_status,
            "actor_id":    actor_id,
            "actor_name":  actor_name,
            "timestamp":   _dtm.now(_tz.utc),
            "from_status": cur_status,
            "to_status":   new_status,
            "note":        ((((updates.get("reedit_reason") or "") + _sfx) or None) if new_status == "reedit"
                            else ("Auto-approved" if current_user.get("_auto_approval")
                                  else (f"As stand-in for {_as_standin}" if _as_standin else None))),
            # Set by auto_approve_service when it approves in a leader's name; the
            # Performance report leaves these out of the leader's "time to approve".
            **({"auto": True} if current_user.get("_auto_approval") and new_status == "approved" else {}),
            "team_id":     acting_team_id,
            "team_name":   acting_team_name,
        })
    if (
        "assigned_to" in updates
        and updates["assigned_to"]
        and updates["assigned_to"] != current.get("assigned_to")
    ):
        _hist.append({
            "action":      "assigned",
            "actor_id":    actor_id,
            "actor_name":  actor_name,
            "timestamp":   _dtm.now(_tz.utc),
            "from_status": None,
            "to_status":   None,
            "note":        f"Assigned to {updates.get('assigned_to_name') or updates['assigned_to']}{_sfx}",
            "team_id":     acting_team_id,
            "team_name":   acting_team_name,
        })
    if _hist:
        await db["project_tasks"].update_one(
            {"_id": oid}, {"$push": {"history": {"$each": _hist}}}
        )

    # ── Fire notifications for status transition ───────────────────────────────
    _notif_event_map = {
        "started":        "started",
        "break":          "break",
        "pending_review": "pending_review",
        "approved":       "approved",
        "reedit":         "reedit",
    }
    if new_status and new_status != cur_status and new_status in _notif_event_map:
        await _fire_notifications(
            db, task, _notif_event_map[new_status],
            str(current_user["_id"]),
            current_user.get("name", ""),
        )
    # Re-assignment to a different person (skip when clearing the assignee)
    if (
        "assigned_to" in updates
        and updates["assigned_to"]
        and updates["assigned_to"] != current.get("assigned_to")
    ):
        await _fire_notifications(
            db, task, "assigned",
            str(current_user["_id"]),
            current_user.get("name", ""),
        )
        from app.services import chat_notify
        await chat_notify.dm_task_assigned(
            db, task, str(current_user["_id"]), current_user.get("name", "")
        )

    # Chat DM: notify team leader(s) + creator when a task is completed (approved)
    if new_status == "approved" and cur_status != "approved":
        from app.services import chat_notify
        await chat_notify.dm_task_completed(
            db, task, str(current_user["_id"]), current_user.get("name", "")
        )

    # ── Destination routing (only on approve) ─────────────────────────────────
    if new_status == "approved" and destination_team_id:
        from datetime import datetime, timezone as tz
        from bson import ObjectId
        now = datetime.now(tz.utc)
        # Look up the former + destination team names for provenance / history.
        former_team_name = ""
        if task.get("team_id"):
            try:
                former_team_doc = await db["teams"].find_one({"_id": ObjectId(task["team_id"])})
                if former_team_doc:
                    former_team_name = former_team_doc.get("name", "")
            except Exception:
                pass
        dest_team_name = ""
        if ObjectId.is_valid(destination_team_id):
            _dt_doc = await db["teams"].find_one({"_id": ObjectId(destination_team_id)}, {"name": 1})
            dest_team_name = (_dt_doc or {}).get("name", "")

        # Record the hand-off on the SOURCE task so its history shows the exit.
        await db["project_tasks"].update_one(
            {"_id": oid},
            {"$push": {"history": {
                "action":      "routed",
                "actor_id":    actor_id,
                "actor_name":  actor_name,
                "timestamp":   now,
                "from_status": "approved",
                "to_status":   None,
                "note":        f"Routed to {dest_team_name}" if dest_team_name else "Routed to another team",
                "team_id":     task.get("team_id", ""),
                "team_name":   former_team_name,
            }}},
        )

        # The whole routing chain shares one root, so the full cross-team history
        # can be aggregated regardless of which copy is opened.
        # The routed approver must belong to the DESTINATION team, else approval
        # rights would be handed to someone outside it.
        if next_approver_id and not await workflow.is_team_member(
            db, destination_team_id, next_approver_id
        ):
            next_approver_id, next_approver_name = None, None

        root_task_id = str(current.get("root_task_id") or current["_id"])
        # The leader it was sent to is away: their stand-in gets it instead.
        _standin_for_id = _standin_for_name = ""
        if next_leader_id:
            from app.services.standin_service import redirect_target as _redirect_target
            _sd = await _redirect_target(db, next_leader_id, destination_team_id)
            if _sd:
                _standin_for_id, _standin_for_name = next_leader_id, (next_leader_name or _sd.get("leader_name", ""))
                next_leader_id, next_leader_name = _sd["standin_id"], _sd.get("standin_name", "")
        _received_note = f"Received from {former_team_name}" if former_team_name else "Received via routing"
        if next_leader_name:
            _received_note += f" · assigned to {next_leader_name}"
            if _standin_for_name:
                _received_note += f" (standing in for {_standin_for_name})"
        routed_result = await db["project_tasks"].insert_one({
            "title": task["title"],
            "description": task.get("description", ""),
            "priority": task.get("priority", "medium"),
            "status": "pending",
            "assigned_to": next_leader_id or "",
            "assigned_to_name": next_leader_name or "",
            **({"standin_for_id": _standin_for_id, "standin_for_name": _standin_for_name} if _standin_for_id else {}),
            # Who may approve the routed copy once it comes back for review.
            # Validated below against the destination team's member list.
            "approver_id": next_approver_id or "",
            "approver_name": next_approver_name or "",
            "due_date": None,
            "team_id": destination_team_id,
            "attachments": task.get("attachments", []),
            "caption": task.get("caption", ""),
            "created_by": task.get("created_by", ""),
            "created_at": now,
            "updated_at": now,
            "timing": {"intervals": [], "total_seconds": None},
            # Provenance: who worked on this in the originating team
            "former_assigned_to_name": task.get("assigned_to_name", "") or task.get("assigned_to", ""),
            "former_team_name": former_team_name,
            # Routing provenance — so a reedit from the destination team can be
            # returned to the leader (and team) that routed it here.
            "routed_by_id": str(current_user["_id"]),
            "routed_by_name": current_user.get("name", ""),
            "origin_team_id": task.get("team_id", ""),
            # Chain linkage for full-history aggregation.
            "root_task_id": root_task_id,
            "parent_task_id": task_id,
            # Seed the copy's own history with the hand-off it received.
            "history": [{
                "action":      "received",
                "actor_id":    actor_id,
                "actor_name":  actor_name,
                "timestamp":   now,
                "from_status": None,
                "to_status":   "pending",
                "note":        _received_note,
                "team_id":     destination_team_id,
                "team_name":   dest_team_name,
            }],
        })
        # Notify the destination team's leaders + elevated roles about the new task
        # If assigned to a specific leader, also send them a task_assigned notification
        from app.services.project_service import _serialize
        routed_task = await db["project_tasks"].find_one({"_id": routed_result.inserted_id})
        if routed_task:
            await _fire_notifications(
                db, _serialize(routed_task), "created",
                str(current_user["_id"]),
                current_user.get("name", ""),
            )
            if next_leader_id:
                from app.services.notification_service import push_notification
                await push_notification(
                    db, next_leader_id, "task_assigned",
                    "Task assigned to you",
                    f'"{task["title"]}" has been approved and assigned to you'
                    + (f" — you're standing in for {_standin_for_name}." if _standin_for_name else "."),
                    {"task_id": str(routed_result.inserted_id), "task_title": task["title"]},
                )

    # ── Auto-approve (a leader's own switch) ─────────────────────────────────
    # Entering review schedules it for the team's leaders who turned it on; leaving
    # review (approved / sent back) ends it. A 0-minute delay approves right away.
    if new_status and new_status != cur_status:
        from app.services import auto_approve_service as _auto
        if new_status == "pending_review":
            entries = await _auto.schedule_on_submit(db, task_id)
            if entries:
                # Re-read so the reply carries the new timers (or the instant approval).
                if entries[0]["delay_minutes"] == 0:
                    await _auto.try_auto_approve(db, task_id)
                from app.services.project_service import _serialize as _ser
                _fresh = await db["project_tasks"].find_one({"_id": ObjectId(task_id)})
                task = _ser(_fresh) if _fresh else task
        elif cur_status == "pending_review":
            await _auto.clear(db, task_id)

    return success_response(data=task, message="Task updated")


@router.delete("/{task_id}", status_code=204)
async def remove_task(
    task_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_db),
):
    from bson import ObjectId
    if not ObjectId.is_valid(task_id):
        return error_response("Task not found", status_code=404)
    doc = await db["project_tasks"].find_one({"_id": ObjectId(task_id)}, {"created_by": 1, "team_id": 1, "assigned_to": 1})
    if not doc:
        return error_response("Task not found", status_code=404)
    if not await _can_delete_task(db, current_user, doc):
        return error_response("Only the person who created this task, its team leader or an admin can delete it.",
                              status_code=403)
    deleted = await delete_task(db, task_id)
    if not deleted:
        return error_response("Task not found", status_code=404)
    return None
