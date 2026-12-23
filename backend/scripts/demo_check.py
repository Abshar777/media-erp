"""Run by demo-check.sh. Ports 5451 (the server) and 5459 (stands for every outside system: it must stay silent)."""
import asyncio
import atexit
import hashlib
import hmac
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
import httpx                                      # noqa: E402
import websockets                                 # noqa: E402
from bson import ObjectId, json_util              # noqa: E402
from jose import jwt                              # noqa: E402
from pymongo import MongoClient                   # noqa: E402

PORT, OUTSIDE, SECRET, JWT_KEY = 5451, 5459, "check-shared-secret", "check-live-jwt"
LIVE = f"http://127.0.0.1:{PORT}/api/v1"
DEMO = f"{LIVE}/in-demo"
MARK = "LIVEMARK"
TMP = Path(os.environ["TMPDIR"])
RUN = str(Path(__file__).resolve().parents[1] / "app/demo/run.py")
ADMIN, SUPER = "6a0000000000000000000a01", "6a0000000000000000000b01"
passed, failed = 0, []


def ok(name: str, good, more="") -> None:
    global passed
    if good:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed.append(name)
        print(f"  FAIL {name} {str(more)[:300]}")


def launch(key=None, **over) -> str:
    k = key or hmac.new(SECRET.encode(), b"root demo launch", hashlib.sha256).hexdigest()
    now = int(time.time())
    return jwt.encode({"aud": "portal-demo", "jti": uuid.uuid4().hex, "iat": now, "exp": now + 300, **over}, k, algorithm="HS256")


def server(**more) -> subprocess.Popen:
    env = {**os.environ, "REDIS_URL": f"redis://127.0.0.1:{OUTSIDE}/0", "JWT_SECRET_KEY": JWT_KEY, "ROOT_ERP_SECRET": SECRET, "DEBUG": "false",
           "ROOT_ERP_API_URL": f"http://127.0.0.1:{OUTSIDE}", "FINANCE_API_URL": f"http://127.0.0.1:{OUTSIDE}", "MAIL_USERNAME": MARK,
           "MAIL_PASSWORD": MARK, "R2_PUBLIC_URL": f"http://{MARK}.example", **more}
    log = open(TMP / "server.log", "ab")
    p = subprocess.Popen([sys.executable, "-m", "gunicorn", "app.main:app", "--worker-class", "uvicorn.workers.UvicornWorker", "--workers", "2",
                          "--bind", f"127.0.0.1:{PORT}"], env=env, stdout=log, stderr=log, start_new_session=True)
    for _ in range(120):
        time.sleep(0.5)
        try:
            if httpx.get(f"{LIVE}/health", timeout=3).status_code == 200:
                return p
        except httpx.HTTPError:
            pass
    sys.exit(f"the server did not start\n{(TMP / 'server.log').read_text()[-3000:]}")


def tidy() -> None:
    try:
        os.killpg(srv.pid, signal.SIGKILL)
    except (NameError, ProcessLookupError, PermissionError):
        pass


atexit.register(tidy)


def programs() -> list[tuple[int, int, str]]:
    """The demo's own programs: (pid, parent, command)."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout
    rows = [ln.split(None, 2) for ln in out.splitlines()]
    return [(int(a), int(b), c) for a, b, c in rows if "/bin/sh -c" not in c and (RUN in c or f"{TMP}/demo-media-" in c)]


def gone(seconds: float = 15) -> bool:
    until = time.time() + seconds
    while time.time() < until:
        if not programs() and not list(TMP.glob("demo-media-*")):
            return True
        time.sleep(0.3)
    return False


def call(method: str, path: str, token: str | None = None, base: str = DEMO, **kw) -> httpx.Response:
    headers = {**({"Authorization": f"Bearer {token}"} if token else {}), **kw.pop("headers", {})}
    return httpx.request(method, f"{base}{path}", headers=headers, timeout=45, **kw)


def enter(token: str | None = None) -> httpx.Response:
    t = token or launch()
    return call("POST", "/auth/sso-login", t, json={"ssoToken": t})


# ── The live side ─────────────────────────────────────────────────────────────

db = MongoClient(os.environ["MONGODB_URL"])[os.environ["MONGODB_DB_NAME"]]
live_id = ObjectId()
role_id = ObjectId()
db["roles"].insert_one({"_id": role_id, "role_name": "Super Admin", "is_system_role": True, "permissions": {}, "description": MARK})
db["users"].insert_one({"_id": live_id, "email": f"{MARK.lower()}@live.example", "name": f"{MARK} Person", "role_id": str(role_id), "is_active": True, "hashed_password": MARK})
db["project_tasks"].insert_one({"title": f"{MARK} task", "status": "pending", "assigned_to": str(live_id), "history": []})
db["clients"].insert_one({"name": f"{MARK} client", "agency_user_id": str(live_id)})

heard: list[bytes] = []


def outside() -> None:
    s = socket.create_server(("127.0.0.1", OUTSIDE))
    while True:
        c, _ = s.accept()
        c.settimeout(1)
        try:
            heard.append(c.recv(300))
        except OSError:
            heard.append(b"")
        c.close()


def live_now() -> str:
    return hashlib.sha256("".join(f"{n}{json_util.dumps(list(db[n].find().sort('_id', 1)))}" for n in sorted(db.list_collection_names())).encode()).hexdigest()


threading.Thread(target=outside, daemon=True).start()
srv = server()
time.sleep(2)
before = live_now()
live_token = jwt.encode({"sub": str(live_id), "role_id": str(role_id), "type": "access", "exp": int(time.time()) + 3000}, JWT_KEY, algorithm="HS256")
ok("the live app answers its own people", call("GET", "/auth/me", live_token, LIVE).status_code == 200)
heard.clear()

print("\n1. Who gets in")
ok("nobody: the demo is not started by a stranger", call("GET", "/projects").status_code == 401 and not programs())
ok("a live sign-in does not start it", call("GET", "/projects", live_token).status_code == 401 and not programs())
ok("nor what a page asks by itself", call("GET", "/notifications", launch()).status_code == 503 and not programs())
ok("a pass with another key is refused", enter(launch(key="x")).status_code == 401 and not programs())
ok("a pass too old is refused", enter(launch(exp=int(time.time()) - 5)).status_code == 401 and not programs())
t = launch()
r = call("POST", "/auth/sso-login", base=LIVE, json={"ssoToken": t})
ok("the live sign-in does not take the pass, and asks nobody", r.status_code == 401 and not heard, r.text)
t0 = time.time()
r = enter(t)
ok(f"the pass opens the demo ({time.time() - t0:.1f}s)", r.status_code == 200, r.text)
me = r.json()["data"]
tok = me["access_token"]
ok("as Super Admin", me["user"]["id"] == ADMIN and me["user"]["role"]["role_name"] == "Super Admin")
ok("its sign-ins say demo", all(jwt.get_unverified_claims(me[k]).get("demo") is True for k in ("access_token", "refresh_token")))
ok("the pass works once", enter(t).status_code == 401)
ok("a pass for something else is refused", enter(launch(aud="portal")).status_code == 401)
ok("the live app does not take a demo sign-in", call("GET", "/auth/me", tok, LIVE).status_code == 401)
ok("nor its refresh", call("POST", "/auth/refresh", base=LIVE, json={"refresh_token": me["refresh_token"]}).status_code == 401)
ok("the demo does not take a live sign-in", call("GET", "/auth/me", live_token).status_code == 401)
ok("the demo refreshes its own", call("POST", "/auth/refresh", json={"refresh_token": me["refresh_token"]}).status_code == 200)
closed = ["/service/people", "/webhooks/facebook", "/billing/webhook", "/connectors/google_ads/callback", "//service/people", "/%73ervice/people", "/SERVICE/people",
          "/x/%2e%2e/service/people", "/connectors/ga4%2Fcallback"]
ok("other systems' ways in are closed", all(call(m, p, tok).status_code == 404 for p in closed for m in ("GET", "POST")), [(p, call("GET", p, tok).status_code) for p in closed])
r = call("GET", "/projects", tok, headers={"Origin": "https://evil.example"})
ok("the live server's own rule says who may read answers", "access-control-allow-origin" not in r.headers or r.headers["access-control-allow-origin"] != "https://evil.example")
ps = programs()
ok("one demo: a server and a database", len(ps) == 2, ps)
seen = {call("GET", "/projects", tok).status_code for _ in range(30)}
ok("both of the live server's processes reach it", seen == {200} and [p[0] for p in programs()] == [p[0] for p in ps])


def listening(pid: int) -> str:
    return subprocess.run(["lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN"], capture_output=True, text=True).stdout


ok("both listen on this machine alone", all("127.0.0.1:" in listening(p[0]) and "*:" not in listening(p[0]) for p in ps), [listening(p[0]) for p in ps])

print("\n2. What it shows")
from app.main import app                          # noqa: E402  (only to list its addresses)

LISTS = {"users": f"/{ADMIN}", "roles": f"/{SUPER}"}


def first(path: str) -> str:
    r = call("GET", path, tok)
    if r.status_code >= 400:
        return "6a0000000000000000009999"
    body = r.json()
    d = body.get("data", body) if isinstance(body, dict) else body
    while isinstance(d, dict):
        d = next((v for v in d.values() if isinstance(v, list)), None) or next((v for v in d.values() if isinstance(v, dict)), [])
    return str((d[0].get("id") or d[0].get("_id"))) if d else "6a0000000000000000009999"


def data(path: str):
    b = call("GET", path, tok).json()
    return b.get("data", b) if isinstance(b, dict) else b


known = {"/users": ADMIN, "/roles": SUPER, "/teams": "6a000d000000000000000001", "/projects": "6a000e000000000000000001", "/projects/recurring": first("/projects/recurring"), "/verify": "6a000e000000000000000001",
         "/ad-reports": "6a000f000000000000000064", "/chat/messages": "6a000c000000000000000003", "/chat/groups": first("/chat/groups"), "/connectors": first("/connectors"),
         "/sync": first("/connectors"), "/ad-flags": first("/ad-flags"), "/pipelines": first("/pipelines"), "/clients": first("/clients"), "/ai": first("/ai/history"),
         "/reports": first("/reports/saved"), "/schedule": first("/schedule/posts"), "/task-presets": first("/task-presets"), "/social": next(c["id"] for c in data("/connectors") if c["platform"] == "instagram_login"), "/performance": "6a000c000000000000000008"}
MEMBER = "6a000c000000000000000008"
bad, slow, marked, answers = [], [], [], {}
for rt in app.routes:
    if "GET" not in (getattr(rt, "methods", None) or ()) or not rt.path.startswith("/api/v1/"):
        continue
    p = rt.path[7:]
    if any(x in p for x in ("/service", "/webhooks", "/callback")):
        continue
    want = {f.name: f for f in rt.dependant.query_params if f.required}
    q = {n: {"connector_id": known["/social" if p.startswith("/social") else "/connectors"], "role": "member", "month": time.strftime("%Y-%m"), "date_from": "2026-11-01", "date_to": time.strftime("%Y-%m-%d"), "period": "monthly",
             "team_id": known["/teams"], "formula": "spend / clicks", "from": "USD", "to": "AED", "amount": "5", "platform": "google_ads"}.get(n, "1") for n in want}
    root = max((k for k in known if p.startswith(k)), key=len, default="")
    while "{" in p:
        a, b = p.index("{"), p.index("}")
        name = p[a + 1:b].split(":")[0]
        p = p[:a] + (MEMBER if name in ("member_id", "user_id", "member_user_id") and root == "/teams" else known.get(root, "6a0000000000000000009999")) + p[b + 1:]
    t0 = time.time()
    try:
        r = call("GET", p, tok, params=q)
    except httpx.HTTPError as exc:
        bad.append((p, repr(exc)))
        continue
    answers[p] = r
    if r.status_code >= 500:
        bad.append((p, r.status_code, r.text[:160]))
    if time.time() - t0 > 8:
        slow.append((p, round(time.time() - t0, 1)))
    if MARK.lower() in r.text.lower():
        marked.append(p)
# These ask an outside system, and the demo reaches none: they say so.
asks = lambda b: b[0].startswith("/social/") and b[1] == 502           # noqa: E731
told = [b[0] for b in bad if asks(b)]
bad = [b for b in bad if not asks(b)]
ok(f"every GET address answers ({len(answers)} of them)", not bad and len(answers) > 100, bad)
if told:
    print(f"       ({len(told)} ask Meta itself and say they could not: {', '.join(told)})")
ok("quickly", not slow, slow)
ok("none shows anything of the live data", not marked, marked)
refused = sorted({(p, r.status_code, r.text[:90]) for p, r in answers.items() if r.status_code >= 400 and p not in told})
print("       refusals:", *refused, sep="\n         ")


tasks = data("/projects")
states = {t["status"] for t in tasks}
ok(f"tasks in every column ({len(tasks)}: {', '.join(sorted(states))})", {"pending", "started", "break", "reedit", "pending_review", "approved"} <= states and len(tasks) > 200)
for path in ("/projects?date_filter=today", "/projects?date_filter=this_month", "/media-schedule/tasks", "/ad-reports", "/teams", "/users", "/roles", "/fund-requests?scope=all", "/email-logs", "/notifications",
             "/task-projects", "/chat/groups", "/wallet", "/performance", "/verify", "/connectors", "/clients"):
    d = data(path)
    n = len(d if isinstance(d, list) else next((v for v in d.values() if isinstance(v, list)), d)) if d else 0
    ok(f"{path} is not empty ({n})", n)
shown = json.dumps([r.text for r in answers.values() if "json" in r.headers.get("content-type", "")]).lower()
ok("no real address or name of ours in it", not [w for w in ("deltainstitutions", "shohaib", "abhin", "delta trading", "delta digital", "delta ai", "delta jura") if w in shown],
   [w for w in ("deltainstitutions", "shohaib", "abhin", "delta trading", "delta digital", "delta ai", "delta jura") if w in shown])

print("\n3. What it changes")
team, joran = known["/teams"], "6a000c000000000000000008"
r = call("POST", "/projects", tok, json={"title": "Check task", "assigned_to": joran, "assigned_to_name": "Joran Pellam", "team_id": team, "priority": "high", "due_date": time.strftime("%Y-%m-%d")})
ok("a task is added", r.status_code < 300, r.text)
new = r.json()["data"]["id"]
ok("and seen by both processes", {call("GET", f"/projects/{new}", tok).status_code for _ in range(12)} == {200})
for step in ({"status": "started"}, {"status": "pending_review", "caption": "Done"}, {"status": "approved"}):
    r = call("PUT", f"/projects/{new}", tok, json=step)
    ok(f"moved to {step['status']}", r.status_code == 200, r.text)
r = call("POST", "/users", tok, json={"name": "New Person", "email": "new.person@brightlane.example", "password": "Password123!", "role_id": "6a000b000000000000000005", "designation": "Trainee"})
ok("a person is added", r.status_code < 300, r.text)
r = call("POST", f"/auth/impersonate/{joran}", tok)
ok("the app is seen as somebody else", r.status_code == 200, r.text)
other = r.json()["data"]["access_token"]
ok("that sign-in is the demo's too", jwt.get_unverified_claims(other).get("demo") is True and call("GET", "/auth/me", other).json()["data"]["id"] == joran)
ok("they may change their own name", call("PUT", "/auth/me", other, json={"name": "Joran P"}).status_code == 200)
r = call("POST", "/fund-requests", tok, json={"title": "Check money", "purpose": "A check of the demo", "platform": "Google Ads", "period": time.strftime("%Y-%m"), "amount": "100"})
ok("a fund request waits for finance", r.status_code < 300 and r.json()["data"]["status"] == "submitted", r.text)
day = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 19800 - 86400))
r = call("PUT", f"/ad-reports/6a000f000000000000000064/entries/{day}", tok, json={"leads": 50, "spend": "900", "impressions": 9000, "reach": 7000, "clicks": 300, "landing_page_views": 250})
ok("yesterday's ad numbers are typed", r.status_code < 300, r.text)
png = b"\x89PNG\r\n\x1a\n" + b"0" * 400
up = call("POST", "/media/presign", tok, json={"files": [{"filename": "pic.png", "content_type": "image/png", "size": len(png)}], "prefix": "ad-creatives"}).json()["data"][0]
ok("an upload address is the demo's own", up["upload_url"].startswith("/api/v1/in-demo/media/local-blob/") and up["public_url"].startswith("/api/v1/in-demo/uploads/"), up)
site = f"http://127.0.0.1:{PORT}"
ok("a file goes up", httpx.put(site + up["upload_url"], content=png, headers=up["headers"], timeout=20).status_code == 200)
r = httpx.get(site + up["public_url"], timeout=20)
ok("and comes back", r.content == png and "sandbox" in r.headers["content-security-policy"] and r.headers["x-content-type-options"] == "nosniff")
r = call("POST", "/ad-reports/6a000f000000000000000064/creatives", tok, json={"key": up["key"], "filename": "pic.png"})
ok("as an ad's picture", r.status_code < 300, r.text)
ok("nobody uploads without asking first", httpx.put(f"{DEMO}/media/local-blob/other.html", content=b"x", timeout=20).status_code == 403)
ok("nor a very big file", call("POST", "/media/upload-attachments", tok, content=b"0" * 51_000_000).status_code == 413)
ok("a seeded picture opens", "jpeg" in httpx.get(f"{DEMO}/uploads/demo-creative-1.jpg", timeout=20).headers["content-type"])
kept = [("PUT", f"/users/{ADMIN}", {"status": "inactive"}), ("DELETE", f"/users/{ADMIN}", None), ("PUT", f"/users/{ADMIN.upper()}", {"status": "inactive"}), ("DELETE", f"/users/%36{ADMIN[1:]}", None),
        ("DELETE", f"//users//{ADMIN}", None), ("PUT", f"/roles/{SUPER}", {"permissions": {}}), ("DELETE", f"/roles/{SUPER}", None), ("PUT", "/auth/me", {"name": "x"}),
        ("PUT", "/auth/%6de", {"name": "x"}), ("PUT", "/auth/password", {"current_password": "a", "new_password": "bbbbbbbb"}), ("POST", "/auth/2fa/setup", {}),
        ("POST", "/auth/forgot-password", {"email": "demo.admin@brightlane.example"}), ("POST", "/auth/reset-password", {"email": "demo.admin@brightlane.example", "otp": "000000", "new_password": "bbbbbbbb"})]
got = [(m, p, call(m, p, tok, **({"json": b} if b is not None else {})).status_code) for m, p, b in kept]
ok("the demo's own account, password and role stay", all(s in (403, 404) for *_, s in got), got)
ok("and it can still come in", enter().status_code == 200)


async def line() -> tuple:
    url = f"ws://127.0.0.1:{PORT}/api/v1/in-demo/chat/ws?token="
    async with websockets.connect(url + tok, open_timeout=10) as a, websockets.connect(url + other, open_timeout=10) as b:
        await asyncio.sleep(0.5)
        r = await asyncio.to_thread(call, "POST", f"/chat/messages/{joran}", tok, json={"content": "hello there"})
        said = ""
        for m in ({"type": "message", "to_user_id": joran, "content": "hello there"},):
            if r.status_code >= 400:
                await a.send(json.dumps(m))
        try:
            while "hello there" not in said:
                said = await asyncio.wait_for(b.recv(), 6)
        except (asyncio.TimeoutError, websockets.ConnectionClosed):
            pass
    try:
        async with websockets.connect(url + live_token, open_timeout=10) as c:
            await asyncio.wait_for(c.recv(), 6)
            code = 0
    except websockets.ConnectionClosed as exc:
        code = exc.rcvd.code if exc.rcvd else 0
    except Exception as exc:
        code = repr(exc)
    return said, code


said, code = asyncio.run(line())
ok("chat arrives on the live line", "hello there" in said, said)
ok("a live sign-in has no line to the demo", code in (4001, 403) or "403" in str(code), code)
ok("the live database is as it was", live_now() == before)

print("\n4. What it can reach")
sent = [call("POST", "/settings/email-smtp/test", tok, json={"to_email": "a@b.example"}), call("POST", f"/sync/trigger/{known['/connectors']}", tok), call("POST", "/ai/query", tok, json={"question": "How much did we spend?"}),
        call("PUT", "/settings/email-smtp", tok, json={"host": "127.0.0.1", "port": OUTSIDE, "username": "a", "password": "b", "from_email": "a@b.example"}),
        call("POST", "/settings/email-smtp/test", tok, json={"to_email": "a@b.example"}), call("POST", f"/clients/{known['/clients']}/invite", tok)]
print("       what buttons to outside systems say:", [f"{s.status_code} {s.json().get('message', '')[:60] if 'json' in s.headers.get('content-type', '') else ''}" for s in sent])
time.sleep(2)
ok("nothing reached an outside system", not heard, heard)
probe = r'''
import os, sys
sys.path.insert(0, os.environ["BACK"])
from app.demo.child import lock_down
lock_down()
import asyncio, smtplib, socket, subprocess, urllib.request
import httpx, aiohttp, redis, pymongo
import requests as rq
live, out = int(os.environ["LIVE_DB"]), int(os.environ["OUT"])
async def a1():
    async with aiohttp.ClientSession() as s: await s.get(f"http://127.0.0.1:{out}")
async def a2():
    async with httpx.AsyncClient() as c: await c.get(f"http://127.0.0.1:{out}")
async def a3(): await asyncio.open_connection("127.0.0.1", out)
def udp(): socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("1.1.1.1", 53))
def unix(): socket.socket(socket.AF_UNIX).connect("/var/run/x.sock")
tries = {
 "socket": lambda: socket.create_connection(("127.0.0.1", out), 2), "address": lambda: socket.create_connection(("1.1.1.1", 443), 2),
 "ipv6": lambda: socket.socket(socket.AF_INET6).connect(("::1", out)), "connect_ex": lambda: socket.socket().connect_ex(("127.0.0.1", out)),
 "the live database": lambda: pymongo.MongoClient("127.0.0.1", live, serverSelectionTimeoutMS=1500).admin.command("ping"),
 "name lookup": lambda: socket.getaddrinfo("example.com", 443), "urllib": lambda: urllib.request.urlopen(f"http://127.0.0.1:{out}", timeout=2),
 "httpx": lambda: httpx.get(f"http://127.0.0.1:{out}"), "requests": lambda: rq.get(f"http://127.0.0.1:{out}", timeout=2), "aiohttp": lambda: asyncio.run(a1()), "httpx async": lambda: asyncio.run(a2()), "asyncio": lambda: asyncio.run(a3()),
 "mail": lambda: smtplib.SMTP("127.0.0.1", out, timeout=2), "redis": lambda: redis.Redis(port=out).ping(), "udp": udp, "unix": unix,
 "a program": lambda: subprocess.run(["true"]), "a shell": lambda: os.system("true"), "a fork": os.fork, "uvloop": lambda: __import__("uvloop"), "grpc": lambda: __import__("grpc"),
 "a settings file": lambda: open(os.environ["BACK"] + "/.env"), "the live uploads": lambda: open(os.environ["BACK"] + "/uploads/x", "w"),
}
for name, f in tries.items():
    try: f(); print("REACHED", name)
    except (Exception,) as e: print("refused", name, type(e).__name__)
'''
line_in, line_out = os.pipe()
base_env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "BACK": os.environ["PYTHONPATH"], "DEMO_CHILD": "on", "DEMO_DIR": str(TMP), "MONGODB_DB_NAME": "demo-media", "OUT": str(OUTSIDE),
            "LIVE_DB": os.environ["MONGODB_URL"].rsplit(":", 1)[1], "PYTHONDONTWRITEBYTECODE": "1"}
r = subprocess.run([sys.executable, "-c", probe], env={**base_env, "MONGODB_URL": "mongodb://127.0.0.1:9"}, stdin=line_in, capture_output=True, text=True, timeout=60)
lines = r.stdout.splitlines()
ok(f"inside it every way out is refused ({len(lines)} tried)", len(lines) == 23 and all(x.startswith("refused") for x in lines), r.stdout + r.stderr[-600:])
ok("still nothing reached", not heard, heard)
for url, name in ((os.environ["MONGODB_URL"], os.environ["MONGODB_DB_NAME"]), ("mongodb://db.example:27017", "demo-media"), ("", "demo-media")):
    r = subprocess.run([sys.executable, RUN], env={**base_env, "MONGODB_URL": url, "MONGODB_DB_NAME": name, "DEMO_PORT": "5457"}, stdin=line_in, capture_output=True, text=True, timeout=30)
    ok(f"it does not start on {url or 'no database'} / {name}", r.returncode == 1 and "not the demo's own" in r.stderr, r.stderr)
child = next(p for p in programs() if RUN in p[2])
env_seen = subprocess.run(["ps", "eww", "-p", str(child[0])], capture_output=True, text=True).stdout
ok("it is given no live setting", not [w for w in (MARK, SECRET, JWT_KEY, "ROOT_ERP", "FINANCE_", os.environ["MONGODB_DB_NAME"]) if w in env_seen.replace(os.environ["PATH"], "")], env_seen[-500:])

os.kill(child[1], signal.SIGKILL)                 # the live process that keeps the demo
ok("it dies with the process that keeps it", gone(), programs())
t0 = time.time()
codes = []
while time.time() - t0 < 60 and 200 not in codes:
    codes.append(call("GET", "/projects", tok).status_code)
ok("the next visit starts another, and the sign-in still works", codes[-1] == 200, codes)
ok("with fresh data", call("GET", f"/projects/{new}", tok).status_code == 404)
folder = next(TMP.glob("media-demo-*"))
os.utime(folder / "used", (1, 1))
ok("it stops when nobody uses it", gone())
ok("the live app goes on", call("GET", "/auth/me", live_token, LIVE).status_code == 200)
call("GET", "/projects", tok)
ok("(open again)", len(programs()) == 2)
os.killpg(srv.pid, signal.SIGKILL)
ok("killed outright, the live server leaves nothing behind", gone(), programs())

srv = server(DEMO_INSIDE="off")
ok("DEMO_INSIDE=off: there is no demo", enter().status_code == 404 and not programs())
os.killpg(srv.pid, signal.SIGKILL)
time.sleep(1)
srv = server(ROOT_ERP_SECRET="")
ok("without the shared secret there is no demo", enter().status_code == 404 and not programs())
os.killpg(srv.pid, signal.SIGKILL)
time.sleep(1)
(TMP / "home").write_text("not a folder")          # nowhere to keep a mongod, and none on the machine
srv = server(PATH="/nowhere", HOME=str(TMP / "home"))
r = enter()
ok("without a mongod it says so softly", r.status_code == 503 and "could not be started" in r.text, r.text)
ok("and the live app does not notice", call("GET", "/auth/me", live_token, LIVE).status_code == 200)
os.killpg(srv.pid, signal.SIGKILL)

print(f"\n{passed} passed, {len(failed)} failed" + (f": {failed}" if failed else ""))
if failed:
    print((TMP / "server.log").read_text()[-3500:])
sys.exit(1 if failed else 0)
