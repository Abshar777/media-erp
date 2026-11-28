"""
Verifiers changed after a task is in review (2026-11-28).

  - Clearing "Verified by" while in review does not take anyone off the round
    under way (only "Remove verifier" does, elevated roles only); it changes the
    next round.
  - People added while in review are asked straight away.
  - "Remove verifier" sticks: the person is out of the chosen people and is not
    brought back on resubmission, even by a chosen team; naming them again by
    hand undoes it.

Integration tests on a throwaway MongoDB database. Skips without Mongo.
"""
import secrets

import pytest
from bson import ObjectId
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.config import settings
from app.database import get_db
from app.main import app
from app.middleware.auth import get_current_user


@pytest.fixture
async def world(monkeypatch):
    client = AsyncIOMotorClient(settings.mongodb_url, serverSelectionTimeoutMS=3000)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB not reachable — integration tests skipped")
    name = f"mediaerp_test_verifiers_{secrets.token_hex(4)}"
    db = client[name]
    import app.database as dbmod
    monkeypatch.setattr(dbmod, "_client", client)
    monkeypatch.setitem(settings.__dict__, "mongodb_db_name", name)

    roles = {r: {"_id": ObjectId(), "role_name": r} for r in ("Team Leader", "Employee", "Admin")}
    await db["roles"].insert_many(list(roles.values()))
    people = {"lead": "Team Leader", "asha": "Employee", "vee": "Employee", "wes": "Employee",
              "qa1": "Employee", "qa2": "Employee", "adm": "Admin"}
    U = {k: ObjectId() for k in people}
    await db["users"].insert_many([{"_id": U[k], "name": k.title(), "email": f"{k}@t.io", "status": "active",
                                    "role_id": str(roles[r]["_id"])} for k, r in people.items()])
    s = {k: str(v) for k, v in U.items()}
    T1 = {"_id": ObjectId(), "name": "T1", "members": [
        {"user_id": s["lead"], "role": "leader"}, {"user_id": s["asha"], "role": "member"},
        {"user_id": s["vee"], "role": "member"}, {"user_id": s["wes"], "role": "member"}]}
    QA = {"_id": ObjectId(), "name": "QA", "members": [
        {"user_id": s["qa1"], "role": "member"}, {"user_id": s["qa2"], "role": "member"}]}
    await db["teams"].insert_many([T1, QA])

    def as_user(k):
        async def _u():
            return {"_id": U[k], "name": k.title(), "email": f"{k}@t.io",
                    "role_id": str(roles[people[k]]["_id"]), "_role": roles[people[k]],
                    "role": roles[people[k]]}
        return _u

    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        async def call(method, path, who, **kw):
            app.dependency_overrides[get_current_user] = as_user(who)
            return await ac.request(method, path, **kw)

        yield {"db": db, "s": s, "t1": str(T1["_id"]), "qa": str(QA["_id"]), "call": call}
    app.dependency_overrides.clear()
    await client.drop_database(name)
    client.close()


async def doc(w, tid):
    return await w["db"]["project_tasks"].find_one({"_id": ObjectId(tid)})


def statuses(d):
    return {v["user_id"]: v["status"] for v in d.get("verifications") or []}


async def submitted(w, **verify):
    """Leader raises a task for asha naming verifiers; asha starts and submits it."""
    r = await w["call"]("POST", "/api/v1/projects", "lead", json={
        "title": "Carousel", "team_id": w["t1"], "assigned_to": w["s"]["asha"], "due_date": "2026-12-31", **verify})
    assert r.status_code == 201, r.text
    tid = r.json()["data"]["id"]
    assert (await w["call"]("PUT", f"/api/v1/projects/{tid}", "asha", json={"status": "started"})).status_code == 200
    r = await w["call"]("PUT", f"/api/v1/projects/{tid}", "asha", json={"status": "pending_review", "caption": "Done"})
    assert r.status_code == 200, r.text
    return tid


async def test_clearing_verified_by_in_review_keeps_the_round(world):
    w = world
    tid = await submitted(w, verify_users=[w["s"]["vee"]])
    assert statuses(await doc(w, tid)) == {w["s"]["vee"]: "pending"}
    r = await w["call"]("PUT", f"/api/v1/projects/{tid}", "lead", json={"verify_users": [], "verify_teams": []})
    assert r.status_code == 200, r.text
    d = await doc(w, tid)
    assert d["verify_users"] == []
    assert statuses(d) == {w["s"]["vee"]: "pending"}, "the round under way is not emptied by the picker"
    r = await w["call"]("PUT", f"/api/v1/projects/{tid}", "lead", json={"status": "approved"})
    assert r.status_code != 200, "still blocked until vee verifies or is removed"


async def test_added_in_review_are_asked_now(world):
    w = world
    tid = await submitted(w, verify_users=[w["s"]["vee"]])
    r = await w["call"]("PUT", f"/api/v1/projects/{tid}", "lead",
                        json={"verify_users": [w["s"]["vee"], w["s"]["wes"]]})
    assert r.status_code == 200, r.text
    assert statuses(await doc(w, tid)) == {w["s"]["vee"]: "pending", w["s"]["wes"]: "pending"}
    n = await w["db"]["notifications"].find_one(
        {"user_id": {"$in": [w["s"]["wes"], ObjectId(w["s"]["wes"])]}, "type": "verify_requested"})
    assert n, "the person added is asked straight away"


async def test_remove_verifier_sticks_on_resubmission(world):
    w = world
    tid = await submitted(w, verify_users=[w["s"]["vee"]], verify_teams=[w["qa"]])
    assert set(statuses(await doc(w, tid))) == {w["s"]["vee"], w["s"]["qa1"], w["s"]["qa2"]}
    # The leader cannot remove; an Admin can, with a reason.
    r = await w["call"]("DELETE", f"/api/v1/verify/{tid}/verifier/{w['s']['vee']}", "lead", json={"reason": "x"})
    assert r.status_code == 403
    for who in ("vee", "qa1"):
        r = await w["call"]("DELETE", f"/api/v1/verify/{tid}/verifier/{w['s'][who]}", "adm", json={"reason": "on leave"})
        assert r.status_code == 200, r.text
    d = await doc(w, tid)
    assert statuses(d) == {w["s"]["qa2"]: "pending"}
    assert w["s"]["vee"] not in d["verify_users"], "out of the chosen people too"
    # qa2 asks for changes; asha resubmits: vee (named) and qa1 (via the team) stay off.
    r = await w["call"]("POST", f"/api/v1/verify/{tid}", "qa2", json={"passed": False, "reason": "fix the logo"})
    assert r.status_code == 200, r.text
    assert (await doc(w, tid))["status"] == "reedit"
    assert (await w["call"]("PUT", f"/api/v1/projects/{tid}", "asha", json={"status": "started"})).status_code == 200
    r = await w["call"]("PUT", f"/api/v1/projects/{tid}", "asha", json={"status": "pending_review", "caption": "Fixed"})
    assert r.status_code == 200, r.text
    assert statuses(await doc(w, tid)) == {w["s"]["qa2"]: "pending"}


async def test_naming_a_removed_verifier_again_undoes_it(world):
    w = world
    tid = await submitted(w, verify_users=[w["s"]["vee"], w["s"]["wes"]])
    r = await w["call"]("DELETE", f"/api/v1/verify/{tid}/verifier/{w['s']['vee']}", "adm", json={"reason": "by mistake"})
    assert r.status_code == 200, r.text
    r = await w["call"]("PUT", f"/api/v1/projects/{tid}", "lead",
                        json={"verify_users": [w["s"]["wes"], w["s"]["vee"]]})
    assert r.status_code == 200, r.text
    d = await doc(w, tid)
    assert w["s"]["vee"] not in (d.get("verify_excluded") or [])
    assert statuses(d) == {w["s"]["wes"]: "pending", w["s"]["vee"]: "pending"}, "asked again, now"
