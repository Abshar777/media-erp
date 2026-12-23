"""
Meta ad accounts — the company's read-only connection to Meta and the ad
accounts it can see (see app/services/meta_accounts_service.py).

  GET    /api/v1/meta/connection          → is Meta connected, by whom, last sync   (admin roles / meta_accounts.view)
  PUT    /api/v1/meta/connection          → paste the system-user token             (Super Admin only)
  DELETE /api/v1/meta/connection          → forget the token                        (Super Admin only)
  POST   /api/v1/meta/sync                → read the accounts from Meta now         (admin roles / meta_accounts.view)
  GET    /api/v1/meta/accounts            → every ad account, with a summary        (admin roles / meta_accounts.view)
  GET    /api/v1/meta/accounts/{id}       → one ad account                          (admin roles / meta_accounts.view)

No route returns the token. Every route checks the caller's role itself — being
signed in is not enough for any of them.
"""
from fastapi import APIRouter, Depends, Query, Request
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field

from app.database import get_db
from app.middleware.auth import get_current_user
from app.services import meta_accounts_service as svc
from app.utils.response import error_response, success_response

router = APIRouter(prefix="/api/v1/meta", tags=["meta-accounts"])


class ConnectRequest(BaseModel):
    token: str = Field(min_length=1, max_length=2000)


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.get("/connection")
async def connection(current_user: dict = Depends(get_current_user),
                     db: AsyncIOMotorDatabase = Depends(get_db)):
    try:
        svc.require_view(current_user)
    except svc.MetaAccountsError as exc:
        return error_response(exc.message, status_code=exc.status_code)
    return success_response(data=svc.public_connection(await svc.get_connection(db), current_user))


@router.put("/connection")
async def connect(body: ConnectRequest, request: Request,
                  current_user: dict = Depends(get_current_user),
                  db: AsyncIOMotorDatabase = Depends(get_db)):
    try:
        data = await svc.connect(db, current_user, body.token, _ip(request))
    except svc.MetaAccountsError as exc:
        return error_response(exc.message, status_code=exc.status_code)
    n = (data.get("last_sync") or {}).get("accounts") or 0
    return success_response(data=data, message=f"Connected to Meta — {n} ad account{'' if n == 1 else 's'} found")


@router.delete("/connection")
async def disconnect(request: Request,
                     current_user: dict = Depends(get_current_user),
                     db: AsyncIOMotorDatabase = Depends(get_db)):
    try:
        data = await svc.disconnect(db, current_user, _ip(request))
    except svc.MetaAccountsError as exc:
        return error_response(exc.message, status_code=exc.status_code)
    return success_response(data=data, message="Meta disconnected — the token has been removed")


@router.post("/sync")
async def sync_now(current_user: dict = Depends(get_current_user),
                   db: AsyncIOMotorDatabase = Depends(get_db)):
    try:
        result = await svc.sync_now(db, current_user)
    except svc.MetaAccountsError as exc:
        return error_response(exc.message, status_code=exc.status_code)
    n = result.get("accounts") or 0
    return success_response(data=svc.public_connection(await svc.get_connection(db), current_user),
                            message=f"Read {n} ad account{'' if n == 1 else 's'} from Meta")


@router.get("/accounts")
async def accounts(q: str = Query(default="", max_length=100),
                   tone: str = Query(default="", max_length=20),
                   current_user: dict = Depends(get_current_user),
                   db: AsyncIOMotorDatabase = Depends(get_db)):
    try:
        data = await svc.list_accounts(db, current_user, q, tone)
    except svc.MetaAccountsError as exc:
        return error_response(exc.message, status_code=exc.status_code)
    return success_response(data=data)


@router.get("/accounts/{account_id}")
async def account(account_id: str,
                  current_user: dict = Depends(get_current_user),
                  db: AsyncIOMotorDatabase = Depends(get_db)):
    try:
        data = await svc.get_account(db, current_user, account_id)
    except svc.MetaAccountsError as exc:
        return error_response(exc.message, status_code=exc.status_code)
    return success_response(data=data)
