"""
Meta ad accounts — one company connection to Meta, read-only, and the details of
every ad account it can see (agreed 2026-12-22, phases 1 and 2).

Until now the media team read these off Ads Manager by hand. A Super Admin
pastes the Business Manager's **system-user token** once; from then on the ad
accounts — name, status, currency, timezone, spend, cap, balance, how it is
paid for — are read from Meta every hour and shown on the Meta accounts page.

Rules worth knowing
-------------------
* **One connection for the company, not one per person.** A personal Facebook
  login expires in 60 days and leaves with the person. A system-user token
  belongs to the business and does not expire.
* **The token is write-only here.** It is stored encrypted (AES-256-GCM, the
  same key as the connectors' tokens) and no route ever returns it — only its
  last four characters, so an admin can tell which token is in place. It is
  refused outright while the server still has the placeholder encryption key.
* **Read-only towards Meta.** `meta_client` only issues GETs. A token that can
  also change ads (`ads_management`) is accepted but flagged, because the
  narrower `ads_read` is all this needs.
* **Money is whole minor units.** Meta reports amount spent, the spend cap and
  the balance as numeric strings in the currency's smallest unit (paise, fils,
  cents). They are stored as integers with the account's own currency beside
  them, and never added across currencies. A few currencies have no minor unit
  (`ZERO_DECIMAL`); their offset is 1.
* **A sync is claimed before it runs.** Two gunicorn workers each run the
  scheduler thread; `sync_claim` is taken with one atomic update, so only one
  of them calls Meta (the read-then-act race is in mistakes.md twice already).
  A claim older than `CLAIM_TTL` is treated as a crashed sync and taken over.
* **An account that disappears is kept, not deleted.** If Meta stops returning
  an account (removed from the system user, or the business lost it) the row
  stays with `missing_since`, so history and later links to ad reports survive.
* **A dead token stops the clock.** When Meta says the token is invalid the
  connection is marked `token_invalid` and the scheduler leaves it alone until
  a Super Admin pastes a new one — hammering Meta with a revoked token helps
  nobody.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.config import settings
from app.middleware.permissions import _has_permission
from app.services import meta_client
from app.services.audit_service import log_audit_event
from app.services.meta_client import MetaError
from app.utils.encryption import decrypt, encrypt
from app.utils.timezone import utc_iso

logger = logging.getLogger(__name__)

CONN, ACCOUNTS, RUNS = "meta_connection", "meta_ad_accounts", "meta_sync_runs"
CONN_ID = "default"

ELEVATED_ROLES = ("Super Admin", "Admin", "Coordinator")
MODULE = "meta_accounts"                     # role permission: meta_accounts.view
PLACEHOLDER_KEY = "0" * 64
TOKEN_MIN, TOKEN_MAX = 30, 600
CLAIM_TTL = timedelta(minutes=10)
MANUAL_SYNC_GAP = timedelta(seconds=60)
POLL_SECONDS = 60
MAX_LIST = 500

# Meta's "currency offset" is 100 for almost every currency and 1 for these.
ZERO_DECIMAL = frozenset({"CLP", "COP", "CRC", "HUF", "ISK", "IDR", "JPY", "KRW", "PYG", "TWD", "VND"})

# account_status → (key, what the team reads, tone). tone drives the colour and
# the "needs attention" count: ok | attention | closed.
STATUS = {
    1:   ("active", "Active", "ok"),
    2:   ("disabled", "Disabled", "attention"),
    3:   ("unsettled", "Payment overdue", "attention"),
    7:   ("pending_risk_review", "Under risk review", "attention"),
    8:   ("pending_settlement", "Payment being settled", "attention"),
    9:   ("in_grace_period", "In grace period", "attention"),
    100: ("pending_closure", "Closing", "closed"),
    101: ("closed", "Closed", "closed"),
    201: ("any_active", "Active", "ok"),
    202: ("any_closed", "Closed", "closed"),
}
DISABLE_REASON = {
    1: ("ads_integrity_policy", "Broke Meta's advertising policies"),
    2: ("ads_ip_review", "Intellectual property review"),
    3: ("risk_payment", "Payment problem"),
    4: ("gray_account_shut_down", "Shut down by Meta"),
    5: ("ads_afc_review", "Under ad review"),
    6: ("business_integrity_rar", "Business integrity review"),
    7: ("permanent_close", "Permanently closed"),
    8: ("unused_reseller_account", "Unused reseller account"),
    9: ("unused_account", "Unused account"),
    10: ("umbrella_ad_account", "Umbrella ad account"),
    11: ("business_manager_integrity_policy", "The Business Manager broke Meta's policies"),
    12: ("misrepresented_ad_account", "Misrepresented ad account"),
    13: ("aoab_deshare_legal_entity", "Legal entity no longer shared"),
    14: ("ctx_thread_review", "Under review"),
    15: ("compromised_ad_account", "Account may be compromised"),
}
# funding_source_details.type, as far as Meta documents it.
FUNDING_TYPE = {0: "Unset", 1: "Credit card", 2: "Meta wallet", 3: "Paid credit", 4: "Extended credit",
                5: "Order", 6: "Invoice", 7: "PayPal", 8: "Local card", 12: "Direct debit", 13: "Direct debit",
                14: "Direct debit", 15: "Direct debit", 16: "Direct debit", 17: "Direct debit", 20: "Ad coupon"}


class MetaAccountsError(Exception):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.message, self.status_code = message, status_code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(v):
    return v.replace(tzinfo=timezone.utc) if isinstance(v, datetime) and v.tzinfo is None else v


# ── Who may do what ───────────────────────────────────────────────────────────

def is_super_admin(user: dict) -> bool:
    role = user.get("_role") or {}
    return bool(role.get("is_system_role") and role.get("role_name") == "Super Admin")


def can_view(user: dict) -> bool:
    """Admin roles, or any role given `meta_accounts.view`. Balances and how an
    account is paid for are not for everyone, so this is not open to all staff."""
    role = user.get("_role") or {}
    return role.get("role_name", "") in ELEVATED_ROLES or _has_permission(user, MODULE, "view")


def require_view(user: dict) -> None:
    if not can_view(user):
        raise MetaAccountsError("You don't have access to the Meta ad accounts.", 403)


def require_super_admin(user: dict) -> None:
    if not is_super_admin(user):
        raise MetaAccountsError("Only a Super Admin can connect or disconnect Meta.", 403)


# ── Small helpers ─────────────────────────────────────────────────────────────

def _minor(raw) -> int | None:
    """Meta's numeric string → whole minor units. None when absent or unreadable."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        d = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite():
        return None
    return int(d.to_integral_value())


def _int(raw) -> int | None:
    try:
        return int(raw) if raw is not None and not isinstance(raw, bool) else None
    except (TypeError, ValueError):
        return None


def _s(raw, limit: int = 200) -> str:
    return str(raw).strip()[:limit] if raw is not None else ""


def currency_offset(currency: str) -> int:
    return 1 if (currency or "").upper() in ZERO_DECIMAL else 100


def _meta_message(exc: MetaError) -> tuple[str, int]:
    """Meta's error, in words for the person who has to act on it."""
    if exc.kind == "token":
        return ("Meta didn't accept this token. Check that it was copied in full and that the system user "
                "still exists, then try again."), 422
    if exc.kind == "permission":
        return ("Meta accepted the token, but it isn't allowed to read ad accounts. Give the system user the "
                "ads_read permission and assign the ad accounts to it in Business settings."), 422
    if exc.kind == "rate_limit":
        return "Meta is asking us to slow down. Try again in a few minutes.", 429
    if exc.kind == "version":
        return (f"Meta has retired API version {settings.meta_graph_version}. "
                "META_GRAPH_VERSION needs raising on the server."), 502
    if exc.kind == "network":
        return exc.message, 502
    return f"Meta refused the request: {exc.message}", 502


def account_fields(row: dict) -> dict:
    """One row from Meta → what is stored. Unknown shapes become None, never a crash."""
    currency = _s(row.get("currency"), 8).upper()
    business = row.get("business") if isinstance(row.get("business"), dict) else {}
    funding = row.get("funding_source_details") if isinstance(row.get("funding_source_details"), dict) else {}
    cap = _minor(row.get("spend_cap"))
    return {
        "account_id": _s(row.get("id"), 64),                    # "act_1234567890"
        "number": _s(row.get("account_id"), 64),                # "1234567890"
        "name": _s(row.get("name")) or _s(row.get("id"), 64),
        "status_code": _int(row.get("account_status")),
        "disable_reason_code": _int(row.get("disable_reason")),
        "currency": currency,
        "currency_offset": currency_offset(currency),
        "timezone_name": _s(row.get("timezone_name"), 64),
        "timezone_offset_hours_utc": row.get("timezone_offset_hours_utc")
        if isinstance(row.get("timezone_offset_hours_utc"), (int, float)) and not isinstance(row.get("timezone_offset_hours_utc"), bool) else None,
        "amount_spent": _minor(row.get("amount_spent")),
        "spend_cap": cap if cap else None,                      # Meta sends "0" for "no cap"
        "balance": _minor(row.get("balance")),
        "min_daily_budget": _minor(row.get("min_daily_budget")),
        "business_id": _s(business.get("id"), 64),
        "business_name": _s(business.get("name")),
        "funding_type_code": _int(funding.get("type")),
        "funding_display": _s(funding.get("display_string"), 120),
        "is_prepay": row.get("is_prepay_account") if isinstance(row.get("is_prepay_account"), bool) else None,
        "country": _s(row.get("business_country_code"), 8).upper(),
        "end_advertiser_name": _s(row.get("end_advertiser_name")),
        "meta_created_time": _s(row.get("created_time"), 40),
    }


def serialize_account(a: dict) -> dict:
    code = a.get("status_code")
    key, label, tone = STATUS.get(code, ("unknown", f"Unknown status ({code})" if code is not None else "Unknown", "attention"))
    dr = a.get("disable_reason_code")
    reason = None
    if dr:
        rk, rl = DISABLE_REASON.get(dr, ("other", f"Reason {dr}"))
        reason = {"code": dr, "key": rk, "label": rl}
    spent, cap = a.get("amount_spent"), a.get("spend_cap")
    remaining = used = None
    if cap and spent is not None:
        remaining = max(cap - spent, 0)
        used = round(min(spent / cap, 1) * 100, 1)
    ft = a.get("funding_type_code")
    gone = a.get("missing_since") is not None
    return {
        "id": a.get("account_id", ""),
        "number": a.get("number", ""),
        "name": a.get("name", ""),
        "status": {"code": code, "key": key, "label": label, "tone": tone},
        "disable_reason": reason,
        "currency": a.get("currency", ""),
        "currency_offset": a.get("currency_offset") or 100,
        "timezone_name": a.get("timezone_name", ""),
        "timezone_offset_hours_utc": a.get("timezone_offset_hours_utc"),
        "amount_spent": spent,
        "spend_cap": cap,
        "spend_remaining": remaining,
        "spend_cap_used_pct": used,
        "balance": a.get("balance"),
        "min_daily_budget": a.get("min_daily_budget"),
        "business": {"id": a.get("business_id", ""), "name": a.get("business_name", "")},
        "funding": {"type": FUNDING_TYPE.get(ft) if ft is not None else None, "display": a.get("funding_display", "")},
        "is_prepay": a.get("is_prepay"),
        "country": a.get("country", ""),
        "end_advertiser_name": a.get("end_advertiser_name", ""),
        "meta_created_time": a.get("meta_created_time", ""),
        "first_seen_at": utc_iso(a.get("first_seen_at")),
        "synced_at": utc_iso(a.get("synced_at")),
        "gone": gone,
        "gone_since": utc_iso(a.get("missing_since")),
        "ads_manager_url": f"https://adsmanager.facebook.com/adsmanager/manage/campaigns?act={a.get('number', '')}"
        if a.get("number") else "",
    }


def _public_identity(i: dict | None) -> dict | None:
    if not i:
        return None
    return {"name": i.get("name", ""), "scopes": i.get("scopes") or []}


def public_connection(conn: dict | None, user: dict) -> dict:
    """The connection as the page shows it. The token is never in here."""
    has_token = bool(conn and conn.get("encrypted_token"))
    last = (conn or {}).get("last_sync") or None
    claim = (conn or {}).get("sync_claim") or None
    syncing = bool(claim and _aware(claim.get("at")) and _now() - _aware(claim["at"]) < CLAIM_TTL)
    return {
        "connected": has_token,
        "status": (conn or {}).get("status") or ("connected" if has_token else "not_connected"),
        "token_hint": (conn or {}).get("token_hint") if has_token else None,
        "identity": _public_identity((conn or {}).get("identity")) if has_token else None,
        "warnings": ((conn or {}).get("warnings") or []) if has_token else [],
        "connected_by_name": (conn or {}).get("connected_by_name") if has_token else None,
        "connected_at": utc_iso((conn or {}).get("connected_at")) if has_token else None,
        "last_sync": {
            "trigger": last.get("trigger"),
            "started_at": utc_iso(last.get("started_at")),
            "finished_at": utc_iso(last.get("finished_at")),
            "ok": bool(last.get("ok")),
            "accounts": last.get("accounts"),
            "error": (last.get("error") or {}).get("message") if last.get("error") else None,
            "error_kind": (last.get("error") or {}).get("kind") if last.get("error") else None,
        } if last else None,
        "syncing": syncing,
        "sync_minutes": max(5, settings.meta_sync_minutes),
        "graph_version": settings.meta_graph_version,
        "can_connect": is_super_admin(user),
        "can_sync": has_token and can_view(user),
    }


async def get_connection(db) -> dict | None:
    return await db[CONN].find_one({"_id": CONN_ID})


# ── Storing what Meta returned ────────────────────────────────────────────────

async def store_accounts(db, rows: list[dict], now: datetime) -> int:
    ids: list[str] = []
    for row in rows:
        f = account_fields(row)
        if not f["account_id"]:
            continue
        ids.append(f["account_id"])
        await db[ACCOUNTS].update_one(
            {"account_id": f["account_id"]},
            {"$set": {**f, "synced_at": now, "missing_since": None}, "$setOnInsert": {"first_seen_at": now}},
            upsert=True,
        )
    # Whatever Meta no longer returns is kept and marked, not deleted.
    await db[ACCOUNTS].update_many({"account_id": {"$nin": ids}, "missing_since": None},
                                   {"$set": {"missing_since": now}})
    return len(ids)


# ── Connect / disconnect ──────────────────────────────────────────────────────

def clean_token(raw) -> str:
    token = raw.strip() if isinstance(raw, str) else ""
    if not token:
        raise MetaAccountsError("Paste the system-user token from Meta Business settings.")
    if any(c.isspace() for c in token) or not token.isascii():
        raise MetaAccountsError("That doesn't look like a Meta token — it has spaces or unusual characters in it.")
    if not TOKEN_MIN <= len(token) <= TOKEN_MAX:
        raise MetaAccountsError("That doesn't look like a Meta token — check that it was copied in full.")
    return token


async def connect(db, user: dict, raw_token, ip: str | None = None) -> dict:
    require_super_admin(user)
    token = clean_token(raw_token)
    if settings.encryption_key == PLACEHOLDER_KEY:
        raise MetaAccountsError("This server's encryption key hasn't been set, so a token can't be stored "
                                "safely. Set ENCRYPTION_KEY on the server first.", 503)
    try:
        identity = await meta_client.identify(token)
        scopes = identity.get("scopes") or []
        if scopes and "ads_read" not in scopes and "ads_management" not in scopes:
            raise MetaAccountsError("This token can't read ads. Generate it again with the ads_read permission ticked.")
        rows = await meta_client.list_ad_accounts(token)
    except MetaError as exc:
        message, status = _meta_message(exc)
        raise MetaAccountsError(message, status) from None

    warnings: list[str] = []
    if "ads_management" in scopes:
        warnings.append("This token can also change ads. Media ERP only reads; a token with ads_read alone is safer.")
    if not rows:
        warnings.append("Meta returned no ad accounts. Assign the ad accounts to the system user in Business settings, then Sync.")

    now = _now()
    await db[CONN].update_one({"_id": CONN_ID}, {"$set": {
        "encrypted_token": encrypt(token),
        "token_hint": token[-4:],
        "status": "connected",
        "identity": identity,
        "warnings": warnings,
        "connected_by": str(user["_id"]),
        "connected_by_name": user.get("name") or user.get("email") or "",
        "connected_at": now,
        "sync_claim": None,
        "last_sync": {"trigger": "connect", "started_at": now, "finished_at": _now(), "ok": True,
                      "accounts": len(rows), "error": None},
        "updated_at": now,
    }}, upsert=True)
    count = await store_accounts(db, rows, now)
    await db[RUNS].insert_one({"trigger": "connect", "started_at": now, "finished_at": _now(), "ok": True,
                               "accounts": count, "error": None, "by": str(user["_id"])})
    await log_audit_event(db, str(user["_id"]), "meta.connect", "meta_connection", CONN_ID,
                          {"accounts": count, "scopes": identity.get("scopes") or []}, ip)
    return public_connection(await get_connection(db), user)


async def disconnect(db, user: dict, ip: str | None = None) -> dict:
    """Forget the token. The accounts already read stay, marked as they were."""
    require_super_admin(user)
    conn = await get_connection(db)
    if not conn or not conn.get("encrypted_token"):
        raise MetaAccountsError("Meta isn't connected.", 404)
    await db[CONN].update_one({"_id": CONN_ID}, {"$set": {
        "encrypted_token": None, "token_hint": None, "status": "not_connected", "identity": None, "warnings": [],
        "sync_claim": None, "disconnected_by": str(user["_id"]), "disconnected_at": _now(), "updated_at": _now()}})
    await log_audit_event(db, str(user["_id"]), "meta.disconnect", "meta_connection", CONN_ID, {}, ip)
    return public_connection(await get_connection(db), user)


# ── Sync ──────────────────────────────────────────────────────────────────────

async def _claim(db, now: datetime) -> str | None:
    claim_id = secrets.token_hex(8)
    got = await db[CONN].find_one_and_update(
        {"_id": CONN_ID, "encrypted_token": {"$nin": [None, ""]},
         "$or": [{"sync_claim": None}, {"sync_claim": {"$exists": False}}, {"sync_claim.at": {"$lt": now - CLAIM_TTL}}]},
        {"$set": {"sync_claim": {"id": claim_id, "at": now}}},
    )
    return claim_id if got else None


async def sync(db, trigger: str, by: str | None = None) -> dict:
    """
    Read every ad account from Meta and store it. Returns
    {"ran": bool, "ok": bool, "accounts": int | None, "error": str | None}.
    `ran` is False when Meta isn't connected or another worker holds the claim.
    """
    now = _now()
    claim_id = await _claim(db, now)
    if not claim_id:
        return {"ran": False, "ok": False, "accounts": None, "error": None}
    conn = await get_connection(db) or {}
    error: dict | None = None
    status = conn.get("status") or "connected"
    count: int | None = None
    try:
        try:
            token = decrypt(conn["encrypted_token"])
        except Exception:
            status = "token_unreadable"
            raise MetaError("token", "The stored token can't be read with this server's encryption key. "
                                     "A Super Admin needs to paste it again.") from None
        rows = await meta_client.list_ad_accounts(token)
        count = await store_accounts(db, rows, now)
        status = "connected"
    except MetaError as exc:
        error = exc.public()
        if exc.kind == "token" and status != "token_unreadable":
            status = "token_invalid"
            error["message"] = "Meta no longer accepts the token. A Super Admin needs to paste a new one."
        elif exc.kind != "token":
            error["message"] = _meta_message(exc)[0]
        logger.warning("Meta ad account sync failed: kind=%s code=%s trace=%s", exc.kind, exc.code, exc.trace)
    except Exception as exc:                      # a bug here must still release the claim
        error = {"kind": "internal", "message": "The sync stopped unexpectedly.", "code": None, "subcode": None, "trace": None}
        logger.exception("Meta ad account sync crashed: %s", type(exc).__name__)
    finished = _now()
    run = {"trigger": trigger, "started_at": now, "finished_at": finished, "ok": error is None,
           "accounts": count, "error": error}
    # Only the holder of the claim records the result and lets go of it.
    await db[CONN].update_one({"_id": CONN_ID, "sync_claim.id": claim_id},
                              {"$set": {"last_sync": run, "status": status, "sync_claim": None, "updated_at": finished}})
    await db[RUNS].insert_one({**run, "by": by})
    return {"ran": True, "ok": error is None, "accounts": count, "error": (error or {}).get("message")}


async def sync_now(db, user: dict) -> dict:
    require_view(user)
    conn = await get_connection(db)
    if not conn or not conn.get("encrypted_token"):
        raise MetaAccountsError("Meta isn't connected yet.", 409)
    last = _aware(((conn.get("last_sync") or {}).get("started_at")))
    if last and _now() - last < MANUAL_SYNC_GAP:
        raise MetaAccountsError("The accounts were read a moment ago. Try again in a minute.", 429)
    result = await sync(db, "manual", str(user["_id"]))
    if not result["ran"]:
        raise MetaAccountsError("A sync is already running.", 409)
    if not result["ok"]:
        raise MetaAccountsError(result["error"] or "The sync failed.", 502)
    return result


def due(conn: dict | None, now: datetime) -> bool:
    """Should the scheduler read Meta now?"""
    if not conn or not conn.get("encrypted_token"):
        return False
    if conn.get("status") in ("token_invalid", "token_unreadable"):
        return False
    last = _aware(((conn.get("last_sync") or {}).get("started_at")))
    return last is None or now - last >= timedelta(minutes=max(5, settings.meta_sync_minutes))


async def run_due(db, now: datetime | None = None) -> bool:
    now = now or _now()
    if not due(await get_connection(db), now):
        return False
    return (await sync(db, "schedule"))["ran"]


# ── Reading ───────────────────────────────────────────────────────────────────

async def list_accounts(db, user: dict, q: str = "", tone: str = "", include_gone: bool = True) -> dict:
    require_view(user)
    rows = await db[ACCOUNTS].find({}).sort("name", 1).to_list(MAX_LIST)
    items = [serialize_account(a) for a in rows]
    summary = {"total": 0, "ok": 0, "attention": 0, "closed": 0, "gone": 0, "spent_by_currency": []}
    spent: dict[str, dict] = {}
    for it in items:
        if it["gone"]:
            summary["gone"] += 1
            continue
        summary["total"] += 1
        summary[it["status"]["tone"]] += 1
        if it["amount_spent"] is not None and it["currency"]:
            s = spent.setdefault(it["currency"], {"currency": it["currency"], "currency_offset": it["currency_offset"],
                                                  "amount_spent": 0, "accounts": 0})
            s["amount_spent"] += it["amount_spent"]
            s["accounts"] += 1
    summary["spent_by_currency"] = sorted(spent.values(), key=lambda s: s["currency"])
    needle = (q or "").strip().casefold()
    if needle:
        items = [it for it in items if needle in it["name"].casefold() or needle in it["number"]
                 or needle in it["business"]["name"].casefold()]
    if tone in ("ok", "attention", "closed"):
        items = [it for it in items if it["status"]["tone"] == tone and not it["gone"]]
    elif tone == "gone":
        items = [it for it in items if it["gone"]]
    elif not include_gone:
        items = [it for it in items if not it["gone"]]
    # Accounts that need someone's attention come first, then by name.
    order = {"attention": 0, "ok": 1, "closed": 2}
    items.sort(key=lambda it: (it["gone"], order.get(it["status"]["tone"], 0), it["name"].casefold()))
    return {"items": items, "summary": summary}


async def get_account(db, user: dict, account_id: str) -> dict:
    require_view(user)
    key = (account_id or "").strip()
    if not key or len(key) > 64 or not key.replace("act_", "", 1).isdigit():
        raise MetaAccountsError("That isn't a Meta ad account id.", 400)
    if not key.startswith("act_"):
        key = f"act_{key}"
    doc = await db[ACCOUNTS].find_one({"account_id": key})
    if not doc:
        raise MetaAccountsError("No such ad account.", 404)
    return serialize_account(doc)


# ── Indexes and the scheduler ─────────────────────────────────────────────────

async def ensure_indexes(db: AsyncIOMotorDatabase) -> None:
    await db[ACCOUNTS].create_index([("account_id", 1)], unique=True, name="unique_meta_ad_account")
    await db[ACCOUNTS].create_index([("name", 1)])
    # The run log is for "when did this last work?" — three months is plenty.
    await db[RUNS].create_index("started_at", expireAfterSeconds=60 * 60 * 24 * 90)


def start_meta_accounts_scheduler() -> None:
    """Entry point from main.py lifespan — runs forever in a daemon thread."""
    async def _run():
        from motor.motor_asyncio import AsyncIOMotorClient
        from app.services import meta_structure_service as structure
        client = AsyncIOMotorClient(settings.mongodb_url)
        db = client[settings.mongodb_db_name]
        await ensure_indexes(db)
        await structure.ensure_indexes(db)
        while True:
            try:
                if await run_due(db):
                    logger.info("Meta ad accounts read from Meta (scheduled)")
            except Exception as exc:
                logger.error("Meta ad account scheduler tick failed: %s", type(exc).__name__)
            try:
                await structure.run_due(db)
            except Exception as exc:
                logger.error("Meta campaign scheduler tick failed: %s", type(exc).__name__)
            await asyncio.sleep(POLL_SECONDS)

    try:
        asyncio.new_event_loop().run_until_complete(_run())
    except Exception as exc:
        logger.error("Meta ad account scheduler thread crashed: %s", type(exc).__name__)
