"""
Meta campaigns, ad sets and ads (app/services/meta_structure_service.py, phase 3).

Meta is never called: the service runs against a fake, the client against
httpx's MockTransport. People and connection come from test_meta_accounts.
"""
import asyncio
from datetime import timedelta

import httpx
import pytest

from app.services import meta_accounts_service as sv
from app.services import meta_client as mc
from app.services import meta_structure_service as st
from app.services.meta_client import MetaError
from tests.test_meta_accounts import M, TOKEN, acct, connect, org  # noqa: F401  (org is the fixture)


def tree():
    return {
        "truncated": [],
        "campaigns": [
            {"id": "11", "name": "Leads (Dubai)", "status": "ACTIVE", "effective_status": "ACTIVE", "objective": "OUTCOME_LEADS",
             "daily_budget": "50000", "budget_remaining": "12000", "start_time": "2026-01-31T10:00:00+0530"},
            {"id": "12", "name": "Brand", "effective_status": "PAUSED", "lifetime_budget": "900000", "daily_budget": "0"},
            {"id": "13", "name": "Diwali", "effective_status": "ACTIVE", "stop_time": "2025-11-01T00:00:00+0000"},
        ],
        "adsets": [
            {"id": "21", "campaign_id": "11", "name": "18-24", "effective_status": "ACTIVE", "optimization_goal": "LEAD_GENERATION"},
            {"id": "22", "campaign_id": "11", "name": "25-34", "effective_status": "WITH_ISSUES", "end_time": 1900000000,
             "issues_info": [{"error_summary": "Audience too small"}]},
        ],
        "ads": [
            {"id": "31", "campaign_id": "11", "adset_id": "21", "name": "Video A", "effective_status": "ACTIVE",
             "creative": {"id": "1", "thumbnail_url": "https://cdn.example/a.jpg", "title": "Learn", "body": "Join us"}},
            {"id": "32", "campaign_id": "11", "adset_id": "21", "name": "Image B", "effective_status": "DISAPPROVED",
             "ad_review_feedback": {"global": {"Misleading claims": "…"}}, "creative": {"thumbnail_url": "javascript:alert(1)"}},
            {"id": "33", "campaign_id": "11", "adset_id": "22", "name": "C", "effective_status": "SOMETHING_NEW", "creative": None},
        ],
    }


class Fake:
    def __init__(self):
        self.data, self.fail, self.calls, self.delay = tree(), None, [], 0.0

    async def __call__(self, token, account_id, client=None):
        assert token == TOKEN
        self.calls.append(account_id)
        await asyncio.sleep(self.delay)
        if self.fail:
            raise self.fail
        return self.data


@pytest.fixture
async def o(org, monkeypatch):  # noqa: F811
    fake = Fake()
    monkeypatch.setattr(mc, "list_structure", fake)
    await st.ensure_indexes(org["db"])
    assert (await connect(org)).status_code == 200
    org["fake"] = fake
    return org


async def get(o, path, who="adm", **params):
    r = await o["call"]("GET", f"{M}{path}", who, params=params)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def test_drill_down_from_account_to_ads(o):
    assert (await st.sync_account(o["db"], "act_101"))["counts"] == {"campaigns": 3, "adsets": 2, "ads": 3}
    d = await get(o, "/accounts/act_101/campaigns")
    assert [(c["id"], c["status"]["label"]) for c in d["items"]] == [("11", "Active"), ("12", "Paused"), ("13", "Completed")]
    c = d["items"][0]
    assert (c["adsets_count"], c["ads_count"], c["budget_type"], c["budget"], c["budget_remaining"]) == (2, 3, "daily", 50000, 12000)
    assert c["start_time"] == "2026-01-31T04:30:00+00:00"
    assert (d["items"][1]["budget_type"], d["items"][1]["budget"]) == ("lifetime", 900000)
    assert d["items"][2]["budget"] is None and d["items"][2]["adsets_count"] == 0
    assert d["account"]["currency"] == "INR" and d["sync"]["counts"]["ads"] == 3 and d["sync"]["syncing"] is False
    assert d["summary"] == {"attention": 0, "active": 1, "review": 0, "paused": 1, "ended": 1, "gone": 0, "total": 3}

    d = await get(o, "/campaigns/11/adsets")
    assert [t["name"] for t in d["trail"]] == ["Leads (Dubai)"]
    assert [(s["id"], s["ads_count"]) for s in d["items"]] == [("22", 1), ("21", 2)]          # trouble first
    assert d["items"][0]["problems"] == ["Audience too small"] and d["items"][0]["end_time"].startswith("2030-")

    d = await get(o, "/adsets/21/ads")
    assert [(t["level"], t["id"]) for t in d["trail"]] == [("campaign", "11"), ("adset", "21")]
    bad, good = d["items"]
    assert bad["status"]["label"] == "Rejected" and bad["problems"] == ["Misleading claims"] and bad["thumbnail_url"] == ""
    assert good["thumbnail_url"] == "https://cdn.example/a.jpg" and good["creative_title"] == "Learn"
    assert (await get(o, "/adsets/22/ads"))["items"][0]["status"] == {"key": "SOMETHING_NEW", "label": "Something new", "bucket": "attention"}


async def test_search_filter_and_pages(o, monkeypatch):
    await st.sync_account(o["db"], "act_101")
    assert [c["id"] for c in (await get(o, "/accounts/act_101/campaigns", q="(dubai"))["items"]] == ["11"]   # not a pattern
    assert [c["id"] for c in (await get(o, "/accounts/act_101/campaigns", q="12"))["items"]] == ["12"]
    assert [c["id"] for c in (await get(o, "/accounts/act_101/campaigns", bucket="paused"))["items"]] == ["12"]
    monkeypatch.setattr(st, "PAGE", 2)
    p2 = await get(o, "/accounts/act_101/campaigns", page=2)
    assert (p2["pages"], p2["total"], [c["id"] for c in p2["items"]]) == (2, 3, ["13"])
    assert (await get(o, "/accounts/act_102/campaigns"))["items"] == []                       # not read yet


async def test_gone_is_kept_and_a_cut_list_marks_nothing_gone(o):
    await st.sync_account(o["db"], "act_101")
    o["fake"].data["campaigns"] = o["fake"].data["campaigns"][:1]
    o["fake"].data["ads"] = o["fake"].data["ads"][:1]
    o["fake"].data["truncated"] = ["ads"]
    await st.sync_account(o["db"], "act_101")
    d = await get(o, "/accounts/act_101/campaigns")
    assert [c["id"] for c in d["items"]] == ["11"] and d["summary"]["gone"] == 2 and d["sync"]["truncated"] == ["ads"]
    assert {c["id"] for c in (await get(o, "/accounts/act_101/campaigns", bucket="gone"))["items"]} == {"12", "13"}
    assert (await get(o, "/adsets/21/ads"))["total"] == 2
    o["fake"].data = tree()
    await st.sync_account(o["db"], "act_101")
    assert (await get(o, "/accounts/act_101/campaigns"))["summary"]["gone"] == 0
    assert await o["db"]["meta_campaigns"].count_documents({}) == 3


async def test_a_failure_changes_nothing_shown(o):
    await st.sync_account(o["db"], "act_101")
    o["fake"].fail = MetaError("network", "Couldn't reach Meta.")
    assert (await st.sync_account(o["db"], "act_101"))["ok"] is False
    d = await get(o, "/accounts/act_101/campaigns")
    assert d["summary"]["total"] == 3 and d["sync"]["error"] and d["sync"]["synced_at"] and d["sync"]["counts"]["campaigns"] == 3


async def test_a_bug_lets_go_of_the_claim(o, monkeypatch):
    async def boom(*a):
        raise RuntimeError
    monkeypatch.setattr(st, "store", boom)
    assert (await st.sync_account(o["db"], "act_101"))["error"]["kind"] == "internal"
    assert (await o["db"][sv.ACCOUNTS].find_one({"account_id": "act_101"}))["structure_claim"] is None


async def test_two_at_once_read_meta_once_and_a_crash_is_taken_over(o):
    o["fake"].delay = 0.1
    res = await asyncio.gather(*(st.sync_account(o["db"], "act_101") for _ in range(5)))
    assert sum(r is not None for r in res) == 1 and len(o["fake"].calls) == 1
    claim = {"structure_claim": {"id": "dead", "at": sv._now() - timedelta(minutes=16)}}
    await o["db"][sv.ACCOUNTS].update_one({"account_id": "act_101"}, {"$set": claim})
    assert await st.sync_account(o["db"], "act_101")


async def test_scheduler_reads_each_open_account_in_turn(o):
    o["meta"].accounts.append(acct(104, "Closed", status=101))
    await sv.sync(o["db"], "schedule")
    assert await st.run_due(o["db"]) == 3 and sorted(o["fake"].calls) == ["act_101", "act_102", "act_103"]
    assert await st.run_due(o["db"]) == 0
    old = sv._now() - timedelta(minutes=181)
    await o["db"][sv.ACCOUNTS].update_one({"account_id": "act_102"}, {"$set": {"structure.started_at": old}})
    assert await st.run_due(o["db"]) == 1 and o["fake"].calls[-1] == "act_102"


async def test_rate_limit_pauses_everything_for_a_while(o):
    o["fake"].fail = MetaError("rate_limit", "slow down", code=80004)
    assert await st.run_due(o["db"]) == 1 and len(o["fake"].calls) == 1                       # stopped after the first
    assert (await o["call"]("POST", f"{M}/accounts/act_103/sync", "adm")).status_code == 429
    o["fake"].fail = None
    assert await st.run_due(o["db"]) == 0
    assert await st.run_due(o["db"], sv._now() + timedelta(minutes=31)) > 0


async def test_dead_token_stops_and_is_shown(o):
    o["fake"].fail = MetaError("token", "bad", code=190)
    assert await st.run_due(o["db"]) == 1 and len(o["fake"].calls) == 1
    assert (await sv.get_connection(o["db"]))["status"] == "token_invalid"
    assert (await o["call"]("POST", f"{M}/accounts/act_103/sync", "adm")).status_code == 409


async def test_sync_button_starts_and_returns(o):
    o["fake"].delay = 0.2
    r = await o["call"]("POST", f"{M}/accounts/act_101/sync", "buyer")
    assert r.status_code == 202, r.text
    assert (await get(o, "/accounts/act_101/campaigns"))["sync"]["syncing"] is True
    assert (await o["call"]("POST", f"{M}/accounts/act_101/sync", "adm")).status_code == 409
    await asyncio.gather(*st._running)
    d = await get(o, "/accounts/act_101/campaigns")
    assert d["sync"]["syncing"] is False and len(d["items"]) == 3
    assert (await o["call"]("POST", f"{M}/accounts/act_101/sync", "adm")).status_code == 429


@pytest.mark.parametrize("who,code", [(None, 401), ("emp", 403), ("lead", 403), ("buyer", 200)])
async def test_who_may_look(o, who, code):
    await st.sync_account(o["db"], "act_101")
    for path in ("/accounts/act_101/campaigns", "/campaigns/11/adsets", "/adsets/21/ads"):
        assert (await o["call"]("GET", M + path, who)).status_code == code, path
    if code != 200:
        assert (await o["call"]("POST", f"{M}/accounts/act_101/sync", who)).status_code == code


async def test_bad_and_unknown_ids(o):
    for path, code in (("/accounts/abc/campaigns", 400), ("/accounts/act_999/campaigns", 404), ("/campaigns/x1/adsets", 400),
                       ("/campaigns/999/adsets", 404), ("/adsets/999/ads", 404), ("/accounts/act_101/campaigns?page=0", 422)):
        assert (await o["call"]("GET", M + path, "adm")).status_code == code, path


async def test_client_reads_all_three_and_asks_for_less_when_told():
    seen = []

    def handler(req: httpx.Request):
        level, limit = req.url.path.rsplit("/", 1)[1], int(req.url.params["limit"])
        seen.append((level, limit))
        assert req.method == "GET" and TOKEN not in str(req.url)
        if level == "ads" and limit > 25:
            return httpx.Response(500, json={"error": {"message": "Please reduce the amount of data", "code": 1}})
        return httpx.Response(200, json={"data": [{"id": f"{level}1"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        d = await mc.list_structure(TOKEN, "act_1", c)
    assert [d[k][0]["id"] for k in ("campaigns", "adsets", "ads")] == ["campaigns1", "adsets1", "ads1"] and d["truncated"] == []
    assert seen == [("campaigns", 100), ("adsets", 100), ("ads", 100), ("ads", 25)]


async def test_client_says_when_a_list_was_cut_short(monkeypatch):
    n = iter(range(10_000))

    def handler(req):
        i = next(n)
        return httpx.Response(200, json={"data": [{"id": str(i)}], "paging": {"next": "x", "cursors": {"after": f"c{i}"}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        assert (await mc.list_structure(TOKEN, "act_1", c))["truncated"] == ["campaigns", "adsets", "ads"]
