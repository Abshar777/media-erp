"""
Signing in to the demo — used in the demo's own process only. Every visitor is the same made-up Super Admin: they may
add, change and delete as one, and it is all thrown away when the demo closes. What they may not do is lock the next
visitor out: that account, its password and the Super Admin role stay as they are.
"""
import os
import re
import time
from urllib.parse import unquote

from fastapi.responses import JSONResponse
from jose import JWTError, jwt

from app.demo.child import uploads_dir
from app.demo.people import ADMIN_ID, SUPER_ROLE_ID, admin_docs

_spent: dict[str, float] = {}


async def demo_sign_in(token: str, db) -> dict | None:
    """Root's pass for one opening → the demo's Super Admin; None when the pass is not good."""
    try:
        p = jwt.decode(token, os.environ.get("DEMO_LAUNCH_KEY") or "-", algorithms=["HS256"], audience="portal-demo")
    except JWTError:
        return None
    jti, now = str(p.get("jti") or ""), time.time()
    for k in [k for k, at in _spent.items() if now - at > 600]:
        del _spent[k]
    if not jti or not p.get("exp") or jti in _spent:
        return None
    _spent[jti] = now
    user, role = admin_docs()
    # Whatever the last visitor found a way to change about them, put back.
    await db["roles"].replace_one({"_id": role["_id"]}, role, upsert=True)
    await db["users"].replace_one({"_id": user["_id"]}, user, upsert=True)
    return user


def plain(path: str) -> str:
    """An address as the routes read it: %-codes undone, doubled slashes made one."""
    return re.sub(r"/{2,}", "/", unquote(path.split("?")[0]))


_KEPT = re.compile(rf"/api/v1/(users/{ADMIN_ID}|roles/{SUPER_ROLE_ID}|auth/(forgot|reset)-password)(/|$)", re.I)
_OWN = re.compile(r"/api/v1/auth/(me|password|2fa)(/|$)", re.I)


class DemoGuard:
    """Keeps the demo's own account, its password and its role as they are."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            path = plain(scope["path"])
            no = ""
            if _KEPT.match(path) or (_OWN.match(path) and self._who(scope) == ADMIN_ID):
                no = "The demo's own account stays as it is, so the next visitor can sign in. Everything else can be changed."
            elif path.startswith("/api/v1/media/") and sum(f.stat().st_size for f in uploads_dir().iterdir()) > 300_000_000:
                no = "The demo has no more room for files. It starts afresh each day."
            if no:
                return await JSONResponse({"success": False, "message": no, "detail": no, "data": None}, 403)(scope, receive, send)
        await self.app(scope, receive, send)

    @staticmethod
    def _who(scope) -> str:
        from app.utils.jwt import decode_access_token
        head = dict(scope["headers"]).get(b"authorization", b"").decode("latin1")
        try:
            return str(decode_access_token(head[7:].strip()).get("sub"))
        except JWTError:
            return ADMIN_ID
