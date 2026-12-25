"""
GET /api/v1/service/task-facts — what happened to each project task, for the
Root portal's performance system (DPMS). Read-only.

Ids, dates and states only: no title, description, note, caption, attachment
or name. Every moment comes from the task's own history. Nothing is worked out
or filled in here: a task with no recorded submission says so by having none.

The due date is the one the task has now. Media ERP doesn't log a change of due
date, so the answer says the original isn't known (dueChangesKept: false).
"""
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.services.portal_service import PortalError

MAX_DAYS = 93
MAX_LIMIT = 200
PER_MINUTE = 60
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_IST = timezone(timedelta(hours=5, minutes=30))
# What DPMS counts, or needs to know who had the task. Everything else in the history stays here.
_EVENTS = {"pending_review", "approved", "reedit", "assigned", "transferred", "routed", "received"}
_calls: deque[float] = deque()


def _throttle() -> None:
    now = time.monotonic()
    while _calls and now - _calls[0] > 60:
        _calls.popleft()
    if len(_calls) >= PER_MINUTE:
        raise PortalError("Too many requests — try again in a minute", 429)
    _calls.append(now)


def _day(value, name: str) -> datetime:
    try:
        if not _DAY.match(value or ""):
            raise ValueError
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=_IST)
    except ValueError:
        raise PortalError(f"{name} is a day (YYYY-MM-DD)", 400) from None


def _iso(value) -> str | None:
    if not isinstance(value, datetime):
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


async def task_facts_for_portal(db: AsyncIOMotorDatabase, start: str, end: str, cursor: str = "", limit: int = 100) -> dict:
    """Tasks that existed in the window (IST days) and were touched in it or since, oldest id first."""
    first, last = _day(start, "from"), _day(end, "to") + timedelta(days=1)
    if last <= first:
        raise PortalError("to comes before from", 400)
    if last - first > timedelta(days=MAX_DAYS):
        raise PortalError(f"{MAX_DAYS} days at most", 400)
    if cursor and not ObjectId.is_valid(cursor):
        raise PortalError("cursor isn't one this route gave", 400)
    _throttle()
    limit = max(1, min(int(limit), MAX_LIMIT))
    query: dict = {"created_at": {"$lt": last}, "updated_at": {"$gte": first}}
    if cursor:
        query["_id"] = {"$gt": ObjectId(cursor)}
    docs = await db["project_tasks"].find(query, {
        "batch_id": 1, "root_task_id": 1, "team_id": 1, "assigned_to": 1, "status": 1, "due_date": 1, "created_at": 1, "updated_at": 1,
        "history.action": 1, "history.timestamp": 1, "history.actor_id": 1, "history.auto": 1,
    }).sort("_id", 1).limit(limit + 1).max_time_ms(15_000).to_list(limit + 1)
    more, docs = len(docs) > limit, docs[:limit]
    rows = [{
        "id": str(t["_id"]), "batchId": str(t.get("batch_id") or ""), "rootTaskId": str(t.get("root_task_id") or ""),
        "teamId": str(t.get("team_id") or ""), "assigneeId": str(t.get("assigned_to") or ""), "status": t.get("status", ""),
        "due": str(t.get("due_date") or "")[:10] or None, "createdAt": _iso(t.get("created_at")), "updatedAt": _iso(t.get("updated_at")),
        "events": [
            {"action": h.get("action"), "at": _iso(h.get("timestamp")), "byId": str(h.get("actor_id") or ""), "auto": bool(h.get("auto"))}
            for h in (t.get("history") or []) if h.get("action") in _EVENTS
        ],
    } for t in docs]
    return {"rows": rows, "nextCursor": rows[-1]["id"] if more else None, "timeZone": "Asia/Kolkata", "dueChangesKept": False}
