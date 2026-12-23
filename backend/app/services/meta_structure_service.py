"""
Meta campaigns, ad sets and ads — what sits inside each ad account, read-only
(phase 3 of the Meta connection, 2026-12-23; accounts and the token are in
services/meta_accounts_service.py).

Rules worth knowing
-------------------
* **One account at a time.** Meta limits calls per ad account, so accounts are
  read in turn, the longest-unread first, each every META_STRUCTURE_MINUTES.
  When Meta says "slow down" everything pauses for `RATE_PAUSE`.
* **An account is claimed before it is read** (one atomic update), so several
  workers, or a person pressing Sync, never read the same account twice at once.
* **All or nothing.** Campaigns, ad sets and ads are all fetched before any is
  stored; a failure half-way changes nothing that is shown.
* **Gone is kept.** What Meta stops returning (archived, deleted) is marked
  `missing_since`, never deleted — ad reports will link to these. If a list was
  cut short by the page cap, nothing at that level is marked gone.
* **Sync starts and returns.** A big account takes longer than a web request
  should, so the button starts the read and the page asks until it is done.
* **Money** is whole minor units of the account's currency. Meta's reference
  only says "account currency" for budgets; treated like the spend cap.
* **Thumbnails** are Meta's own links and may stop working; each read brings new
  ones, and the page falls back to an icon.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

from pymongo import UpdateOne

from app.config import settings
from app.services import meta_accounts_service as acc
from app.services import meta_client
from app.services.meta_accounts_service import ACCOUNTS, CONN, CONN_ID, MetaAccountsError, _aware, _minor, _s
from app.services.meta_client import MetaError
from app.utils.encryption import decrypt
from app.utils.timezone import utc_iso

logger = logging.getLogger(__name__)

COLL = {"campaigns": "meta_campaigns", "adsets": "meta_adsets", "ads": "meta_ads"}
CLAIM_TTL = timedelta(minutes=15)
MANUAL_GAP = timedelta(seconds=60)
RATE_PAUSE = timedelta(minutes=30)
PER_TICK = 5                          # accounts one scheduler tick may read
PAGE = 100
CLOSED_CODES = [100, 101, 202]        # closing / closed accounts aren't re-read

# effective_status → (label, bucket). Bucket drives colour, filter and order.
BUCKETS = ("attention", "active", "review", "paused", "ended")
STATUS = {
    "ACTIVE": ("Active", "active"),
    "PAUSED": ("Paused", "paused"),
    "CAMPAIGN_PAUSED": ("Campaign paused", "paused"),
    "ADSET_PAUSED": ("Ad set paused", "paused"),
    "PENDING_REVIEW": ("In review", "review"),
    "IN_PROCESS": ("Processing", "review"),
    "PREAPPROVED": ("Pre-approved", "review"),
    "PENDING_BILLING_INFO": ("Billing details needed", "attention"),
    "DISAPPROVED": ("Rejected", "attention"),
    "WITH_ISSUES": ("Has issues", "attention"),
    "ARCHIVED": ("Archived", "ended"),
    "DELETED": ("Deleted", "ended"),
}

_running: set[asyncio.Task] = set()   # keeps started syncs from being garbage-collected


def _time(raw) -> datetime | None:
    """Meta's time — "2026-01-31T10:00:00+0530" or a unix timestamp — as UTC."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        if isinstance(raw, (int, float)) or str(raw).isdigit():
            return datetime.fromtimestamp(int(raw), tz=timezone.utc) if int(raw) > 0 else None
        d = datetime.fromisoformat(str(raw))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _problems(row: dict) -> list[str]:
    """Why Meta rejected or flagged it, in Meta's words."""
    out: list[str] = []
    for i in row.get("issues_info") or []:
        if isinstance(i, dict):
            out.append(_s(i.get("error_summary") or i.get("error_message"), 300))
    fb = row.get("ad_review_feedback")
    fb = fb.get("global") if isinstance(fb, dict) else None
    if isinstance(fb, dict):
        out += [_s(k, 300) for k in fb]
    return list(dict.fromkeys(x for x in out if x))[:5]


def fields(level: str, row: dict, now: datetime) -> dict:
    """One row from Meta → what is stored."""
    raw = _s(row.get("effective_status") or row.get("status"), 40).upper()
    label, bucket = STATUS.get(raw, (raw.replace("_", " ").capitalize() or "Unknown", "attention"))
    end = _time(row.get("stop_time") if level == "campaigns" else row.get("end_time"))
    if raw == "ACTIVE" and end and end <= now:
        label, bucket = "Completed", "ended"          # Meta keeps saying ACTIVE after the end date
    f = {
        "name": _s(row.get("name"), 400) or _s(row.get("id"), 64),
        "status": raw, "status_label": label, "bucket": bucket, "rank": BUCKETS.index(bucket),
        "problems": _problems(row),
        "created_time": _time(row.get("created_time")), "updated_time": _time(row.get("updated_time")),
    }
    if level != "ads":
        daily, life = _minor(row.get("daily_budget")), _minor(row.get("lifetime_budget"))
        f |= {
            "budget_type": "daily" if daily else "lifetime" if life else None,
            "budget": daily or life or None,
            "budget_remaining": _minor(row.get("budget_remaining")) if (daily or life) else None,
            "start_time": _time(row.get("start_time")), "end_time": end,
        }
    if level == "campaigns":
        f["objective"] = _s(row.get("objective"), 60)
    else:
        f["campaign_id"] = _s(row.get("campaign_id"), 64)
    if level == "adsets":
        f["optimization_goal"] = _s(row.get("optimization_goal"), 60)
    if level == "ads":
        c = row.get("creative") if isinstance(row.get("creative"), dict) else {}
        thumb = _s(c.get("thumbnail_url"), 3000)
        f |= {"adset_id": _s(row.get("adset_id"), 64), "creative_title": _s(c.get("title"), 300),
              "creative_body": _s(c.get("body"), 1000), "creative_type": _s(c.get("object_type"), 40),
              "thumbnail_url": thumb if thumb.startswith("https://") else ""}
    return f


async def store(db, account_id: str, data: dict, now: datetime) -> dict:
    kids: dict[str, dict[str, int]] = {}
    for level, key, name in (("adsets", "campaign_id", "adsets"), ("ads", "campaign_id", "ads"), ("ads", "adset_id", "ads")):
        for r in data[level]:
            k = kids.setdefault(f"{key}:{_s(r.get(key), 64)}", {})
            k[name] = k.get(name, 0) + 1
    counts = {}
    for level, coll in COLL.items():
        ops = []
        for r in data[level]:
            mid = _s(r.get("id"), 64)
            f = fields(level, r, now)
            if level != "ads":
                k = kids.get(f"{'campaign_id' if level == 'campaigns' else 'adset_id'}:{mid}", {})
                f["ads_count"] = k.get("ads", 0)
                if level == "campaigns":
                    f["adsets_count"] = k.get("adsets", 0)
            ops.append(UpdateOne({"meta_id": mid}, {
                "$set": {**f, "account_id": account_id, "synced_at": now, "missing_since": None},
                "$setOnInsert": {"first_seen_at": now}}, upsert=True))
        if ops:
            await db[coll].bulk_write(ops, ordered=False)
        if level not in data["truncated"]:
            await db[coll].update_many({"account_id": account_id, "missing_since": None, "synced_at": {"$lt": now}},
                                       {"$set": {"missing_since": now}})
        counts[level] = len(ops)
    return counts


# ── Sync ──────────────────────────────────────────────────────────────────────

async def _claim(db, account_id: str, now: datetime) -> str | None:
    cid = secrets.token_hex(8)
    got = await db[ACCOUNTS].find_one_and_update(
        {"account_id": account_id,
         "$or": [{"structure_claim": None}, {"structure_claim.at": {"$lt": now - CLAIM_TTL}}]},
        {"$set": {"structure_claim": {"id": cid, "at": now}}})
    return cid if got else None


async def _run(db, account_id: str, cid: str, now: datetime, trigger: str) -> dict:
    error, counts, truncated = None, None, []
    conn = await acc.get_connection(db) or {}
    try:
        try:
            token = decrypt(conn["encrypted_token"])
        except Exception:
            raise MetaError("unreadable", "The stored token can't be read. A Super Admin needs to paste it again.") from None
        data = await meta_client.list_structure(token, account_id)
        counts = await store(db, account_id, data, now)
        truncated = data["truncated"]
    except MetaError as exc:
        error = exc.public()
        match = {"_id": CONN_ID, "encrypted_token": conn.get("encrypted_token")}     # not a token pasted meanwhile
        if exc.kind == "token":
            error["message"] = "Meta no longer accepts the token. A Super Admin needs to paste a new one."
            await db[CONN].update_one(match, {"$set": {"status": "token_invalid"}})
        elif exc.kind != "unreadable":
            error["message"] = acc._meta_message(exc)[0]
        if exc.kind == "rate_limit":
            await db[CONN].update_one(match, {"$set": {"structure_pause_until": acc._now() + RATE_PAUSE}})
        logger.warning("Meta campaign sync failed: kind=%s code=%s trace=%s", exc.kind, exc.code, exc.trace)
    except Exception as exc:                      # a bug here must still release the claim
        error = {"kind": "internal", "message": "The sync stopped unexpectedly."}
        logger.exception("Meta campaign sync crashed: %s", type(exc).__name__)
    upd = {"structure_claim": None, "structure.trigger": trigger, "structure.started_at": now,
           "structure.finished_at": acc._now(), "structure.error": error}
    if error is None:                             # a failure keeps what the last good read said
        upd |= {"structure.synced_at": now, "structure.counts": counts, "structure.truncated": truncated}
    await db[ACCOUNTS].update_one({"account_id": account_id, "structure_claim.id": cid}, {"$set": upd})
    return {"ok": error is None, "counts": counts, "error": error}


async def sync_account(db, account_id: str, trigger: str = "schedule") -> dict | None:
    """Read one account now. None when somebody else is already reading it."""
    now = acc._now()
    cid = await _claim(db, account_id, now)
    return await _run(db, account_id, cid, now, trigger) if cid else None


def _paused(conn: dict, now: datetime) -> bool:
    until = _aware(conn.get("structure_pause_until"))
    return bool(until and until > now)


async def start_sync(db, user: dict, account_id: str) -> dict:
    a = await _account(db, user, account_id)
    conn = await acc.get_connection(db) or {}
    now = acc._now()
    if not conn.get("encrypted_token"):
        raise MetaAccountsError("Meta isn't connected yet.", 409)
    if conn.get("status") in ("token_invalid", "token_unreadable"):
        raise MetaAccountsError("Meta no longer accepts the token. A Super Admin needs to paste a new one.", 409)
    if _paused(conn, now):
        raise MetaAccountsError("Meta asked us to slow down. Try again in half an hour.", 429)
    last = _aware((a.get("structure") or {}).get("started_at"))
    if last and now - last < MANUAL_GAP:
        raise MetaAccountsError("This account was read a moment ago. Try again in a minute.", 429)
    cid = await _claim(db, a["account_id"], now)
    if not cid:
        raise MetaAccountsError("This account is already being read.", 409)
    task = asyncio.create_task(_run(db, a["account_id"], cid, now, "manual"))
    _running.add(task)
    task.add_done_callback(_running.discard)
    return {"syncing": True}


async def run_due(db, now: datetime | None = None) -> int:
    """Scheduler tick: read the accounts whose turn it is. Returns how many were read."""
    now = now or acc._now()
    done = 0
    cutoff = now - timedelta(minutes=max(15, settings.meta_structure_minutes))
    for _ in range(PER_TICK):
        conn = await acc.get_connection(db) or {}
        if not conn.get("encrypted_token") or conn.get("status") in ("token_invalid", "token_unreadable") or _paused(conn, now):
            break
        a = await db[ACCOUNTS].find_one(
            {"missing_since": None, "status_code": {"$nin": CLOSED_CODES}, "$and": [
                {"$or": [{"structure.started_at": None}, {"structure.started_at": {"$lte": cutoff}}]},
                {"$or": [{"structure_claim": None}, {"structure_claim.at": {"$lt": acc._now() - CLAIM_TTL}}]}]},
            sort=[("structure.started_at", 1)])
        if not a:
            break
        if await sync_account(db, a["account_id"]):
            done += 1
    return done


# ── Reading ───────────────────────────────────────────────────────────────────

async def _account(db, user: dict, account_id: str) -> dict:
    a = await acc.get_account(db, user, account_id)            # checks the role and the id
    return await db[ACCOUNTS].find_one({"account_id": a["id"]})


def public_state(a: dict) -> dict:
    s, claim = a.get("structure") or {}, a.get("structure_claim") or {}
    at = _aware(claim.get("at"))
    return {"synced_at": utc_iso(s.get("synced_at")), "counts": s.get("counts"), "truncated": s.get("truncated") or [],
            "error": (s.get("error") or {}).get("message"), "syncing": bool(at and acc._now() - at < CLAIM_TTL)}


def serialize(level: str, d: dict) -> dict:
    out = {"id": d["meta_id"], "name": d["name"], "problems": d.get("problems") or [],
           "status": {"key": d["status"], "label": d["status_label"], "bucket": d["bucket"]},
           "gone": d.get("missing_since") is not None}
    for k in ("created_time", "updated_time", "start_time", "end_time"):
        out[k] = utc_iso(d.get(k))
    for k in ("objective", "optimization_goal", "budget_type", "budget", "budget_remaining", "adsets_count", "ads_count",
              "creative_title", "creative_body", "creative_type", "thumbnail_url"):
        out[k] = d.get(k)
    return out


async def list_level(db, user: dict, level: str, parent_id: str, q: str = "", bucket: str = "", page: int = 1) -> dict:
    """The campaigns of an account, the ad sets of a campaign, or the ads of an ad set."""
    acc.require_view(user)
    trail: list[dict] = []
    if level == "campaigns":
        a = await _account(db, user, parent_id)
        match = {"account_id": a["account_id"]}
    else:
        plevel, key = ("campaigns", "campaign_id") if level == "adsets" else ("adsets", "adset_id")
        if not re.fullmatch(r"[0-9]{1,40}", parent_id or ""):
            raise MetaAccountsError("That isn't a Meta id.", 400)
        parent = await db[COLL[plevel]].find_one({"meta_id": parent_id})
        if not parent:
            raise MetaAccountsError("Not found — it may not have been read from Meta yet.", 404)
        if level == "ads":
            camp = await db[COLL["campaigns"]].find_one({"meta_id": parent.get("campaign_id")})
            if camp:
                trail.append({"level": "campaign", **serialize("campaigns", camp)})
        trail.append({"level": "campaign" if level == "adsets" else "adset", **serialize(plevel, parent)})
        a = await db[ACCOUNTS].find_one({"account_id": parent["account_id"]}) or {}
        match = {key: parent_id}
    coll = db[COLL[level]]
    summary = {b: 0 for b in BUCKETS} | {"gone": 0, "total": 0}
    async for g in coll.aggregate([{"$match": match}, {"$group": {
            "_id": {"b": "$bucket", "gone": {"$ne": ["$missing_since", None]}}, "n": {"$sum": 1}}}]):
        summary["gone" if g["_id"]["gone"] else g["_id"]["b"]] += g["n"]
        if not g["_id"]["gone"]:
            summary["total"] += g["n"]
    # Archived or deleted in Meta: only shown when asked for.
    query = {**match, "missing_since": {"$ne": None} if bucket == "gone" else None}
    if bucket in BUCKETS:
        query["bucket"] = bucket
    needle = (q or "").strip()
    if needle:
        query["$or"] = [{"name": {"$regex": re.escape(needle), "$options": "i"}}, {"meta_id": needle}]
    total = await coll.count_documents(query)
    rows = await coll.find(query).sort([("rank", 1), ("name", 1), ("meta_id", 1)]).skip((page - 1) * PAGE).to_list(PAGE)
    return {"level": level, "account": acc.serialize_account(a), "trail": trail, "sync": public_state(a),
            "items": [serialize(level, d) for d in rows], "summary": summary,
            "total": total, "page": page, "pages": max(1, -(-total // PAGE))}


async def ensure_indexes(db) -> None:
    for coll in COLL.values():
        await db[coll].create_index([("meta_id", 1)], unique=True, name="unique_meta_id")
        await db[coll].create_index([("account_id", 1), ("missing_since", 1)])
    await db[COLL["adsets"]].create_index([("campaign_id", 1)])
    await db[COLL["ads"]].create_index([("adset_id", 1)])
