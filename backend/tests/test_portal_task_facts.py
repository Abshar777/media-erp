"""
GET /api/v1/service/task-facts — each project task's submissions, approvals and
send-backs, for Root's performance system. Throwaway MongoDB database, created
and dropped here; skips when Mongo is down.
"""
import json
import secrets
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.config import settings
from app.main import app
from app.services import task_facts_service

URL = "/api/v1/service/task-facts"
SECRET = "test-portal-secret"
DAYS = {"from": "2026-09-01", "to": "2026-09-30"}


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


@pytest.fixture
async def f(monkeypatch):
    client = AsyncIOMotorClient(settings.mongodb_url, serverSelectionTimeoutMS=3000)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB not reachable — integration tests skipped")
    name = f"mediaerp_test_facts_{secrets.token_hex(4)}"
    db = client[name]
    import app.database as dbmod
    monkeypatch.setattr(dbmod, "_client", client)
    monkeypatch.setitem(settings.__dict__, "mongodb_db_name", name)
    monkeypatch.setitem(settings.__dict__, "root_erp_secret", SECRET)
    task_facts_service._calls.clear()
    h = lambda action, when, actor="u1", **kw: {"action": action, "timestamp": at(when), "actor_id": actor, "note": "SECRET", "attachment_url": "SECRET", **kw}  # noqa: E731
    await db["project_tasks"].insert_many([
        {"_id": ObjectId(), "title": "SECRET", "team_id": "t1", "assigned_to": "u1", "status": "approved", "due_date": "2026-09-05",
         "created_at": at("2026-09-01T05:00:00"), "updated_at": at("2026-09-08T05:00:00"),
         "history": [h("created", "2026-09-01T05:00:00"), h("assigned", "2026-09-01T06:00:00", "lead"), h("pending_review", "2026-09-04T10:00:00"),
                     h("reedit", "2026-09-05T10:00:00", "lead"), h("pending_review", "2026-09-05T12:00:00"), h("approved", "2026-09-08T05:00:00", "lead", auto=True)]},
        {"_id": ObjectId(), "title": "SECRET", "assigned_to": "u2", "status": "pending", "created_at": at("2026-09-02T05:00:00"), "updated_at": at("2026-09-02T05:00:00")},
        {"_id": ObjectId(), "title": "Old", "status": "approved", "created_at": at("2026-07-02T05:00:00"), "updated_at": at("2026-07-09T05:00:00")},
        {"_id": ObjectId(), "title": "Next", "status": "pending", "created_at": at("2026-09-30T18:31:00"), "updated_at": at("2026-09-30T18:31:00")},
    ])

    async def get(secret=SECRET, method="GET", **params):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            return await c.request(method, URL, params={**DAYS, **params}, headers={"X-Portal-Secret": secret} if secret else {})
    yield get, db
    await client.drop_database(name)
    client.close()


async def test_moments_come_from_the_history(f):
    get, _ = f
    data = (await get()).json()["data"]
    assert len(data["rows"]) == 2 and data["nextCursor"] is None  # not the old one, nor one made after the last IST day
    one, two = data["rows"]
    assert [e["action"] for e in one["events"]] == ["assigned", "pending_review", "reedit", "pending_review", "approved"]
    assert one["events"][-1] == {"action": "approved", "at": "2026-09-08T05:00:00+00:00", "byId": "lead", "auto": True}
    assert one["due"] == "2026-09-05" and data["dueChangesKept"] is False
    assert two["events"] == [] and two["due"] is None  # nothing recorded is nothing, not a guess
    assert "SECRET" not in json.dumps(data)


async def test_pages(f):
    get, _ = f
    a = (await get(limit=1)).json()["data"]
    b = (await get(limit=1, cursor=a["nextCursor"])).json()["data"]
    assert a["rows"][0]["id"] != b["rows"][0]["id"] and b["nextCursor"] is None


async def test_refusals(f):
    get, _ = f
    assert (await get(secret="wrong")).status_code == 401
    assert (await get(secret=None)).status_code == 401
    for bad in ({"from": "2026-02-30"}, {"from": "2026-10-01"}, {"from": "2026-01-01", "to": "2026-12-31"}, {"cursor": "x"}):
        assert (await get(**bad)).status_code == 400
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert (await get(method=method)).status_code == 405


async def test_rate_and_no_writes(f):
    get, db = f
    before = [d async for d in db["project_tasks"].find()]
    codes = [(await get()).status_code for _ in range(61)]
    assert codes[59] == 200 and codes[60] == 429
    assert before == [d async for d in db["project_tasks"].find()]
