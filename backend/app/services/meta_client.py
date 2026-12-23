"""
Meta (Facebook) Marketing API — the few read-only calls the company connection
needs (see services/meta_accounts_service.py).

Rules worth knowing
-------------------
* **Read-only.** Every call here is a GET. Nothing in this module can change an
  ad, a budget or an account, whatever the token is allowed to do.
* **The token never goes in a URL.** It is sent as an `Authorization: Bearer`
  header, and pages are followed by their `after` cursor — Meta's ready-made
  `paging.next` link carries the token in its query string, so it is not used.
  URLs end up in access logs, proxies and error reports; headers do not.
* **The token never goes in an error or a log line.** `MetaError` carries Meta's
  own message, code and trace id only.
* **Errors say whose move it is.** `kind` is one of: `token` (the token is
  wrong, expired or revoked — a Super Admin must paste a new one), `permission`
  (the token is fine but lacks a permission or an asset), `rate_limit` (wait),
  `version` (META_GRAPH_VERSION has been retired), `network` and `meta`.
"""
from __future__ import annotations

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

TIMEOUT = httpx.Timeout(20.0, connect=8.0)
PAGE_SIZE = 100
MAX_PAGES = 50            # 5,000 ad accounts — far beyond any real business; stops a paging loop

# What is read for each ad account. All of it is plain account detail; none of
# it is a person's data.
ACCOUNT_FIELDS = ",".join([
    "id", "account_id", "name", "account_status", "disable_reason", "currency",
    "timezone_name", "timezone_offset_hours_utc", "amount_spent", "spend_cap", "balance",
    "business{id,name}", "funding_source_details", "is_prepay_account", "min_daily_budget",
    "business_country_code", "end_advertiser_name", "created_time", "owner", "age",
])

_TOKEN_CODES = {102, 190, 458, 459, 460, 463, 464, 467}
_PERMISSION_CODES = {3, 10, 200, 273, 294}
_RATE_CODES = {4, 17, 32, 613, 80000, 80003, 80004, 80014}
_VERSION_CODES = {2635}


class MetaError(Exception):
    def __init__(self, kind: str, message: str, code: int | None = None, subcode: int | None = None,
                 trace: str | None = None, http_status: int | None = None):
        super().__init__(message)
        self.kind, self.message, self.code, self.subcode = kind, message, code, subcode
        self.trace, self.http_status = trace, http_status

    def public(self) -> dict:
        """What may be stored and shown: never the token, never a URL."""
        return {"kind": self.kind, "message": self.message, "code": self.code, "subcode": self.subcode,
                "trace": self.trace}


def _base() -> str:
    return f"{settings.meta_graph_base_url.rstrip('/')}/{settings.meta_graph_version.strip('/')}"


def _kind(code: int | None, http_status: int) -> str:
    if code in _TOKEN_CODES or http_status == 401:
        return "token"
    if code in _RATE_CODES or http_status == 429:
        return "rate_limit"
    if code in _VERSION_CODES:
        return "version"
    if code in _PERMISSION_CODES or 200 <= (code or 0) <= 299 or http_status == 403:
        return "permission"
    return "meta"


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "[token]") if token and text else text


async def _get(client: httpx.AsyncClient, path: str, token: str, params: dict | None = None) -> dict:
    try:
        resp = await client.get(f"{_base()}/{path.lstrip('/')}", params=params or {},
                                headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        # Only the exception's class: its text can hold the request URL.
        raise MetaError("network", f"Couldn't reach Meta ({type(exc).__name__}). Try again in a minute.") from None
    try:
        body = resp.json()
    except ValueError:
        raise MetaError("meta", f"Meta answered with something unreadable (HTTP {resp.status_code}).",
                        http_status=resp.status_code) from None
    err = body.get("error") if isinstance(body, dict) else None
    if err or resp.status_code >= 400:
        err = err if isinstance(err, dict) else {}
        code = err.get("code") if isinstance(err.get("code"), int) else None
        message = _scrub(str(err.get("message") or f"Meta refused the request (HTTP {resp.status_code})."), token)
        raise MetaError(_kind(code, resp.status_code), message[:400], code=code,
                        subcode=err.get("error_subcode") if isinstance(err.get("error_subcode"), int) else None,
                        trace=str(err.get("fbtrace_id"))[:64] if err.get("fbtrace_id") else None,
                        http_status=resp.status_code)
    return body if isinstance(body, dict) else {}


async def identify(token: str, client: httpx.AsyncClient | None = None) -> dict:
    """
    Who the token is and which permissions it has been granted. `/me` must work
    (that is the test of the token). `/me/permissions` adds the granted scopes
    and is skipped quietly if Meta won't list them for this kind of token.

    `/debug_token` would also give the app and the expiry, but it takes the
    token as a query parameter — and httpx logs every request URL — so it is
    deliberately not used. A token that expires shows up as `token_invalid` on
    the next sync instead.
    """
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT)
    try:
        me = await _get(client, "me", token, {"fields": "id,name"})
        info: dict = {"id": str(me.get("id") or ""), "name": str(me.get("name") or ""), "scopes": []}
        try:
            rows = (await _get(client, "me/permissions", token, {"limit": 200})).get("data") or []
            info["scopes"] = sorted(str(r.get("permission")) for r in rows
                                    if isinstance(r, dict) and r.get("status") == "granted" and r.get("permission"))
        except MetaError as exc:
            if exc.kind == "token":
                raise
            logger.info("Meta would not list this token's permissions (%s) — continuing without them", exc.kind)
        return info
    finally:
        if own:
            await client.aclose()


async def list_ad_accounts(token: str, client: httpx.AsyncClient | None = None) -> list[dict]:
    """Every ad account the token can see, all pages."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT)
    out: list[dict] = []
    seen: set[str] = set()
    after: str | None = None
    try:
        for _ in range(MAX_PAGES):
            params = {"fields": ACCOUNT_FIELDS, "limit": PAGE_SIZE}
            if after:
                params["after"] = after
            body = await _get(client, "me/adaccounts", token, params)
            for row in body.get("data") or []:
                if isinstance(row, dict) and row.get("id") and row["id"] not in seen:
                    seen.add(row["id"])
                    out.append(row)
            paging = body.get("paging") or {}
            nxt = (paging.get("cursors") or {}).get("after")
            if not paging.get("next") or not nxt or nxt == after:
                break
            after = nxt
        return out
    finally:
        if own:
            await client.aclose()
