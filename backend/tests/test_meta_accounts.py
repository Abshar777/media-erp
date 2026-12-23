"""
Meta ad accounts — the company's read-only connection to Meta and the ad
accounts it can see (app/services/meta_accounts_service.py, agreed 2026-12-22).

Meta itself is never called: `meta_client` is driven either through a fake
(`FakeMeta`, for the service and the routes) or through httpx's MockTransport
(for the client's own behaviour — headers, paging, error mapping).

People (throwaway database):
    sa — Super Admin      adm — Admin        coord — Coordinator
    lead — Team Leader    emp — Employee     buyer — custom role with meta_accounts.view

Covers: who may connect, see and sync; the token is stored encrypted and never
returned; refused tokens and missing permissions; money as whole minor units
(including a zero-decimal currency and "no cap"); statuses and what needs
attention; accounts that disappear are kept; the sync claim (two at once, a
crashed one); a token Meta stops accepting; the scheduler's "is it due?";
search and filters; bad ids; and that nothing leaks the token.
"""
import asyncio
import secrets
from datetime import timedelta

import httpx
import pytest
from bson import ObjectId
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.config import settings
from app.database import get_db
from app.main import app
from app.middleware.auth import get_current_user
from app.services import meta_accounts_service as sv
from app.services import meta_client as mc
from app.services.meta_client import MetaError
from app.utils.encryption import decrypt

M = "/api/v1/meta"
TOKEN = "test-token-" + "x" * 60 + "WXYZ"          # not a real token
ROLE = {"sa": "Super Admin", "adm": "Admin", "coord": "Coordinator", "lead": "Team Leader",
        "emp": "Employee", "buyer": "Media Buyer"}


def acct(n, name, status=1, currency="INR", spent="1620032", cap="0", balance="0", **kw):
    return {"id": f"act_{n}", "account_id": str(n), "name": name, "account_status": status, "disable_reason": 0,
            "currency": currency, "timezone_name": "Asia/Kolkata", "timezone_offset_hours_utc": 5.5,
            "amount_spent": spent, "spend_cap": cap, "balance": balance,
            "business": {"id": "900", "name": "Delta Media"},
            "funding_source_details": {"id": "1", "display_string": "VISA *4242", "type": 1},
            "is_prepay_account": False, "created_time": "2024-03-01T10:00:00+0000", **kw}


class FakeMeta:
    def __init__(self):
        self.accounts = [acct(101, "Delta Academy — Leads", spent="1620032", cap="5000000"),
                         acct(102, "Bangalore Campus", status=3, balance="250000"),
                         acct(103, "Dubai Institute", currency="AED", spent="99950")]
        self.scopes = ["ads_read", "business_management"]
        self.fail: MetaError | None = None
        self.calls = 0
        self.delay = 0.0
        self.seen_tokens: list[str] = []

    async def identify(self, token, client=None):
        self.seen_tokens.append(token)
        if self.fail:
            raise self.fail
        return {"id": "555", "name": "Media ERP system user", "scopes": list(self.scopes)}

    async def list_ad_accounts(self, token, client=None):
        self.seen_tokens.append(token)
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise self.fail
        return [dict(a) for a in self.accounts]


@pytest.fixture
async def org(monkeypatch):
    client = AsyncIOMotorClient(settings.mongodb_url, serverSelectionTimeoutMS=3000)
    try:
        await client.admin.command("ping")
    except Exception:
        client.close()
        pytest.skip("MongoDB not reachable — integration tests skipped")
    name = f"mediaerp_test_meta_{secrets.token_hex(4)}"
    db = client[name]
    import app.database as dbmod
    monkeypatch.setattr(dbmod, "_client", client)
    monkeypatch.setitem(settings.__dict__, "mongodb_db_name", name)
    monkeypatch.setitem(settings.__dict__, "encryption_key", "ab" * 32)
    monkeypatch.setitem(settings.__dict__, "meta_sync_minutes", 60)
    fake = FakeMeta()
    monkeypatch.setattr(mc, "identify", fake.identify)
    monkeypatch.setattr(mc, "list_ad_accounts", fake.list_ad_accounts)
    await sv.ensure_indexes(db)

    roles = {r: {"_id": ObjectId(), "role_name": r, "is_system_role": r == "Super Admin", "permissions": {}}
             for r in set(ROLE.values())}
    roles["Media Buyer"]["permissions"] = {"meta_accounts": {"view": True}}
    await db["roles"].insert_many(list(roles.values()))
    U = {k: ObjectId() for k in ROLE}

    def as_user(k):
        async def _u():
            return {"_id": U[k], "name": k.title(), "email": f"{k}@t.io",
                    "role_id": str(roles[ROLE[k]]["_id"]), "_role": roles[ROLE[k]]}
        return _u

    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        async def call(method, path, who, **kw):
            if who is None:
                app.dependency_overrides.pop(get_current_user, None)
            else:
                app.dependency_overrides[get_current_user] = as_user(who)
            return await ac.request(method, path, **kw)

        yield {"db": db, "call": call, "meta": fake, "u": {k: str(v) for k, v in U.items()}}
    app.dependency_overrides.clear()
    await client.drop_database(name)
    client.close()


async def connect(o, who="sa", token=TOKEN):
    return await o["call"]("PUT", f"{M}/connection", who, json={"token": token})


async def accounts(o, who="adm", **params):
    r = await o["call"]("GET", f"{M}/accounts", who, params=params)
    assert r.status_code == 200, r.text
    return r.json()["data"]


# ── Case 1 — happy path ───────────────────────────────────────────────────────

async def test_super_admin_connects_and_the_accounts_appear(org):
    r = await connect(org)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["message"] == "Connected to Meta — 3 ad accounts found"
    d = body["data"]
    assert d["connected"] is True and d["status"] == "connected"
    assert d["token_hint"] == "WXYZ"
    assert d["identity"] == {"name": "Media ERP system user", "scopes": ["ads_read", "business_management"]}
    assert d["warnings"] == []
    assert d["last_sync"]["ok"] is True and d["last_sync"]["accounts"] == 3

    data = await accounts(org)
    assert [a["name"] for a in data["items"]] == ["Bangalore Campus", "Delta Academy — Leads", "Dubai Institute"]
    assert data["summary"]["total"] == 3 and data["summary"]["ok"] == 2 and data["summary"]["attention"] == 1


async def test_money_is_whole_minor_units_and_never_added_across_currencies(org):
    await connect(org)
    data = await accounts(org)
    by = {a["id"]: a for a in data["items"]}
    a = by["act_101"]
    assert a["amount_spent"] == 1620032 and a["currency"] == "INR" and a["currency_offset"] == 100
    assert a["spend_cap"] == 5000000 and a["spend_remaining"] == 5000000 - 1620032
    assert a["spend_cap_used_pct"] == 32.4
    assert by["act_102"]["balance"] == 250000
    # Two currencies → two totals, each summed on its own.
    assert data["summary"]["spent_by_currency"] == [
        {"currency": "AED", "currency_offset": 100, "amount_spent": 99950, "accounts": 1},
        {"currency": "INR", "currency_offset": 100, "amount_spent": 1620032 * 2, "accounts": 2},
    ]


async def test_one_account_in_detail(org):
    await connect(org)
    r = await org["call"]("GET", f"{M}/accounts/act_102", "coord")
    assert r.status_code == 200
    a = r.json()["data"]
    assert a["status"] == {"code": 3, "key": "unsettled", "label": "Payment overdue", "tone": "attention"}
    assert a["funding"] == {"type": "Credit card", "display": "VISA *4242"}
    assert a["business"] == {"id": "900", "name": "Delta Media"}
    assert a["timezone_name"] == "Asia/Kolkata" and a["timezone_offset_hours_utc"] == 5.5
    assert a["ads_manager_url"].endswith("act=102")
    # The bare number works too.
    assert (await org["call"]("GET", f"{M}/accounts/102", "coord")).json()["data"]["id"] == "act_102"


# ── Case 2 — edges ────────────────────────────────────────────────────────────

async def test_before_anything_is_connected(org):
    r = await org["call"]("GET", f"{M}/connection", "adm")
    d = r.json()["data"]
    assert d["connected"] is False and d["status"] == "not_connected" and d["token_hint"] is None
    assert d["can_connect"] is False and d["can_sync"] is False
    assert (await org["call"]("GET", f"{M}/connection", "sa")).json()["data"]["can_connect"] is True
    data = await accounts(org)
    assert data["items"] == [] and data["summary"]["total"] == 0 and data["summary"]["spent_by_currency"] == []
    assert (await org["call"]("POST", f"{M}/sync", "adm")).status_code == 409


async def test_no_cap_zero_decimal_currency_and_unknown_shapes(org):
    org["meta"].accounts = [
        acct(201, "No cap", cap="0"),
        acct(202, "Yen", currency="JPY", spent="50000", cap="200000"),
        {"id": "act_203", "account_status": 999},                       # almost nothing, and a status Meta added later
        acct(204, "Disabled", status=2, disable_reason=3, spent="not-a-number"),
    ]
    assert (await connect(org)).status_code == 200
    by = {a["id"]: a for a in (await accounts(org))["items"]}
    assert by["act_201"]["spend_cap"] is None and by["act_201"]["spend_remaining"] is None
    assert by["act_202"]["currency_offset"] == 1 and by["act_202"]["spend_cap_used_pct"] == 25.0
    assert by["act_203"]["name"] == "act_203" and by["act_203"]["status"]["key"] == "unknown"
    assert by["act_203"]["status"]["tone"] == "attention" and by["act_203"]["amount_spent"] is None
    assert by["act_204"]["disable_reason"] == {"code": 3, "key": "risk_payment", "label": "Payment problem"}
    assert by["act_204"]["amount_spent"] is None


async def test_a_token_with_no_accounts_connects_with_a_warning(org):
    org["meta"].accounts = []
    r = await connect(org)
    assert r.status_code == 200 and r.json()["message"] == "Connected to Meta — 0 ad accounts found"
    assert any("no ad accounts" in w for w in r.json()["data"]["warnings"])


async def test_a_token_that_can_also_change_ads_is_flagged(org):
    org["meta"].scopes = ["ads_management"]
    d = (await connect(org)).json()["data"]
    assert len(d["warnings"]) == 1 and "ads_read alone is safer" in d["warnings"][0]


async def test_an_account_that_disappears_is_kept_and_marked(org):
    await connect(org)
    org["meta"].accounts = org["meta"].accounts[:2]
    await sv.sync(org["db"], "schedule")
    data = await accounts(org)
    gone = [a for a in data["items"] if a["gone"]]
    assert [a["id"] for a in gone] == ["act_103"] and gone[0]["gone_since"]
    assert data["items"][-1]["id"] == "act_103"                       # gone accounts sort last
    assert data["summary"]["total"] == 2 and data["summary"]["gone"] == 1
    assert [s["currency"] for s in data["summary"]["spent_by_currency"]] == ["INR"]
    # …and it comes back as itself, not as a second row.
    org["meta"].accounts.append(acct(103, "Dubai Institute", currency="AED", spent="120000"))
    await sv.sync(org["db"], "schedule")
    data = await accounts(org)
    assert data["summary"]["gone"] == 0 and len(data["items"]) == 3
    assert await org["db"][sv.ACCOUNTS].count_documents({}) == 3


async def test_search_and_filters(org):
    await connect(org)
    assert [a["id"] for a in (await accounts(org, q="bangalore"))["items"]] == ["act_102"]
    assert [a["id"] for a in (await accounts(org, q="103"))["items"]] == ["act_103"]
    assert [a["id"] for a in (await accounts(org, tone="attention"))["items"]] == ["act_102"]
    assert len((await accounts(org, tone="ok"))["items"]) == 2
    assert (await accounts(org, tone="closed"))["items"] == []
    # The summary describes everything, whatever the filter.
    assert (await accounts(org, q="zzz"))["summary"]["total"] == 3


# ── Case 3 — errors and invalid input ─────────────────────────────────────────

@pytest.mark.parametrize("token", ["", "   ", "short", "has a space " + "x" * 40, "ünïcode" + "x" * 40, "x" * 700])
async def test_things_that_are_not_tokens_never_reach_meta(org, token):
    r = await connect(org, token=token)
    assert r.status_code == 422, r.text
    assert org["meta"].seen_tokens == []


async def test_meta_refuses_the_token(org):
    org["meta"].fail = MetaError("token", "Invalid OAuth access token.", code=190)
    r = await connect(org)
    assert r.status_code == 422 and "didn't accept this token" in r.json()["message"]
    assert await org["db"][sv.CONN].count_documents({}) == 0          # nothing stored


async def test_meta_accepts_the_token_but_it_cannot_read_ads(org):
    org["meta"].scopes = ["pages_show_list"]
    r = await connect(org)
    assert r.status_code == 422 and "ads_read" in r.json()["message"]
    org["meta"].scopes = ["ads_read"]
    org["meta"].fail = MetaError("permission", "(#200) Requires ads_read", code=200)
    r = await connect(org)
    assert r.status_code == 422 and "assign the ad accounts" in r.json()["message"]
    assert await org["db"][sv.CONN].count_documents({}) == 0


async def test_refused_while_the_server_has_the_placeholder_encryption_key(org, monkeypatch):
    monkeypatch.setitem(settings.__dict__, "encryption_key", "0" * 64)
    r = await connect(org)
    assert r.status_code == 503 and "encryption key" in r.json()["message"]
    assert org["meta"].seen_tokens == [] and await org["db"][sv.CONN].count_documents({}) == 0


@pytest.mark.parametrize("bad", ["abc", "act_", "act_12x", "1" * 80, "act_1;drop"])
async def test_bad_account_ids(org, bad):
    await connect(org)
    assert (await org["call"]("GET", f"{M}/accounts/{bad}", "adm")).status_code == 400


async def test_unknown_account_and_missing_body(org):
    await connect(org)
    assert (await org["call"]("GET", f"{M}/accounts/act_999", "adm")).status_code == 404
    assert (await org["call"]("PUT", f"{M}/connection", "sa", json={})).status_code == 422
    assert (await org["call"]("DELETE", f"{M}/connection", "sa")).status_code == 200
    assert (await org["call"]("DELETE", f"{M}/connection", "sa")).status_code == 404


async def test_meta_stops_accepting_the_token(org):
    await connect(org)
    org["meta"].fail = MetaError("token", "Error validating access token: session invalidated", code=190)
    res = await sv.sync(org["db"], "schedule")
    assert res == {"ran": True, "ok": False, "accounts": None,
                   "error": "Meta no longer accepts the token. A Super Admin needs to paste a new one."}
    d = (await org["call"]("GET", f"{M}/connection", "adm")).json()["data"]
    assert d["status"] == "token_invalid" and d["last_sync"]["ok"] is False and d["last_sync"]["error_kind"] == "token"
    # The accounts already read are still there…
    assert (await accounts(org))["summary"]["total"] == 3
    # …the scheduler leaves a dead token alone…
    conn = await sv.get_connection(org["db"])
    assert sv.due(conn, sv._now() + timedelta(days=2)) is False
    # …and a new token puts it right.
    org["meta"].fail = None
    assert (await connect(org)).json()["data"]["status"] == "connected"


async def test_a_rate_limit_is_reported_and_tried_again_later(org):
    await connect(org)
    await org["db"][sv.CONN].update_one({}, {"$set": {"last_sync.started_at": sv._now() - timedelta(minutes=5)}})
    org["meta"].fail = MetaError("rate_limit", "(#17) User request limit reached", code=17)
    r = await org["call"]("POST", f"{M}/sync", "adm")
    assert r.status_code == 502 and "slow down" in r.json()["message"]
    conn = await sv.get_connection(org["db"])
    assert conn["status"] == "connected" and conn["sync_claim"] is None
    assert sv.due(conn, sv._now() + timedelta(minutes=61)) is True


# ── Case 4 — permissions ──────────────────────────────────────────────────────

async def test_not_signed_in(org):
    for method, path in (("GET", "/connection"), ("PUT", "/connection"), ("DELETE", "/connection"),
                         ("POST", "/sync"), ("GET", "/accounts"), ("GET", "/accounts/act_101")):
        r = await org["call"](method, f"{M}{path}", None, **({"json": {"token": TOKEN}} if method == "PUT" else {}))
        assert r.status_code == 401, (method, path, r.status_code)


@pytest.mark.parametrize("who", ["lead", "emp"])
async def test_ordinary_staff_see_nothing(org, who):
    await connect(org)
    for method, path in (("GET", "/connection"), ("POST", "/sync"), ("GET", "/accounts"), ("GET", "/accounts/act_101")):
        assert (await org["call"](method, f"{M}{path}", who)).status_code == 403, (method, path)


@pytest.mark.parametrize("who", ["adm", "coord", "buyer", "lead", "emp"])
async def test_only_a_super_admin_connects_or_disconnects(org, who):
    r = await connect(org, who=who)
    assert r.status_code == 403
    assert org["meta"].seen_tokens == []                              # the token is not even tried
    await connect(org)
    assert (await org["call"]("DELETE", f"{M}/connection", who)).status_code == 403
    assert (await sv.get_connection(org["db"]))["encrypted_token"]


async def test_a_role_given_the_permission_can_view_and_sync_but_not_connect(org):
    await connect(org)
    assert (await accounts(org, who="buyer"))["summary"]["total"] == 3
    d = (await org["call"]("GET", f"{M}/connection", "buyer")).json()["data"]
    assert d["can_sync"] is True and d["can_connect"] is False
    await org["db"][sv.CONN].update_one({}, {"$set": {"last_sync.started_at": sv._now() - timedelta(minutes=5)}})
    assert (await org["call"]("POST", f"{M}/sync", "buyer")).status_code == 200


# ── The token ─────────────────────────────────────────────────────────────────

async def test_the_token_is_stored_encrypted_and_never_returned(org):
    r = await connect(org)
    assert TOKEN not in r.text
    conn = await sv.get_connection(org["db"])
    assert conn["encrypted_token"] != TOKEN and TOKEN not in str(conn)
    assert decrypt(conn["encrypted_token"]) == TOKEN
    for method, path, who in (("GET", "/connection", "sa"), ("GET", "/accounts", "sa"), ("GET", "/accounts/act_101", "sa")):
        assert TOKEN not in (await org["call"](method, f"{M}{path}", who)).text
    await org["db"][sv.CONN].update_one({}, {"$set": {"last_sync.started_at": sv._now() - timedelta(minutes=5)}})
    assert TOKEN not in (await org["call"]("POST", f"{M}/sync", "sa")).text
    audit = await org["db"]["audit_logs"].find({}).to_list(10)
    assert [a["action"] for a in audit] == ["meta.connect"] and TOKEN not in str(audit)
    runs = await org["db"][sv.RUNS].find({}).to_list(10)
    assert len(runs) == 2 and TOKEN not in str(runs)


async def test_disconnect_forgets_the_token_and_keeps_the_accounts(org):
    await connect(org)
    r = await org["call"]("DELETE", f"{M}/connection", "sa")
    d = r.json()["data"]
    assert d["connected"] is False and d["token_hint"] is None and d["identity"] is None
    conn = await sv.get_connection(org["db"])
    assert conn["encrypted_token"] is None
    assert (await accounts(org))["summary"]["total"] == 3
    assert (await sv.sync(org["db"], "schedule"))["ran"] is False
    assert sv.due(conn, sv._now() + timedelta(days=1)) is False


async def test_a_token_stored_under_another_key_cannot_be_read(org, monkeypatch):
    await connect(org)
    monkeypatch.setitem(settings.__dict__, "encryption_key", "cd" * 32)
    res = await sv.sync(org["db"], "schedule")
    assert res["ok"] is False and "paste it again" in res["error"]
    conn = await sv.get_connection(org["db"])
    assert conn["status"] == "token_unreadable" and org["meta"].calls == 1      # only the connect reached Meta
    assert sv.due(conn, sv._now() + timedelta(days=1)) is False


# ── The sync claim and the clock ──────────────────────────────────────────────

async def test_two_syncs_at_once_call_meta_once(org):
    await connect(org)
    org["meta"].calls, org["meta"].delay = 0, 0.2
    results = await asyncio.gather(*(sv.sync(org["db"], "schedule") for _ in range(6)))
    assert sum(r["ran"] for r in results) == 1 and org["meta"].calls == 1
    assert (await sv.get_connection(org["db"]))["sync_claim"] is None


async def test_a_crashed_sync_is_taken_over_after_the_claim_expires(org):
    await connect(org)
    org["meta"].calls = 0
    await org["db"][sv.CONN].update_one({}, {"$set": {"sync_claim": {"id": "dead", "at": sv._now() - timedelta(minutes=3)}}})
    assert (await sv.sync(org["db"], "schedule"))["ran"] is False             # still held
    assert (await org["call"]("GET", f"{M}/connection", "adm")).json()["data"]["syncing"] is True
    await org["db"][sv.CONN].update_one({}, {"$set": {"sync_claim.at": sv._now() - timedelta(minutes=11)}})
    assert (await sv.sync(org["db"], "schedule"))["ran"] is True and org["meta"].calls == 1


async def test_a_bug_mid_sync_still_lets_go_of_the_claim(org, monkeypatch):
    await connect(org)

    async def boom(*a, **k):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(sv, "store_accounts", boom)
    res = await sv.sync(org["db"], "schedule")
    assert res["ran"] is True and res["ok"] is False
    conn = await sv.get_connection(org["db"])
    assert conn["sync_claim"] is None and conn["last_sync"]["error"]["kind"] == "internal"


async def test_the_scheduler_reads_meta_once_an_hour(org):
    assert await sv.run_due(org["db"]) is False                               # nothing connected
    await connect(org)
    org["meta"].calls = 0
    now = sv._now()
    assert await sv.run_due(org["db"], now + timedelta(minutes=59)) is False
    assert await sv.run_due(org["db"], now + timedelta(minutes=61)) is True and org["meta"].calls == 1
    assert (await sv.get_connection(org["db"]))["last_sync"]["trigger"] == "schedule"


async def test_sync_now_cannot_be_hammered(org):
    await connect(org)
    r = await org["call"]("POST", f"{M}/sync", "adm")
    assert r.status_code == 429 and "a moment ago" in r.json()["message"]
    await org["db"][sv.CONN].update_one({}, {"$set": {"last_sync.started_at": sv._now() - timedelta(minutes=2)}})
    r = await org["call"]("POST", f"{M}/sync", "adm")
    assert r.status_code == 200 and r.json()["message"] == "Read 3 ad accounts from Meta"


# ── The client itself (no database, no network) ───────────────────────────────

def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_client_sends_the_token_in_a_header_never_in_the_url():
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        if request.url.path.endswith("/me"):
            return httpx.Response(200, json={"id": "1", "name": "SU"})
        if request.url.path.endswith("/me/permissions"):
            return httpx.Response(200, json={"data": [{"permission": "ads_read", "status": "granted"},
                                                      {"permission": "email", "status": "declined"}]})
        return httpx.Response(200, json={"data": []})

    async with _client(handler) as c:
        info = await mc.identify(TOKEN, c)
        await mc.list_ad_accounts(TOKEN, c)
    assert info == {"id": "1", "name": "SU", "scopes": ["ads_read"]}
    assert len(seen) == 3 and all(r.method == "GET" for r in seen)
    assert all(r.headers["authorization"] == f"Bearer {TOKEN}" for r in seen)
    assert not any(TOKEN in str(r.url) for r in seen)
    assert all(f"/{settings.meta_graph_version}/" in str(r.url) for r in seen)


async def test_client_follows_pages_by_cursor_and_drops_duplicates():
    pages = {None: (["act_1", "act_2"], "c1"), "c1": (["act_2", "act_3"], "c2"), "c2": (["act_4"], None)}
    asked = []

    def handler(request: httpx.Request):
        after = request.url.params.get("after")
        asked.append(after)
        ids, nxt = pages[after]
        body = {"data": [{"id": i} for i in ids], "paging": {"cursors": {"after": nxt or "end"}}}
        if nxt:
            body["paging"]["next"] = f"https://graph.facebook.com/x?access_token=LEAK&after={nxt}"
        return httpx.Response(200, json=body)

    async with _client(handler) as c:
        rows = await mc.list_ad_accounts(TOKEN, c)
    assert [r["id"] for r in rows] == ["act_1", "act_2", "act_3", "act_4"] and asked == [None, "c1", "c2"]


async def test_client_stops_a_paging_loop():
    n = {"calls": 0}

    def handler(request: httpx.Request):
        n["calls"] += 1
        return httpx.Response(200, json={"data": [{"id": f"act_{n['calls']}"}],
                                         "paging": {"cursors": {"after": f"c{n['calls']}"}, "next": "x"}})

    async with _client(handler) as c:
        rows = await mc.list_ad_accounts(TOKEN, c)
    assert n["calls"] == mc.MAX_PAGES and len(rows) == mc.MAX_PAGES


@pytest.mark.parametrize("status,error,kind", [
    (400, {"message": "Invalid OAuth access token.", "code": 190}, "token"),
    (401, {}, "token"),
    (400, {"message": "(#200) Requires ads_read", "code": 200}, "permission"),
    (403, {"message": "(#10) Not permitted", "code": 10}, "permission"),
    (400, {"message": "(#17) User request limit reached", "code": 17}, "rate_limit"),
    (400, {"message": "Ad account has too many API calls", "code": 80004}, "rate_limit"),
    (429, {}, "rate_limit"),
    (400, {"message": "(#2635) You are calling a deprecated version", "code": 2635}, "version"),
    (500, {"message": "An unknown error occurred", "code": 1}, "meta"),
])
async def test_client_says_whose_move_an_error_is(status, error, kind):
    async with _client(lambda r: httpx.Response(status, json={"error": error} if error else {})) as c:
        with pytest.raises(MetaError) as e:
            await mc.list_ad_accounts(TOKEN, c)
    assert e.value.kind == kind


async def test_client_errors_never_carry_the_token():
    def echo(request: httpx.Request):
        return httpx.Response(400, json={"error": {"message": f"Bad token {TOKEN} supplied", "code": 190, "fbtrace_id": "T1"}})

    async with _client(echo) as c:
        with pytest.raises(MetaError) as e:
            await mc.list_ad_accounts(TOKEN, c)
    assert TOKEN not in e.value.message and TOKEN not in str(e.value.public()) and e.value.trace == "T1"

    def down(request: httpx.Request):
        raise httpx.ConnectError(f"cannot connect to https://x/?access_token={TOKEN}")

    async with _client(down) as c:
        with pytest.raises(MetaError) as e:
            await mc.identify(TOKEN, c)
    assert e.value.kind == "network" and TOKEN not in e.value.message

    async with _client(lambda r: httpx.Response(200, text="<html>")) as c:
        with pytest.raises(MetaError) as e:
            await mc.list_ad_accounts(TOKEN, c)
    assert e.value.kind == "meta"


async def test_client_carries_on_when_meta_will_not_list_permissions():
    def handler(request: httpx.Request):
        if request.url.path.endswith("/me/permissions"):
            return httpx.Response(400, json={"error": {"message": "(#100) Unsupported get request", "code": 100}})
        return httpx.Response(200, json={"id": "1", "name": "SU"})

    async with _client(handler) as c:
        info = await mc.identify(TOKEN, c)
    assert info == {"id": "1", "name": "SU", "scopes": []}
